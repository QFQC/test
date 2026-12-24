#!/usr/bin/env python3
"""Apply narrowly-scoped transport fixes to the installed BaoStock SDK.

The upstream 00.9.40 socketutil has two unsafe behaviours:
- recv() == b'' is not treated as a closed transport;
- connect() swallows connection errors and stores an unconnected socket.

This build-time patch fails closed if the expected upstream source shape changes.
"""

import ast
import re
import textwrap
from pathlib import Path


_RECEIVE_LOOP = """                    recv = default_socket.recv(8192)
                    receive += recv"""
_PATCHED_RECEIVE_LOOP = """                    recv = default_socket.recv(8192)
                    # STOCK1_EOF_GUARD: EOF is a closed transport, not an empty response.
                    if not recv:
                        raise ConnectionError(
                            "BaoStock socket closed by peer while receiving response"
                        )
                    receive += recv"""

_SWALLOWED_TRANSPORT_ERRORS = """    except Exception as ex:
        print(ex)
        print("接收数据异常，请稍后再试。")"""
_PROPAGATED_TRANSPORT_ERRORS = """    except OSError:
        # Let the provider's bounded retry/reconnect policy handle transport failures.
        raise
    except Exception as ex:
        print(ex)
        print("接收数据异常，请稍后再试。")"""

_CONNECT_FUNCTION = """    def connect(self,api_key):
        try:
            mySockect = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            if api_key.startswith("bs-"):
                mySockect.connect((cons.BAOSTOCK_VIP_SERVER_IP, cons.BAOSTOCK_SERVER_PORT))
            else:
                mySockect.connect((cons.BAOSTOCK_SERVER_IP, cons.BAOSTOCK_SERVER_PORT))
        except Exception:
            print("服务器连接失败，请稍后再试。")
        setattr(context, "default_socket", mySockect)"""

_PATCHED_CONNECT_FUNCTION = """    def connect(self,api_key):
        # STOCK1_CONNECT_FAIL_CLOSED: never retain a stale or unconnected socket.
        setattr(context, "default_socket", None)
        mySockect = None
        try:
            mySockect = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            if api_key.startswith("bs-"):
                mySockect.connect((cons.BAOSTOCK_VIP_SERVER_IP, cons.BAOSTOCK_SERVER_PORT))
            else:
                mySockect.connect((cons.BAOSTOCK_SERVER_IP, cons.BAOSTOCK_SERVER_PORT))
        except Exception:
            if mySockect is not None:
                try:
                    mySockect.close()
                except Exception:
                    pass
            raise
        setattr(context, "default_socket", mySockect)"""

_CONNECT_FUNCTION_PATTERN = re.compile(
    r'(?ms)^    def connect\(\s*self\s*,\s*api_key\s*\):[ \t]*\n'
    r'.*?^        setattr\(context, "default_socket", mySockect\)[ \t]*$'
)


def _function_ast(source: str) -> str:
    """Return a location-independent AST dump for one indented method."""
    parsed = ast.parse(textwrap.dedent(source))
    if len(parsed.body) != 1 or not isinstance(parsed.body[0], ast.FunctionDef):
        raise RuntimeError("BaoStock connect source is not one function")
    return ast.dump(parsed.body[0], include_attributes=False)


def _patch_connect_function(source: str, path: Path) -> tuple[str, bool]:
    if "STOCK1_CONNECT_FAIL_CLOSED" in source:
        if source.count("STOCK1_CONNECT_FAIL_CLOSED") != 1:
            raise RuntimeError(
                f"{path}: duplicate BaoStock connect patch marker detected; refusing"
            )
        matches = list(_CONNECT_FUNCTION_PATTERN.finditer(source))
        if len(matches) != 1 or _function_ast(matches[0].group(0)) != _function_ast(
            _PATCHED_CONNECT_FUNCTION
        ):
            raise RuntimeError(
                f"{path}: partial or altered BaoStock connect patch detected; "
                "refusing to continue"
            )
        return source, False

    matches = list(_CONNECT_FUNCTION_PATTERN.finditer(source))
    if len(matches) != 1:
        raise RuntimeError(
            f"{path}: expected exactly one BaoStock connect function; "
            "SDK source differs from the reviewed version"
        )
    match = matches[0]
    if _function_ast(match.group(0)) != _function_ast(_CONNECT_FUNCTION):
        raise RuntimeError(
            f"{path}: BaoStock connect function semantics differ from the "
            "reviewed version"
        )
    patched = source[: match.start()] + _PATCHED_CONNECT_FUNCTION + source[match.end() :]
    return patched, True


def patch_socketutil(path: Path) -> bool:
    """Patch one BaoStock socketutil.py. Return True only when changed."""
    path = Path(path)
    source = path.read_text(encoding="utf-8")
    changed = False

    if "STOCK1_EOF_GUARD" in source:
        if (
            source.count(_PATCHED_RECEIVE_LOOP) != 1
            or source.count(_PROPAGATED_TRANSPORT_ERRORS) != 1
        ):
            raise RuntimeError(
                f"{path}: partial or altered BaoStock EOF patch detected; "
                "refusing to continue"
            )
    else:
        if source.count(_RECEIVE_LOOP) != 1:
            raise RuntimeError(
                f"{path}: expected exactly one BaoStock receive loop; "
                "SDK source differs from the reviewed version"
            )
        if source.count(_SWALLOWED_TRANSPORT_ERRORS) != 1:
            raise RuntimeError(
                f"{path}: expected exactly one broad transport exception handler; "
                "SDK source differs from the reviewed version"
            )
        source = source.replace(_RECEIVE_LOOP, _PATCHED_RECEIVE_LOOP, 1)
        source = source.replace(
            _SWALLOWED_TRANSPORT_ERRORS,
            _PROPAGATED_TRANSPORT_ERRORS,
            1,
        )
        changed = True

    source, connect_changed = _patch_connect_function(source, path)
    changed = changed or connect_changed

    if changed:
        path.write_text(source, encoding="utf-8")
    return changed


def main() -> None:
    import baostock

    package_root = Path(baostock.__file__).resolve().parent
    candidates = list(package_root.rglob("socketutil.py"))
    if len(candidates) != 1:
        raise RuntimeError(
            "Expected exactly one BaoStock socketutil.py, "
            f"found {len(candidates)} under {package_root}"
        )

    changed = patch_socketutil(candidates[0])
    print(
        "Applied BaoStock transport guards"
        if changed
        else "BaoStock transport guards already present"
    )


if __name__ == "__main__":
    main()
