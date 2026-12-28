"""Live side of remote mode: who may connect to the Remote Script, and how a
client on another machine proves it holds the shared secret."""
import hashlib
import hmac
import json

import pytest

from tests.test_remote_script_bridge import FakeClient, _load_script_module, make_instance

SECRET = "correct-horse-battery-staple-0123456789"
CLIENT_NONCE = "ab" * 16
ALLOWED, STRANGER = "10.0.0.12", "10.0.0.99"
VALID = {"listen": "0.0.0.0", "allow_clients": [ALLOWED], "secret": SECRET}


def mac(role, nonce, client_nonce=CLIENT_NONCE, secret=SECRET):
    """The proof each side sends, derived here without the script's own code."""
    message = "ableton-mcp|%s|%s|%s" % (role, nonce, client_nonce)
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


@pytest.fixture
def remote_config(monkeypatch, tmp_path):
    """Write the Live machine's remote.json; returns the writer for edits."""
    path = tmp_path / "remote.json"
    monkeypatch.setenv("ABLETON_MCP_REMOTE_CONFIG", str(path))

    def write(config):
        path.write_text(config if isinstance(config, str) else json.dumps(config))
    return write


@pytest.fixture
def rs(monkeypatch, tmp_path):
    # No remote.json unless a test writes one.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.delenv("ABLETON_MCP_REMOTE_CONFIG", raising=False)
    module = _load_script_module()
    monkeypatch.setattr(module, "AUTH_FAILURE_DELAY", 0)
    return module


# ── remote.json ──────────────────────────────────────────────────────────────

def test_a_complete_config_is_accepted(rs):
    assert rs.validate_remote_config(dict(VALID)) == VALID


def test_a_four_digit_pin_is_a_valid_secret_and_three_digits_are_not(rs):
    assert rs.validate_remote_config(dict(VALID, secret="4827"))["secret"] == "4827"
    with pytest.raises(ValueError):
        rs.validate_remote_config(dict(VALID, secret="482"))


@pytest.mark.parametrize("change", [
    {"listen": "example.com"}, {"listen": "0.0.0"}, {"listen": "256.0.0.1"}, {"listen": 0},
    {"allow_clients": []}, {"allow_clients": ALLOWED}, {"allow_clients": ["10.0.0.0/24"]},
    {"allow_clients": ["pc.local"]}, {"allow_clients": [ALLOWED, 7]},
    {"secret": "abc"}, {"secret": 4827}, {"secret": ""},
    {"port": 9877},
])
def test_a_malformed_config_is_rejected(rs, change):
    with pytest.raises(ValueError):
        rs.validate_remote_config(dict(VALID, **change))


@pytest.mark.parametrize("missing", ["listen", "allow_clients", "secret"])
def test_every_field_is_required(rs, missing):
    config = dict(VALID)
    del config[missing]
    with pytest.raises(ValueError):
        rs.validate_remote_config(config)


def test_without_a_config_the_script_listens_on_loopback_only(rs):
    assert rs.load_remote_config() is None
    assert rs.bind_address() == ("127.0.0.1", None)


def test_a_valid_config_sets_the_listen_address(rs, remote_config):
    remote_config(dict(VALID, listen="10.0.0.20"))
    assert rs.bind_address() == ("10.0.0.20", None)


@pytest.mark.parametrize("broken", ["{not json", json.dumps(dict(VALID, secret="abc")), json.dumps([])])
def test_a_broken_config_falls_back_to_loopback_and_says_why(rs, remote_config, broken):
    remote_config(broken)
    host, problem = rs.bind_address()
    assert host == "127.0.0.1"
    assert problem


def test_a_configured_but_missing_file_falls_back_to_loopback(rs, monkeypatch, tmp_path):
    monkeypatch.setenv("ABLETON_MCP_REMOTE_CONFIG", str(tmp_path / "nowhere.json"))
    host, problem = rs.bind_address()
    assert host == "127.0.0.1" and problem


def test_an_environment_variable_alone_no_longer_opens_the_port(monkeypatch, rs):
    """ABLETON_MCP_HOST used to widen the bind address with no authentication."""
    monkeypatch.setenv("ABLETON_MCP_HOST", "0.0.0.0")
    assert _load_script_module().bind_address()[0] == "127.0.0.1"


# ── the gate on each connection ──────────────────────────────────────────────

def test_a_local_client_needs_no_secret(rs, remote_config):
    remote_config(VALID)
    gate = rs.ConnectionGate("127.0.0.1")
    assert gate.admitted
    assert gate.handle({"type": "get_session_info"}) is None          # goes on to normal dispatch
    reply, close = rs.ConnectionGate("127.0.0.1").handle({"type": "hello"})
    assert reply["result"]["auth"] == "none" and not close


def test_without_a_config_no_remote_peer_is_admitted(rs):
    assert not rs.ConnectionGate(ALLOWED).admitted


def test_a_peer_off_the_allowlist_is_not_admitted(rs, remote_config):
    remote_config(VALID)
    assert not rs.ConnectionGate(STRANGER).admitted
    assert rs.ConnectionGate(ALLOWED).admitted


def test_a_broken_config_admits_no_remote_peer(rs, remote_config):
    remote_config(dict(VALID, secret="abc"))
    assert not rs.ConnectionGate(ALLOWED).admitted


@pytest.mark.parametrize("command", [
    {"type": "get_session_info"}, {"type": "set_tempo", "params": {"tempo": 200}},
    {"type": "get_script_info"}, {}, "not a command", None,
])
def test_an_allowed_peer_gets_nothing_before_it_authenticates(rs, remote_config, command):
    remote_config(VALID)
    reply, close = rs.ConnectionGate(ALLOWED).handle(command)
    assert reply["status"] == "error" and reply["error"]["code"] == "auth_required"
    assert close


def hello(gate):
    reply, close = gate.handle({"type": "hello"})
    assert reply["status"] == "success" and not close
    assert reply["result"]["auth"] == "hmac-sha256"
    return reply["result"]["nonce"]


def authenticate(gate, proof, client_nonce=CLIENT_NONCE):
    return gate.handle({"type": "authenticate", "params": {"client_nonce": client_nonce, "mac": proof}})


def test_the_right_secret_authenticates_and_live_proves_itself_back(rs, remote_config):
    remote_config(VALID)
    gate = rs.ConnectionGate(ALLOWED)
    nonce = hello(gate)
    reply, close = authenticate(gate, mac("client", nonce))
    assert reply["status"] == "success" and not close
    assert reply["result"]["mac"] == mac("server", nonce)
    assert gate.handle({"type": "set_tempo", "params": {"tempo": 120}}) is None


def test_the_secret_itself_never_appears_in_a_reply(rs, remote_config):
    remote_config(VALID)
    gate = rs.ConnectionGate(ALLOWED)
    nonce = hello(gate)
    replies = [gate.handle({"type": "hello"})[0], authenticate(gate, mac("client", nonce))[0]]
    assert SECRET not in json.dumps(replies)


@pytest.mark.parametrize("proof", [
    lambda nonce: mac("client", nonce, secret="another-secret-of-sufficient-length-000"),
    lambda nonce: mac("server", nonce),                 # the server's own proof, reflected
    lambda nonce: mac("client", "0" * len(nonce)),      # a proof for some other nonce
    lambda nonce: "", lambda nonce: None, lambda nonce: 7,
])
def test_a_wrong_proof_is_refused_and_the_connection_closed(rs, remote_config, proof):
    remote_config(VALID)
    gate = rs.ConnectionGate(ALLOWED)
    reply, close = authenticate(gate, proof(hello(gate)))
    assert reply["error"]["code"] == "auth_failed" and close
    reply, close = gate.handle({"type": "get_session_info"})
    assert reply["error"]["code"] == "auth_required"


def test_a_proof_recorded_on_one_connection_fails_on_the_next(rs, remote_config):
    remote_config(VALID)
    first, second = rs.ConnectionGate(ALLOWED), rs.ConnectionGate(ALLOWED)
    recorded = mac("client", hello(first))
    assert hello(second) != hello(first)
    reply, close = authenticate(second, recorded)
    assert reply["error"]["code"] == "auth_failed" and close


def test_authenticating_without_asking_for_a_nonce_first_is_refused(rs, remote_config):
    remote_config(VALID)
    reply, close = authenticate(rs.ConnectionGate(ALLOWED), mac("client", ""))
    assert reply["status"] == "error" and close


@pytest.mark.parametrize("client_nonce", ["", "short", "zz" * 16, "ab" * 200, 5, None])
def test_a_malformed_client_nonce_is_refused(rs, remote_config, client_nonce):
    remote_config(VALID)
    gate = rs.ConnectionGate(ALLOWED)
    nonce = hello(gate)
    proof = mac("client", nonce, client_nonce=client_nonce if isinstance(client_nonce, str) else "")
    reply, close = authenticate(gate, proof, client_nonce=client_nonce)
    assert reply["status"] == "error" and close


def test_the_script_says_what_machine_it_runs_on(rs):
    info = make_instance(rs)._get_script_info()
    assert info["platform"] in ("win32", "darwin", "linux")
    assert info["remote_auth"] == "hmac-sha256"


# ── through the socket handler ───────────────────────────────────────────────

class ConversingClient(FakeClient):
    """Sends each step only after reading the reply to the one before."""

    def __init__(self, steps):
        FakeClient.__init__(self, [])
        self._steps = list(steps)

    def replies(self):
        return [json.loads(frame.decode("utf-8")) for frame in self.sent]

    def recv(self, _size):
        if not self._steps:
            return b""
        return json.dumps(self._steps.pop(0)(self.replies())).encode("utf-8")


def serve(rs, client, peer):
    inst = make_instance(rs)
    inst.running = True
    reached = []

    def process(command, client=None):
        reached.append(command["type"])
        return {"status": "success", "result": {}}

    inst._process_command = process
    inst._handle_client(client, peer)
    return reached


def test_an_unauthenticated_remote_command_never_reaches_live(rs, remote_config):
    remote_config(VALID)
    client = ConversingClient([lambda replies: {"type": "set_tempo", "params": {"tempo": 200}},
                               lambda replies: {"type": "set_tempo", "params": {"tempo": 200}}])
    assert serve(rs, client, ALLOWED) == []
    assert [reply["error"]["code"] for reply in client.replies()] == ["auth_required"]
    assert client.closed


def test_a_peer_off_the_allowlist_is_closed_without_a_reply(rs, remote_config):
    remote_config(VALID)
    client = ConversingClient([lambda replies: {"type": "hello"}])
    assert serve(rs, client, STRANGER) == []
    assert client.sent == [] and client.closed


def test_an_authenticated_remote_client_reaches_live(rs, remote_config):
    remote_config(VALID)
    client = ConversingClient([
        lambda replies: {"type": "hello"},
        lambda replies: {"type": "authenticate", "params": {
            "client_nonce": CLIENT_NONCE, "mac": mac("client", replies[0]["result"]["nonce"])}},
        lambda replies: {"type": "get_session_info"},
    ])
    assert serve(rs, client, ALLOWED) == ["get_session_info"]


def test_a_local_client_still_works_with_no_handshake(rs):
    client = ConversingClient([lambda replies: {"type": "get_session_info"}])
    assert serve(rs, client, "127.0.0.1") == ["get_session_info"]


# ── the real client against the real script ──────────────────────────────────

def converse(rs, peer, secret):
    """Connect the MCP server's own connection class to the script's handler."""
    import socket
    import threading

    from MCP_Server.server import AbletonConnection

    live_end, claude_end = socket.socketpair()
    inst = make_instance(rs)
    inst.running = True
    reached = []

    def process(command, client=None):
        reached.append(command["type"])
        return {"status": "success", "result": {"tempo": 96.0}}

    inst._process_command = process
    worker = threading.Thread(target=inst._handle_client, args=(live_end, peer), daemon=True)
    worker.start()
    connection = AbletonConnection("10.0.0.20", 9877, sock=claude_end, secret=secret)
    try:
        connection._authenticate()
        return connection.send_command("get_session_info"), reached
    finally:
        connection.disconnect()
        worker.join(5)


def test_client_and_script_agree_on_the_handshake(rs, remote_config):
    remote_config(VALID)
    assert converse(rs, ALLOWED, SECRET) == ({"tempo": 96.0}, ["get_session_info"])


def test_client_with_the_wrong_secret_is_turned_away_by_the_script(rs, remote_config):
    from MCP_Server.server import AbletonAuthError

    remote_config(VALID)
    with pytest.raises(AbletonAuthError, match="rejected the secret"):
        converse(rs, ALLOWED, "not-the-secret-that-live-was-given-000000")
