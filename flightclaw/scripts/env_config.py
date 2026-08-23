"""Shared .env loading and typed env accessors for FlightClaw.

daily_check.py historically parsed a .env by hand, while the scan and API paths
never loaded it at all — so anything configured there was invisible to them.
Centralising it here means the proxy/fetcher settings behave the same whether a
request arrives from a scheduler, the API, or a CLI run.

Config lives in `flight_claw/.env`. When the real values live somewhere else —
a shared .env used by several apps, a secrets mount, a path a container maps in
— point at it from there:

    FLIGHTCLAW_ENV_FILE=../.env

Comma-separated for several files; relative paths resolve against the checkout.
This used to be hardcoded to the parent directory, which meant a fresh clone
outside that one layout silently read no config at all.
"""

import os

_HERE = os.path.dirname(os.path.abspath(__file__))
PKG_ROOT = os.path.abspath(os.path.join(_HERE, ".."))            # flight_claw/flightclaw
PROJECT_ROOT = os.path.abspath(os.path.join(_HERE, "..", ".."))  # flight_claw

_loaded = False


def _parse_env_file(env_path: str):
    """Parse key=value lines from a .env file into os.environ (never override)."""
    try:
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))
    except FileNotFoundError:
        pass


def env_files() -> list[str]:
    """Absolute paths of the .env files to load, in precedence order.

    flight_claw/.env comes first so a local value beats a shared one; the files
    named by FLIGHTCLAW_ENV_FILE follow. That variable is read from the real
    environment *and* from flight_claw/.env, so a one-line pointer file is
    enough to keep secrets outside the checkout.
    """
    paths = [os.path.join(PROJECT_ROOT, ".env")]
    _parse_env_file(paths[0])  # so the pointer below can come from that file
    raw = os.environ.get("FLIGHTCLAW_ENV_FILE", "")
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        paths.append(item if os.path.isabs(item)
                     else os.path.abspath(os.path.join(PROJECT_ROOT, item)))
    return paths


def load_env():
    """Load the configured .env files once per process.

    Real environment variables always win (setdefault), so scheduler units and
    shell exports keep their override power.
    """
    global _loaded
    if _loaded:
        return
    _loaded = True
    for path in env_files():
        _parse_env_file(path)


def env_str(key: str, default: str = "") -> str:
    load_env()
    return (os.environ.get(key) or "").strip() or default


def env_int(key: str, default: int) -> int:
    try:
        return int(env_str(key) or default)
    except ValueError:
        return default


def env_float(key: str, default: float) -> float:
    try:
        return float(env_str(key) or default)
    except ValueError:
        return default


def env_bool(key: str, default: bool = False) -> bool:
    raw = env_str(key).lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def env_list(key: str) -> list[str]:
    """Comma-separated list, blanks stripped. Empty/unset → []."""
    return [item.strip() for item in env_str(key).split(",") if item.strip()]
