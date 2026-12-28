"""Which Ableton Live the MCP server drives.

With nothing set it is Live on this machine (localhost:9877, or ABLETON_HOST /
ABLETON_PORT). Setting ABLETON_TARGET to a name picks an entry from
~/.config/ableton-mcp/targets.json instead:

    {"targets": {"pc": {"host": "10.0.0.20", "port": 9877, "secret": "..."}}}

`port` defaults to 9877. `secret` is the shared secret from remote.json on the
Live machine; a Live reached over the network refuses clients without it.
"""
from __future__ import annotations

import difflib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional

DEFAULT_HOST = "localhost"
DEFAULT_PORT = 9877
MIN_SECRET_LENGTH = 4


class TargetError(ValueError):
    """The chosen target cannot be resolved; nothing is connected."""


@dataclass(frozen=True)
class Target:
    name: str
    host: str
    port: int
    secret: Optional[str] = field(default=None, repr=False)

    @property
    def is_remote(self) -> bool:
        """True when Live runs on another machine, so its disk is not ours."""
        host = self.host.strip().lower()
        if host in ("localhost", "::1"):
            return False
        parts = host.split(".")
        return not (len(parts) == 4 and parts[0] == "127" and all(part.isdigit() for part in parts))


def targets_path(environ: Mapping[str, str] = os.environ) -> Path:
    explicit = environ.get("ABLETON_MCP_TARGETS_CONFIG")
    return Path(explicit) if explicit else Path.home() / ".config" / "ableton-mcp" / "targets.json"


def parse_targets(raw) -> dict[str, Target]:
    if not isinstance(raw, dict) or set(raw) != {"targets"} or not isinstance(raw["targets"], dict):
        raise TargetError('targets.json must be an object with one field, "targets"')
    parsed = {}
    for name, entry in raw["targets"].items():
        where = f"target {name!r}"
        if not isinstance(entry, dict) or set(entry) - {"host", "port", "secret"}:
            raise TargetError(f"{where} accepts only host, port and secret")
        host, port = entry.get("host"), entry.get("port", DEFAULT_PORT)
        if not isinstance(host, str) or not host.strip():
            raise TargetError(f"{where} needs a host")
        if type(port) is not int or not 1 <= port <= 65535:
            raise TargetError(f"{where}: port must be an integer 1..65535")
        secret = entry.get("secret") if "secret" in entry else None
        if "secret" in entry and (not isinstance(secret, str) or len(secret) < MIN_SECRET_LENGTH):
            raise TargetError(f"{where}: secret must be a string of at least {MIN_SECRET_LENGTH} characters")
        parsed[name] = Target(name, host.strip(), port, secret)
    return parsed


def read_targets(path: Path) -> dict[str, Target]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise TargetError(f"no targets.json at {path}") from None
    except OSError as error:
        raise TargetError(f"cannot read {path}: {error}") from error
    try:
        return parse_targets(json.loads(text))
    except json.JSONDecodeError as error:
        raise TargetError(f"{path} is not valid JSON: {error}") from error


TARGET_VARIABLES = ("ABLETON_TARGET", "ABLETON_HOST", "ABLETON_PORT")


def _refuse_misspelt_variables(environ: Mapping[str, str]) -> None:
    """A typo such as ABELTON_TARGET would otherwise mean "local", silently,
    and a write meant for the other machine would land in the set on this one."""
    for name in environ:
        if name in TARGET_VARIABLES or name.startswith("ABLETON_MCP_"):
            continue
        for known in TARGET_VARIABLES:
            if difflib.SequenceMatcher(None, name.upper(), known).ratio() >= 0.85:
                raise TargetError(
                    f"environment variable {name} is set; did you mean {known}? "
                    "Nothing was connected, so nothing was sent to the wrong Live.")


def load_target(environ: Mapping[str, str] = os.environ) -> Target:
    _refuse_misspelt_variables(environ)
    name = (environ.get("ABLETON_TARGET") or "").strip()
    if not name:
        try:
            port = int(environ.get("ABLETON_PORT") or DEFAULT_PORT)
        except ValueError:
            raise TargetError("ABLETON_PORT must be a number") from None
        return Target("local", environ.get("ABLETON_HOST") or DEFAULT_HOST, port)
    path = targets_path(environ)
    if name == "local" and not path.exists():
        return Target("local", DEFAULT_HOST, DEFAULT_PORT)
    if not path.exists():
        raise TargetError(f"ABLETON_TARGET is {name!r}, but there is no targets.json at {path}")
    known = read_targets(path)
    if name in known:
        return known[name]
    if name == "local":
        return Target("local", DEFAULT_HOST, DEFAULT_PORT)
    listed = ", ".join(sorted(known)) or "none"
    raise TargetError(f"ABLETON_TARGET is {name!r}, but {path} defines: {listed}")
