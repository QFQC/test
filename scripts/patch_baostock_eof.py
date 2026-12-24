#!/usr/bin/env python3
"""Apply narrowly-scoped transport fixes to the installed BaoStock SDK.

The upstream 00.9.40 socketutil has two unsafe behaviours:
- recv() == b'' is not treated as a closed transport;
- connect() swallows connection errors and stores an unconnected socket.

This build-time patch fails closed if the expected upstream source shape changes.
"""

import ast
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


def _call_name(node: ast.AST) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _is_expected_connect(node: ast.FunctionDef, *, patched: bool = False) -> bool:
    args = node.args
    if [arg.arg for arg in args.args] != ["self", "api_key"]:
        return False
    calls = [item for item in ast.walk(node) if isinstance(item, ast.Call)]
    names = [_call_name(item.func) for item in calls]
    if names.count("socket.socket") != 1 or names.count("setattr") != (2 if patched else 1):
        return False
    if names.count("mySockect.connect") != 2:
        return False
    if not any(
        call.func.id == "setattr"
        and len(call.args) == 3
        and isinstance(call.args[0], ast.Name)
        and call.args[0].id == "context"
        and isinstance(call.args[1], ast.Constant)
        and call.args[1].value == "default_socket"
        and isinstance(call.args[2], ast.Name)
        and call.args[2].id == "mySockect"
        for call in calls
    ):
        return False
    return any(
        isinstance(item, ast.Call)
        and _call_name(item.func) == "api_key.startswith"
        and item.args
        and isinstance(item.args[0], ast.Constant)
        and item.args[0].value == "bs-"
        for item in calls
    )


def _patch_connect_function(source: str, path: Path) -> tuple[str, bool]:
    if source.count("STOCK1_CONNECT_FAIL_CLOSED"):
        if source.count("STOCK1_CONNECT_FAIL_CLOSED") != 1:
            raise RuntimeError(f"{path}: duplicate connect patch marker; refusing")
        parsed = ast.parse(source)
        patched = [
            node for node in ast.walk(parsed)
            if isinstance(node, ast.FunctionDef)
            and node.name == "connect"
            and _is_expected_connect(node, patched=True)
            and any(
                isinstance(item, ast.Call)
                and _call_name(item.func) == "mySockect.close"
                for item in ast.walk(node)
            )
            and any(isinstance(item, ast.Raise) for item in ast.walk(node))
        ]
        if len(patched) != 1:
            raise RuntimeError(f"{path}: partial or altered connect patch; refusing")
        return source, False

    parsed = ast.parse(source)
    candidates = [
        node for node in ast.walk(parsed)
        if isinstance(node, ast.FunctionDef) and node.name == "connect"
    ]
    if len(candidates) != 1 or not _is_expected_connect(candidates[0]):
        raise RuntimeError(
            f"{path}: BaoStock connect function structure differs from reviewed SDK"
        )

    node = candidates[0]
    lines = source.splitlines(keepends=True)
    start = node.lineno - 1
    end = node.end_lineno
    original = "".join(lines[start:end])
    indent = len(original) - len(original.lstrip(" "))
    if indent != 4:
        raise RuntimeError(f"{path}: unexpected connect method indentation")
    replacement = _PATCHED_CONNECT_FUNCTION + ("\n" if original.endswith("\n") else "")
    lines[start:end] = [replacement]
    return "".join(lines), True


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
