"""ableton-mcp-remote: set up "Claude on one machine, Live on the other".

On the machine that runs Live:

    ableton-mcp-remote enable --allow <IP of the Claude machine>

writes ~/.config/ableton-mcp/remote.json (listen address, allowlist, a fresh
shared secret) and prints the command to run on the other machine. Restart
Live afterwards. `disable` removes the file, returning Live to local-only.

On the machine that runs Claude:

    ableton-mcp-remote add-target pc --host <IP of the Live machine>

stores the secret in ~/.config/ableton-mcp/targets.json; set ABLETON_TARGET=pc
in the MCP client's config to use it.

When Live runs on Windows and this command runs in WSL, pass --config with the
path in the Windows home (/mnt/c/Users/<you>/.config/ableton-mcp/remote.json):
Live reads the Windows home, not the WSL one.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from pathlib import Path

from .targets import DEFAULT_PORT, MIN_SECRET_LENGTH, TargetError, parse_targets, targets_path

REMOTE_FIELDS = {"listen", "allow_clients", "secret"}


def remote_config_path() -> Path:
    explicit = os.environ.get("ABLETON_MCP_REMOTE_CONFIG")
    return Path(explicit) if explicit else Path.home() / ".config" / "ableton-mcp" / "remote.json"


def _ipv4(value: str) -> str:
    parts = value.split(".")
    if len(parts) != 4 or not all(part.isdigit() and len(part) <= 3 and int(part) <= 255 for part in parts):
        raise argparse.ArgumentTypeError(f"{value!r} is not an IPv4 address such as 10.0.0.12")
    return value


def _write_private(path: Path, content: dict) -> None:
    """Write JSON readable by the user only; the file holds a secret."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as output:
        json.dump(content, output, indent=2)
        output.write("\n")
    os.replace(temporary, path)


def _read_json(path: Path):
    """The parsed file, or None when it does not exist. Raises ValueError when unreadable."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"{path} exists but cannot be read ({error}); fix or delete it first") from error


def check_secret(host: str, port: int, secret: str) -> str:
    """Ask the Live at host whether it accepts the secret.

    Returns "accepted", "rejected", "unreachable" (nothing answered, so nothing
    is known), or a sentence describing any other refusal.
    """
    from .server import AbletonAuthError, AbletonConnection

    connection = AbletonConnection(host, port, secret=secret)
    try:
        return "accepted" if connection.connect() else "unreachable"
    except AbletonAuthError as error:
        return "rejected" if error.reason == "rejected" else str(error)
    finally:
        connection.disconnect()


def _secret(value: str) -> str:
    if len(value) < MIN_SECRET_LENGTH:
        raise argparse.ArgumentTypeError(f"a secret needs at least {MIN_SECRET_LENGTH} characters")
    return value


def enable(args) -> int:
    path = Path(args.config) if args.config else remote_config_path()
    try:
        existing = _read_json(path)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    secret = args.secret
    if secret is None and isinstance(existing, dict) and not args.new_secret:
        kept = existing.get("secret")
        if isinstance(kept, str) and len(kept) >= MIN_SECRET_LENGTH:
            secret = kept
    reused = secret is not None
    # A 4-digit PIN: the two machines share no clipboard, so it is typed by hand.
    secret = secret or "%04d" % secrets.randbelow(10000)
    _write_private(path, {"listen": args.listen, "allow_clients": args.allow, "secret": secret})
    print(f"Wrote {path}")
    print(f"  listening on {args.listen}:{DEFAULT_PORT}, accepting {', '.join(args.allow)}")
    print(f"  secret {'kept' if reused else 'set' if args.secret else 'created'}: {secret}")
    print("If the listen address is new or changed, restart Live (it is read when the Remote Script")
    print("loads) and allow inbound TCP 9877 in this machine's firewall. Then on the Claude machine run:")
    print("  ableton-mcp-remote add-target <name> --host <this machine's IP>")
    print(f"and type {secret} when it asks for the secret.")
    print("The allowlist is the main barrier; a short secret can be guessed, and commands are not")
    print("encrypted. Use this on a network you trust.")
    return 0


def disable(args) -> int:
    path = Path(args.config) if args.config else remote_config_path()
    try:
        path.unlink()
        print(f"Removed {path}. Restart Live; it will accept this machine only.")
    except FileNotFoundError:
        print(f"No {path}: Live already accepts this machine only.")
    return 0


def add_target(args) -> int:
    path = targets_path()
    try:
        existing = _read_json(path)
        if existing is not None:
            parse_targets(existing)
    except (ValueError, TargetError) as error:
        print(f"{error}\nNot changing {path}.", file=sys.stderr)
        return 1
    try:
        secret = args.secret or input("Secret shown by `ableton-mcp-remote enable` on the Live machine: ").strip()
    except EOFError:
        print("\nThere is no keyboard input here to ask on. Pass the secret instead: add --secret <secret>.",
              file=sys.stderr)
        return 1
    entry = {"host": args.host, "port": args.port, "secret": secret}
    content = existing or {"targets": {}}
    content["targets"][args.name] = entry
    try:
        parse_targets(content)
    except TargetError as error:
        print(error, file=sys.stderr)
        return 1
    answer = check_secret(args.host, args.port, secret)
    if answer == "rejected":
        print(f"Live at {args.host}:{args.port} rejected that secret. Check it against the one shown on "
              "the Live machine and run this again. Nothing was saved.", file=sys.stderr)
        return 1
    if answer not in ("accepted", "unreachable"):
        print(f"{answer}\nNothing was saved.", file=sys.stderr)
        return 1
    _write_private(path, content)
    print(f"Saved target {args.name!r} ({args.host}:{args.port}) in {path}")
    if answer == "accepted":
        print("Live accepted the secret.")
    else:
        print(f"The secret was not checked: nothing answered at {args.host}:{args.port}. Is Live running there "
              "with remote mode on, and is the firewall open?")
    print(f"Set ABLETON_TARGET={args.name} in the MCP client's config to drive that Live; unset it for local.")
    return 0


def status(args) -> int:
    path = Path(args.config) if args.config else remote_config_path()
    print("Live on this machine:")
    try:
        config = _read_json(path)
    except ValueError as error:
        config = None
        print(f"  {error}\n  Live falls back to this machine only while the file is broken.")
    else:
        if config is None:
            print(f"  accepts this machine only (no {path})")
        elif not isinstance(config, dict) or set(config) != REMOTE_FIELDS:
            print(f"  {path} is not a valid remote config; Live accepts this machine only")
        else:
            print(f"  listens on {config['listen']}:{DEFAULT_PORT}, accepts {', '.join(map(str, config['allow_clients']))} with the secret ({path})")
    path = targets_path()
    print("Targets this machine can drive:")
    try:
        existing = _read_json(path)
        known = parse_targets(existing) if existing is not None else {}
    except (ValueError, TargetError) as error:
        print(f"  {error}")
        return 0
    print("  local (Live on this machine)")
    for name, target in sorted(known.items()):
        print(f"  {name}: {target.host}:{target.port}, {'with' if target.secret else 'no'} secret")
    chosen = os.environ.get("ABLETON_TARGET")
    print(f"ABLETON_TARGET in this shell: {chosen or 'not set (local)'}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="ableton-mcp-remote", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)

    on = commands.add_parser("enable", help="Live machine: accept the Claude machine over the network")
    on.add_argument("--allow", action="append", type=_ipv4, required=True, metavar="IP",
                    help="IPv4 address of a machine allowed to connect (repeatable)")
    on.add_argument("--listen", type=_ipv4, default="0.0.0.0", metavar="IP",
                    help="address Live listens on (default 0.0.0.0: every interface)")
    on.add_argument("--new-secret", action="store_true", help="replace the secret with a new 4-digit PIN")
    on.add_argument("--secret", type=_secret, help="use this secret instead of a generated PIN")
    on.add_argument("--config", metavar="PATH", help="write this file instead of ~/.config/ableton-mcp/remote.json")
    on.set_defaults(run=enable)

    off = commands.add_parser("disable", help="Live machine: go back to local only")
    off.add_argument("--config", metavar="PATH")
    off.set_defaults(run=disable)

    add = commands.add_parser("add-target", help="Claude machine: remember a Live on another machine")
    add.add_argument("name")
    add.add_argument("--host", required=True)
    add.add_argument("--port", type=int, default=DEFAULT_PORT)
    add.add_argument("--secret", help="omit to be asked for it")
    add.set_defaults(run=add_target)

    show = commands.add_parser("status", help="show both files, without secrets")
    show.add_argument("--config", metavar="PATH", help="the Live machine's remote.json, if not in this home")
    show.set_defaults(run=status)

    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
