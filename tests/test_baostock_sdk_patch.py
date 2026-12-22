import importlib.util
from pathlib import Path

import pytest


_PATCHER_PATH = Path(__file__).resolve().parents[1] / "scripts" / "patch_baostock_eof.py"
_SPEC = importlib.util.spec_from_file_location("patch_baostock_eof", _PATCHER_PATH)
_PATCHER = importlib.util.module_from_spec(_SPEC)
assert _SPEC is not None and _SPEC.loader is not None
_SPEC.loader.exec_module(_PATCHER)
patch_socketutil = _PATCHER.patch_socketutil


RECEIVE_LOOP = """                    recv = default_socket.recv(8192)
                    receive += recv"""


def _sdk_fixture_source():
    return (
        "def send_msg(default_socket):\n"
        "    try:\n"
        "        receive = b\"\"\n"
        "        while True:\n"
        + RECEIVE_LOOP
        + "\n"
        + "    except Exception as ex:\n"
        + "        print(ex)\n"
        + '        print("接收数据异常，请稍后再试。")\n'
    )


def test_patch_socketutil_rejects_eof_and_propagates_transport_errors(tmp_path):
    path = tmp_path / "socketutil.py"
    path.write_text(_sdk_fixture_source(), encoding="utf-8")

    assert patch_socketutil(path) is True

    patched = path.read_text(encoding="utf-8")
    assert "if not recv:" in patched
    assert "raise ConnectionError(" in patched
    assert "except OSError:" in patched
    assert "STOCK1_EOF_GUARD" in patched


def test_eof_raises_once_instead_of_spinning(tmp_path):
    path = tmp_path / "socketutil.py"
    path.write_text(_sdk_fixture_source(), encoding="utf-8")
    assert patch_socketutil(path) is True

    namespace = {}
    source = path.read_text(encoding="utf-8")
    exec(compile(source, str(path), "exec"), namespace)

    class ClosedSocket:
        calls = 0

        def recv(self, _size):
            self.calls += 1
            return b""

    fake_socket = ClosedSocket()
    with pytest.raises(ConnectionError, match="closed by peer"):
        namespace["send_msg"](fake_socket)

    assert fake_socket.calls == 1


def test_patch_socketutil_is_idempotent(tmp_path):
    path = tmp_path / "socketutil.py"
    path.write_text(_sdk_fixture_source(), encoding="utf-8")

    assert patch_socketutil(path) is True
    first = path.read_text(encoding="utf-8")

    assert patch_socketutil(path) is False
    assert path.read_text(encoding="utf-8") == first


def test_patch_socketutil_fails_closed_for_unreviewed_sdk_source(tmp_path):
    path = tmp_path / "socketutil.py"
    path.write_text("def send_msg(default_socket):\n    pass\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="receive loop"):
        patch_socketutil(path)

def test_transport_oserror_propagates_to_provider_retry_layer(tmp_path):
    path = tmp_path / "socketutil.py"
    path.write_text(_sdk_fixture_source(), encoding="utf-8")
    assert patch_socketutil(path) is True

    namespace = {}
    source = path.read_text(encoding="utf-8")
    exec(compile(source, str(path), "exec"), namespace)

    class BrokenSocket:
        def recv(self, _size):
            raise TimeoutError("socket timed out")

    with pytest.raises(TimeoutError, match="socket timed out"):
        namespace["send_msg"](BrokenSocket())


def test_patch_socketutil_rejects_partial_marker_state(tmp_path):
    path = tmp_path / "socketutil.py"
    source = _sdk_fixture_source().replace(
        RECEIVE_LOOP,
        "                    recv = default_socket.recv(8192)\\n"
        "                    # STOCK1_EOF_GUARD: incomplete manual patch\\n"
        "                    receive += recv",
    )
    path.write_text(source, encoding="utf-8")

    with pytest.raises(RuntimeError, match="partial or altered"):
        patch_socketutil(path)

