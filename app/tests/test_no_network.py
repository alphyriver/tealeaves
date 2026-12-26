"""The tests reach nothing but this computer (tests/conftest.py)."""
import socket

import pytest


@pytest.mark.parametrize("host", ["victoriametrics", "example.org", "192.0.2.1", "2001:db8::1"])
def test_another_computer_is_neither_looked_up_nor_reached(host):
    with pytest.raises(OSError, match="tests don't use the network"):
        socket.create_connection((host, 80), timeout=1)


def test_an_address_is_refused_without_a_look_up():
    with socket.socket() as s, pytest.raises(ConnectionRefusedError, match="tests don't use the network"):
        s.connect(("192.0.2.1", 80))


def test_a_test_that_undoes_its_own_changes_stays_offline(monkeypatch):
    monkeypatch.undo()
    with pytest.raises(OSError, match="tests don't use the network"):
        socket.create_connection(("192.0.2.1", 80), timeout=1)


def test_this_computer_can_be_reached():
    with socket.create_server(("127.0.0.1", 0)) as server:
        for host in ("127.0.0.1", "localhost"):
            socket.create_connection((host, server.getsockname()[1]), timeout=5).close()
