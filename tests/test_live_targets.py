"""Claude side of remote mode: choosing which Live to drive (targets.json and
ABLETON_TARGET) and proving the shared secret when connecting to it."""
import hashlib
import hmac
import json
import logging

import pytest

import MCP_Server.server as server
from MCP_Server import targets
from MCP_Server.server import AbletonAuthError, AbletonConnection

SECRET = "correct-horse-battery-staple-0123456789"
NONCE = "5e" * 32


def mac(role, nonce, client_nonce, secret=SECRET):
    message = "ableton-mcp|%s|%s|%s" % (role, nonce, client_nonce)
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


@pytest.fixture
def targets_file(monkeypatch, tmp_path):
    path = tmp_path / "targets.json"
    monkeypatch.setenv("ABLETON_MCP_TARGETS_CONFIG", str(path))
    for name in ("ABLETON_TARGET", "ABLETON_HOST", "ABLETON_PORT"):
        monkeypatch.delenv(name, raising=False)

    def write(config):
        path.write_text(config if isinstance(config, str) else json.dumps(config))
    return write


PC = {"host": "10.0.0.20", "secret": SECRET}


# ── choosing a target ────────────────────────────────────────────────────────

def test_with_nothing_set_the_target_is_live_on_this_machine(targets_file):
    target = targets.load_target()
    assert (target.name, target.host, target.port, target.secret) == ("local", "localhost", 9877, None)
    assert not target.is_remote


def test_a_broken_targets_file_does_not_break_local_use(targets_file):
    targets_file("{not json")
    assert targets.load_target().host == "localhost"


def test_host_and_port_variables_still_work_without_a_target(targets_file, monkeypatch):
    monkeypatch.setenv("ABLETON_HOST", "10.0.0.7")
    monkeypatch.setenv("ABLETON_PORT", "9900")
    target = targets.load_target()
    assert (target.host, target.port, target.secret) == ("10.0.0.7", 9900, None)
    assert target.is_remote


def test_a_named_target_supplies_host_port_and_secret(targets_file, monkeypatch):
    targets_file({"targets": {"pc": dict(PC, port=9900), "mac": {"host": "10.0.0.30", "secret": "m" * 40}}})
    monkeypatch.setenv("ABLETON_TARGET", "pc")
    target = targets.load_target()
    assert (target.name, target.host, target.port, target.secret) == ("pc", "10.0.0.20", 9900, SECRET)
    assert target.is_remote


def test_a_named_target_wins_over_the_host_variable(targets_file, monkeypatch):
    targets_file({"targets": {"pc": PC}})
    monkeypatch.setenv("ABLETON_TARGET", "pc")
    monkeypatch.setenv("ABLETON_HOST", "10.9.9.9")
    target = targets.load_target()
    assert (target.host, target.port) == ("10.0.0.20", 9877)


def test_local_can_be_named_without_being_defined(targets_file, monkeypatch):
    monkeypatch.setenv("ABLETON_TARGET", "local")
    assert targets.load_target().host == "localhost"


def test_an_unknown_target_is_an_error_that_lists_the_known_ones(targets_file, monkeypatch):
    targets_file({"targets": {"pc": PC}})
    monkeypatch.setenv("ABLETON_TARGET", "studio")
    with pytest.raises(targets.TargetError, match="studio.*pc"):
        targets.load_target()


def test_a_named_target_without_a_targets_file_is_an_error(targets_file, monkeypatch):
    monkeypatch.setenv("ABLETON_TARGET", "pc")
    with pytest.raises(targets.TargetError, match="targets.json"):
        targets.load_target()


@pytest.mark.parametrize("config", [
    "{not json", [], {"targets": []}, {"targets": {"pc": PC}, "default": "pc"},
    {"targets": {"pc": {"secret": SECRET}}},                         # no host
    {"targets": {"pc": dict(PC, host="")}}, {"targets": {"pc": dict(PC, host=7)}},
    {"targets": {"pc": dict(PC, port="9877")}}, {"targets": {"pc": dict(PC, port=0)}},
    {"targets": {"pc": dict(PC, port=70000)}}, {"targets": {"pc": dict(PC, port=True)}},
    {"targets": {"pc": dict(PC, secret="123")}}, {"targets": {"pc": dict(PC, secret=None)}},
    {"targets": {"pc": dict(PC, password=SECRET)}},
])
def test_a_malformed_targets_file_is_an_error_when_a_target_is_named(targets_file, monkeypatch, config):
    targets_file(config)
    monkeypatch.setenv("ABLETON_TARGET", "pc")
    with pytest.raises(targets.TargetError):
        targets.load_target()


@pytest.mark.parametrize("host, remote", [
    ("localhost", False), ("127.0.0.1", False), ("127.0.1.1", False), ("::1", False),
    ("10.0.0.20", True), ("studio-pc.local", True),
])
def test_only_loopback_hosts_count_as_this_machine(host, remote):
    assert targets.Target("t", host, 9877).is_remote is remote


# ── proving the secret on connect ────────────────────────────────────────────

class LiveSocket:
    """Plays the Remote Script's side of the handshake, then answers commands."""

    def __init__(self, auth="hmac-sha256", server_secret=SECRET, knows_hello=True, honest=True):
        self.auth, self.server_secret, self.knows_hello, self.honest = auth, server_secret, knows_hello, honest
        self.received, self.replies, self.closed = [], [], False

    def connect(self, address):
        self.address = address

    def settimeout(self, timeout):
        pass

    def close(self):
        self.closed = True

    def recv(self, size):
        return self.replies.pop(0) if self.replies else b""

    def sendall(self, data):
        command = json.loads(data)
        self.received.append(command)
        self.replies.append(json.dumps(self.answer(command)).encode("utf-8"))

    def answer(self, command):
        kind, params = command["type"], command.get("params", {})
        if kind == "hello":
            if not self.knows_hello:
                return {"status": "error", "message": "Unknown command: hello"}
            if self.auth == "none":
                return {"status": "success", "result": {"auth": "none", "authenticated": True}}
            return {"status": "success", "result": {"auth": self.auth, "authenticated": False, "nonce": NONCE}}
        if kind == "authenticate":
            if params.get("mac") != mac("client", NONCE, params.get("client_nonce"), self.server_secret):
                return {"status": "error", "message": "Authentication failed", "error": {"code": "auth_failed"}}
            proof = mac("server", NONCE, params["client_nonce"], self.server_secret if self.honest else "x" * 40)
            return {"status": "success", "result": {"authenticated": True, "mac": proof}}
        return {"status": "success", "result": {"echo": kind}}


@pytest.fixture
def live_socket(monkeypatch):
    def install(**options):
        sock = LiveSocket(**options)
        monkeypatch.setattr(server.socket, "socket", lambda *args: sock)
        return sock
    return install


def test_a_target_with_a_secret_authenticates_before_any_command(live_socket):
    sock = live_socket()
    connection = AbletonConnection("10.0.0.20", 9877, secret=SECRET)
    assert connection.connect() is True
    assert [command["type"] for command in sock.received] == ["hello", "authenticate"]
    assert connection.send_command("get_session_info") == {"echo": "get_session_info"}


def test_each_connection_uses_a_fresh_client_nonce(live_socket):
    nonces = []
    for _ in range(2):
        sock = live_socket()
        AbletonConnection("10.0.0.20", 9877, secret=SECRET).connect()
        nonces.append(sock.received[1]["params"]["client_nonce"])
    assert nonces[0] != nonces[1] and all(len(nonce) >= 32 for nonce in nonces)


def test_the_secret_is_never_sent_or_logged(live_socket, caplog):
    caplog.set_level(logging.DEBUG)
    sock = live_socket()
    connection = AbletonConnection("10.0.0.20", 9877, secret=SECRET)
    connection.connect()
    assert SECRET not in json.dumps(sock.received)
    assert SECRET not in caplog.text and SECRET not in repr(connection)


def test_a_wrong_secret_fails_with_a_reason_and_sends_no_command(live_socket):
    sock = live_socket(server_secret="a-different-secret-on-the-live-machine-00")
    with pytest.raises(AbletonAuthError, match="secret"):
        AbletonConnection("10.0.0.20", 9877, secret=SECRET).connect()
    assert sock.closed
    assert [command["type"] for command in sock.received] == ["hello", "authenticate"]


def test_a_server_that_cannot_prove_the_secret_is_not_trusted(live_socket):
    """Something else answering on that address must not be sent commands."""
    sock = live_socket(honest=False)
    connection = AbletonConnection("10.0.0.20", 9877, secret=SECRET)
    with pytest.raises(AbletonAuthError, match="did not prove"):
        connection.connect()
    assert sock.closed and connection.sock is None


def test_a_server_that_asks_for_no_secret_is_refused_when_one_is_configured(live_socket):
    sock = live_socket(auth="none")
    with pytest.raises(AbletonAuthError, match="did not ask"):
        AbletonConnection("10.0.0.20", 9877, secret=SECRET).connect()
    assert sock.closed and [command["type"] for command in sock.received] == ["hello"]


def test_an_older_remote_script_is_named_as_the_problem(live_socket):
    live_socket(knows_hello=False)
    with pytest.raises(AbletonAuthError, match="ableton-mcp-install-script"):
        AbletonConnection("10.0.0.20", 9877, secret=SECRET).connect()


def test_auth_failures_carry_a_reason_for_callers(live_socket):
    live_socket(server_secret="a-different-secret-on-the-live-machine-00")
    with pytest.raises(AbletonAuthError) as failure:
        AbletonConnection("10.0.0.20", 9877, secret=SECRET).connect()
    assert failure.value.reason == "rejected"


def test_without_a_secret_nothing_extra_is_sent(live_socket):
    sock = live_socket()
    connection = AbletonConnection("localhost", 9877)
    assert connection.connect() is True
    assert sock.received == []


# ── the server uses the chosen target ────────────────────────────────────────

def test_the_server_connects_to_the_named_target_with_its_secret(targets_file, monkeypatch, live_socket, real_get_connection):
    targets_file({"targets": {"pc": dict(PC, port=9900)}})
    monkeypatch.setenv("ABLETON_TARGET", "pc")
    sock = live_socket()
    connection = real_get_connection()
    assert sock.address == ("10.0.0.20", 9900)
    assert [command["type"] for command in sock.received[:2]] == ["hello", "authenticate"]
    assert connection.secret == SECRET


def test_an_authentication_failure_is_not_retried_and_reaches_the_caller(targets_file, monkeypatch, live_socket, real_get_connection):
    targets_file({"targets": {"pc": PC}})
    monkeypatch.setenv("ABLETON_TARGET", "pc")
    sock = live_socket(server_secret="a-different-secret-on-the-live-machine-00")
    with pytest.raises(AbletonAuthError, match="secret"):
        real_get_connection()
    assert [command["type"] for command in sock.received] == ["hello", "authenticate"]


def test_an_unknown_target_reaches_the_caller_without_connecting(targets_file, monkeypatch, live_socket, real_get_connection):
    monkeypatch.setenv("ABLETON_TARGET", "studio")
    sock = live_socket()
    with pytest.raises(targets.TargetError, match="studio"):
        real_get_connection()
    assert sock.received == [] and not hasattr(sock, "address")


@pytest.mark.parametrize("name", ["ABELTON_TARGET", "ABELTON_HOST", "ALBETON_TARGET", "ABLETON_TARGETS", "ABLETON_TAGRET"])
def test_a_misspelt_variable_is_an_error_not_a_silent_fall_back_to_local(targets_file, monkeypatch, name):
    """A typo once sent a --write run to the local set instead of the remote one."""
    monkeypatch.setenv(name, "pc")
    with pytest.raises(targets.TargetError, match=name):
        targets.load_target()


def test_the_real_variable_names_are_not_mistaken_for_typos(targets_file, monkeypatch):
    for name, value in [("ABLETON_HOST", "10.0.0.7"), ("ABLETON_PORT", "9877"),
                        ("ABLETON_MCP_SAFETY_CONFIG", "/x"), ("ABLETON_MCP_SKIP_SCRIPT_INSTALL", "1")]:
        monkeypatch.setenv(name, value)
    assert targets.load_target().host == "10.0.0.7"
