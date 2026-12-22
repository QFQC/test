#!/usr/bin/env python3
"""Apply a narrowly-scoped EOF/transport-error fix to the installed BaoStock SDK.

The upstream 00.9.40 socketutil.send_msg() loop does not handle recv() == b''.
This build-time patch fails closed if the expected upstream source shape changes.
"""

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


def patch_socketutil(path: Path) -> bool:
    """Patch one BaoStock socketutil.py. Return True only when changed."""
    path = Path(path)
    source = path.read_text(encoding="utf-8")

    if "STOCK1_EOF_GUARD" in source:
        # Idempotence is safe only when both reviewed edits are fully present.
        # A marker alone is insufficient: reject partial/manual modifications.
        if (
            source.count(_PATCHED_RECEIVE_LOOP) != 1
            or source.count(_PROPAGATED_TRANSPORT_ERRORS) != 1
            or _RECEIVE_LOOP in source
            or _SWALLOWED_TRANSPORT_ERRORS in source
        ):
            raise RuntimeError(
                f"{path}: partial or altered BaoStock EOF patch detected; "
                "refusing to continue"
            )
        return False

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

    patched = source.replace(_RECEIVE_LOOP, _PATCHED_RECEIVE_LOOP, 1)
    patched = patched.replace(
        _SWALLOWED_TRANSPORT_ERRORS,
        _PROPAGATED_TRANSPORT_ERRORS,
        1,
    )
    path.write_text(patched, encoding="utf-8")
    return True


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
        "Applied BaoStock EOF guard"
        if changed
        else "BaoStock EOF guard already present"
    )


if __name__ == "__main__":
    main()
