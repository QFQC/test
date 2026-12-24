import importlib.util
from pathlib import Path

import pytest


SCRIPT_PATH = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "patch_baostock_eof.py"
)
SPEC = importlib.util.spec_from_file_location(
    "patch_baostock_eof",
    SCRIPT_PATH,
)
PATCHER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PATCHER)


def make_sdk_source():
    return (
        "class SocketUtil:\n"
        + PATCHER._CONNECT_FUNCTION
        + '\n_RECEIVE_FIXTURE = """'
        + PATCHER._RECEIVE_LOOP
        + '"""\n_EXCEPTION_FIXTURE = """'
        + PATCHER._SWALLOWED_TRANSPORT_ERRORS
        + '"""\n'
    )


def test_patch_socketutil_fails_closed_on_connect_error(tmp_path):
    path = tmp_path / "socketutil.py"
    path.write_text(make_sdk_source(), encoding="utf-8")

    assert PATCHER.patch_socketutil(path) is True
    source = path.read_text(encoding="utf-8")

    assert source.count("STOCK1_EOF_GUARD") == 1
    assert source.count("STOCK1_CONNECT_FAIL_CLOSED") == 1
    assert 'setattr(context, "default_socket", None)' in source
    assert "mySockect.close()" in source
    assert "            raise\n        setattr(context, \"default_socket\", mySockect)" in source


def test_patch_socketutil_is_idempotent(tmp_path):
    path = tmp_path / "socketutil.py"
    path.write_text(make_sdk_source(), encoding="utf-8")

    assert PATCHER.patch_socketutil(path) is True
    patched = path.read_text(encoding="utf-8")

    assert PATCHER.patch_socketutil(path) is False
    assert path.read_text(encoding="utf-8") == patched


def test_patch_socketutil_rejects_unreviewed_connect_source(tmp_path):
    path = tmp_path / "socketutil.py"
    source = make_sdk_source().replace(
        PATCHER._CONNECT_FUNCTION,
        PATCHER._CONNECT_FUNCTION.replace("mySockect.connect", "sock.connect"),
    )
    path.write_text(source, encoding="utf-8")

    with pytest.raises(RuntimeError, match="connect function structure"):
        PATCHER.patch_socketutil(path)


def test_patch_socketutil_rejects_partial_connect_patch(tmp_path):
    path = tmp_path / "socketutil.py"
    source = make_sdk_source().replace(
        PATCHER._CONNECT_FUNCTION,
        PATCHER._PATCHED_CONNECT_FUNCTION.replace(
            "mySockect.close()",
            "mySockect.shutdown(socket.SHUT_RDWR)",
        ),
    )
    path.write_text(source, encoding="utf-8")

    with pytest.raises(RuntimeError, match="partial or altered connect patch"):
        PATCHER.patch_socketutil(path)
