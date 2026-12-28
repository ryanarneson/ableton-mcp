# Ensures `import MCP_Server.server` resolves no matter how pytest is invoked.
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest


@pytest.fixture(autouse=True)
def _never_reach_a_real_live(monkeypatch):
    """Offline tests must not talk to a running Live.

    A tool called without a fake connection would otherwise connect to
    localhost:9877 and, if Live is open, change the user's set. Tests that need
    a connection install their own (see fake_conn in tests/test_clip_notes.py).
    """
    import MCP_Server.server as server

    def refuse():
        raise AssertionError("test tried to reach a real Ableton Live; use a fake connection")

    monkeypatch.setattr(server, "get_ableton_connection", refuse)
    monkeypatch.setattr(server, "_ableton_connection", None)


@pytest.fixture
def real_get_connection(monkeypatch):
    """The real connection factory, for tests that give it a fake socket class."""
    import MCP_Server.server as server

    monkeypatch.setattr(server, "get_ableton_connection", _REAL_GET_CONNECTION)
    return _REAL_GET_CONNECTION


import MCP_Server.server as _server  # noqa: E402

_REAL_GET_CONNECTION = _server.get_ableton_connection
