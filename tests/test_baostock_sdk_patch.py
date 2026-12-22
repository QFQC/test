from pathlib import Path

import pytest

from scripts.patch_baostock_eof import patch_socketutil


RECEIVE_LOOP = """                    recv = default_socket.recv(8192)
                    receive += recv"""
EXCEPTION_HANDLER = """    except Exception as ex:
        print(ex)
        print("接收数据异常，请稍后再试。")"""


def _sdk_fixture_source():
    return (
        "def send_msg():\n"
        "    try:\n"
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


def test_patch_socketutil_is_idempotent(tmp_path):
    path = tmp_path / "socketutil.py"
    path.write_text(_sdk_fixture_source(), encoding="utf-8")

    assert patch_socketutil(path) is True
    first = path.read_text(encoding="utf-8")

    assert patch_socketutil(path) is False
    assert path.read_text(encoding="utf-8") == first


def test_patch_socketutil_fails_closed_for_unreviewed_sdk_source(tmp_path):
    path = tmp_path / "socketutil.py"
    path.write_text("def send_msg():\n    pass\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="receive loop"):
        patch_socketutil(path)
