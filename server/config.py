"""Configuration: one TOML file, a handful of environment overrides, and a refusal to guess.

Precedence, highest first: environment variable, config file, built-in default. The config file
is whatever `--config PATH` names, or `$WEEKLY_CONFIG` if that is not given, or nothing at all —
running with no file and no env is legal and gets you the defaults, except for the data directory,
which has no default because guessing where somebody's records live is not a thing this program
is allowed to do.

Every problem found here is fatal and reported as one line on stderr with exit code 2. A server
that starts with a timezone it cannot load or a data directory it cannot write to would fail later,
in the middle of somebody's week, with a worse message.
"""
from __future__ import annotations

import os
import sys
import tomllib
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

PROG = "weekly-report"

DEFAULT_BIND = "127.0.0.1"
DEFAULT_PORT = 8383
DEFAULT_TIMEZONE = "UTC"
DEFAULT_SESSION_TTL_HOURS = 168  # seven days
DEFAULT_MAX_DRAFT_BYTES = 262_144  # 256 KiB


@dataclass(frozen=True, kw_only=True)
class Config:
    """Everything the server needs to know before it opens a socket."""

    bind: str = DEFAULT_BIND
    port: int = DEFAULT_PORT
    # Empty means "derive it from bind and port" — see __post_init__. It is a sentinel rather than
    # None so the attribute is always a str for everybody who reads it.
    base_url: str = ""
    data_dir: Path
    timezone: str = DEFAULT_TIMEZONE
    session_ttl_hours: int = DEFAULT_SESSION_TTL_HOURS
    max_draft_bytes: int = DEFAULT_MAX_DRAFT_BYTES
    # Every `Host:` header the MCP endpoint will answer to. Empty means "derive it" — see
    # __post_init__ and `derived_allowed_hosts`.
    allowed_hosts: list[str] = field(default_factory=list)
    # Where `backup --push` mirrors the record to. Empty — the default — means it pushes nowhere
    # and the backup is the local pair of files in `backups/`, exactly as before.
    #
    # This is a remote for the DATA directory's own git repository, which tracks `weeks/`,
    # `week.py` and its `.gitignore` and nothing else. It is NOT the repository this code was
    # cloned from: the code is public and replaceable, the weeks are neither, and a `git pull` of
    # a code update into a repository full of somebody's reports is a bad afternoon.
    backup_remote: str = ""
    # The private key `backup --push` presents to that remote. Empty means "whatever ssh would do
    # on its own" — an agent, or ~/.ssh/id_*, which is right on a laptop and wrong on a server,
    # where the process has no agent and no home worth speaking of.
    backup_ssh_key: str = ""

    def __post_init__(self) -> None:
        # frozen dataclasses are written through object.__setattr__; this is the documented idiom.
        object.__setattr__(self, "data_dir", Path(self.data_dir))
        base = self.base_url.strip().rstrip("/") or f"http://{self.bind}:{self.port}"
        object.__setattr__(self, "base_url", base)
        hosts = [h.strip() for h in self.allowed_hosts if str(h).strip()]
        object.__setattr__(self, "allowed_hosts", hosts or derived_allowed_hosts(base, self.bind, self.port))


def derived_allowed_hosts(base_url: str, bind: str, port: int) -> list[str]:
    """The `Host:` headers this server answers MCP on when nobody has listed them.

    The MCP transport carries DNS-rebinding protection, and out of the box it only trusts
    `localhost` and `127.0.0.1`. That is right for a laptop and wrong for this server: colleagues'
    agents connect by the LAN address somebody typed, and a Host the transport has never heard of
    is refused before any tool runs — a 421 with nothing in the log about why. So the default names
    every address this instance is actually reachable at: what it binds, what `base_url` says
    people type, and loopback for an agent running on the server itself.

    Order is fixed and duplicates are dropped, so the list an operator sees in a log is stable and
    reads as a set rather than as a history of how it was built. A bare host with no port is kept
    beside the host:port form because a request through a reverse proxy on 80 or 443 sends one.
    """
    out: list[str] = [f"{bind}:{port}", bind]
    netloc = urlsplit(base_url).netloc
    # `user:pass@host:port` is legal in a URL and never appears in a Host header.
    _, _, hostport = netloc.rpartition("@")
    if hostport:
        out.append(hostport)
        # http://weekly.example on port 80 is reached with `Host: weekly.example`, and an agent
        # that was told the port sends `Host: weekly.example:80`. Both are the same server.
        if ":" not in hostport.rpartition("]")[2]:
            out.append(f"{hostport}:{port}")
    out += [f"localhost:{port}", f"127.0.0.1:{port}"]
    seen: dict[str, None] = {}
    for host in out:
        if host:
            seen.setdefault(host, None)
    return list(seen)


def probe_writable(path: Path) -> bool:
    """Create and delete a dotfile in `path`. The only honest answer to "can we write here".

    Checking the mode bits would lie on a read-only mount, on a full disk, and under SELinux.
    Used twice: once at startup, so a bad directory stops the process, and again on every
    /healthz, so a directory that goes read-only later is visible without reading the logs.
    """
    probe = Path(path) / f".weekly-write-probe-{uuid.uuid4().hex}"
    try:
        probe.write_bytes(b"")
    except OSError:
        return False
    try:
        probe.unlink()
    except OSError:
        # We can create but not remove: half-broken, and it would litter. Not writable.
        return False
    return True


def load_config(path: str | os.PathLike[str] | None = None) -> Config:
    """Build a Config from `path` (or $WEEKLY_CONFIG), the environment, and the defaults.

    Exits the process with code 2 and one line on stderr if anything is unusable.
    """
    source = path if path is not None else os.environ.get("WEEKLY_CONFIG")
    table = _read_toml(Path(source)) if source else {}
    where = f"in {source}" if source else "in the config file"

    server = _table(table, "server", where)
    data = _table(table, "data", where)
    time_ = _table(table, "time", where)
    auth = _table(table, "auth", where)
    limits = _table(table, "limits", where)
    backup = _table(table, "backup", where)

    bind_raw, bind_from = _pick("WEEKLY_BIND", server.get("bind"), DEFAULT_BIND, where)
    bind = _as_str(bind_raw, "bind", bind_from)

    port_raw, port_from = _pick("WEEKLY_PORT", server.get("port"), DEFAULT_PORT, where)
    port = _as_int(port_raw, "port", port_from)
    if not 1 <= port <= 65535:
        _die(f"port must be between 1 and 65535; got {port} ({port_from}).")

    base_raw, base_from = _pick("WEEKLY_BASE_URL", server.get("base_url"), "", where)
    base_url = _as_str(base_raw, "base_url", base_from)

    hosts_raw, hosts_from = _pick("WEEKLY_ALLOWED_HOSTS", server.get("allowed_hosts"), None, where)
    allowed_hosts = _as_host_list(hosts_raw, "allowed_hosts", hosts_from)

    dir_raw, dir_from = _pick("WEEKLY_DATA_DIR", data.get("dir"), None, where)
    if dir_raw is None or not str(dir_raw).strip():
        _die(
            "no data directory configured: set [data] dir in the config file or WEEKLY_DATA_DIR "
            "in the environment. This server will not guess where the records live."
        )
    data_dir = Path(_as_str(dir_raw, "data dir", dir_from)).expanduser().resolve()
    _ensure_usable_dir(data_dir, dir_from)

    tz_raw, tz_from = _pick("WEEKLY_TIMEZONE", time_.get("timezone"), DEFAULT_TIMEZONE, where)
    timezone = _as_str(tz_raw, "timezone", tz_from)
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        _die(
            f"unknown timezone {timezone!r} ({tz_from}): give an IANA name such as "
            f"Asia/Ho_Chi_Minh or UTC, and check that the tzdata package is installed."
        )

    ttl_raw, ttl_from = _pick(
        "WEEKLY_SESSION_TTL_HOURS", auth.get("session_ttl_hours"), DEFAULT_SESSION_TTL_HOURS, where
    )
    session_ttl_hours = _as_int(ttl_raw, "session_ttl_hours", ttl_from)
    if session_ttl_hours < 1:
        _die(f"session_ttl_hours must be at least 1; got {session_ttl_hours} ({ttl_from}).")

    draft_raw, draft_from = _pick(
        "WEEKLY_MAX_DRAFT_BYTES", limits.get("max_draft_bytes"), DEFAULT_MAX_DRAFT_BYTES, where
    )
    max_draft_bytes = _as_int(draft_raw, "max_draft_bytes", draft_from)
    if max_draft_bytes < 1:
        _die(f"max_draft_bytes must be at least 1; got {max_draft_bytes} ({draft_from}).")

    remote_raw, remote_from = _pick("WEEKLY_BACKUP_REMOTE", backup.get("remote"), "", where)
    backup_remote = _as_str(remote_raw, "backup remote", remote_from).strip()
    # A remote that begins with `-` would be read by git as an option rather than an address. It is
    # refused at startup, where an operator is looking, rather than at 3 a.m. inside a timer.
    if backup_remote.startswith("-"):
        _die(f"backup remote must not start with '-'; got {backup_remote!r} ({remote_from}).")

    key_raw, key_from = _pick("WEEKLY_BACKUP_SSH_KEY", backup.get("ssh_key"), "", where)
    backup_ssh_key = _as_str(key_raw, "backup ssh_key", key_from).strip()
    if backup_ssh_key:
        key_path = Path(backup_ssh_key).expanduser()
        # Checked at startup, where an operator is watching, rather than at 3 a.m. inside a timer.
        if not key_path.is_file():
            _die(f"backup ssh_key {backup_ssh_key} is not a file ({key_from}).")
        backup_ssh_key = str(key_path)

    return Config(
        bind=bind,
        port=port,
        base_url=base_url,
        data_dir=data_dir,
        timezone=timezone,
        session_ttl_hours=session_ttl_hours,
        max_draft_bytes=max_draft_bytes,
        allowed_hosts=allowed_hosts,
        backup_remote=backup_remote,
        backup_ssh_key=backup_ssh_key,
    )


# --- the plumbing under load_config ------------------------------------------------------------


def _die(message: str) -> NoReturn:
    """One line on stderr, exit 2. Every configuration failure ends here."""
    print(f"{PROG}: {message}", file=sys.stderr, flush=True)
    raise SystemExit(2)


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        with open(path, "rb") as handle:
            return tomllib.load(handle)
    except FileNotFoundError:
        _die(f"config file {path} does not exist.")
    except IsADirectoryError:
        _die(f"config file {path} is a directory, not a file.")
    except PermissionError:
        _die(f"config file {path} cannot be read by this user.")
    except tomllib.TOMLDecodeError as exc:
        _die(f"config file {path} is not valid TOML: {exc}")
    except OSError as exc:
        _die(f"config file {path} cannot be read: {exc.strerror or exc}")


def _table(table: dict[str, Any], name: str, where: str) -> dict[str, Any]:
    """One `[section]` of the config, or an empty one. A section of the wrong type is fatal."""
    value = table.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        _die(f"[{name}] {where} must be a section, not a single value.")
    return value


def _pick(env_name: str, from_file: Any, default: Any, where: str) -> tuple[Any, str]:
    """Resolve one setting and say where it came from, so an error can name the place to fix."""
    from_env = os.environ.get(env_name)
    if from_env is not None:
        return from_env, f"from ${env_name}"
    if from_file is not None:
        return from_file, f"{where}"
    return default, "the built-in default"


def _as_str(value: Any, what: str, origin: str) -> str:
    if not isinstance(value, str):
        _die(f"{what} must be text; got {value!r} ({origin}).")
    return value.strip()


def _as_int(value: Any, what: str, origin: str) -> int:
    # bool is a subclass of int, so `port = true` would otherwise sail through as 1.
    if isinstance(value, bool):
        _die(f"{what} must be a whole number, not true/false ({origin}).")
    if isinstance(value, int):
        return value
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        _die(f"{what} must be a whole number; got {value!r} ({origin}).")


def _as_host_list(value: Any, what: str, origin: str) -> list[str]:
    """A TOML array of hosts, or a comma-separated environment variable, or nothing at all.

    Nothing at all is `[]`, which Config reads as "derive them" — not as "trust no host", because
    a server that answered nobody would be a configuration mistake with no message attached to it.
    """
    if value is None:
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, list):
        for item in value:
            if not isinstance(item, str):
                _die(f"{what} must be a list of host names; got {item!r} ({origin}).")
        return [item.strip() for item in value if item.strip()]
    _die(f"{what} must be a list of host names; got {value!r} ({origin}).")


def _ensure_usable_dir(path: Path, origin: str) -> None:
    """The data directory must exist, be a directory, and be writable — or we do not start."""
    if path.exists() and not path.is_dir():
        _die(f"data dir {path} exists but is not a directory ({origin}).")
    if not path.exists():
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            _die(f"data dir {path} does not exist and cannot be created: {exc.strerror or exc} ({origin}).")
    if not probe_writable(path):
        _die(f"data dir {path} is not writable by this user ({origin}).")
