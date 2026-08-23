"""Proxy rotation for Google Flights requests.

Google soft rate-limits per source IP: past a threshold it stops returning HTTP
429 and instead hands back an *empty* result for every request (see
search_utils._raw_search). One exit IP therefore caps scan throughput no matter
how the retry logic is tuned — the only real fixes are to slow down or to spread
requests across IPs. This module provides the second option.

Configure in Arthur_App/.env:

    FLIGHTCLAW_PROXIES=http://user:pass@host1:port,socks5://host2:1080
    FLIGHTCLAW_PROXY_COOLDOWN=120      # seconds to bench a proxy after a block
    FLIGHTCLAW_PROXY_ALLOW_DIRECT=1    # also rotate through the direct connection

Unset → acquire() always yields None and every caller falls through to the
direct connection, byte-for-byte the behaviour that existed before. Nothing in
this module activates until FLIGHTCLAW_PROXIES has at least one entry.
"""

import threading
import time
from dataclasses import dataclass, field

from env_config import env_bool, env_float, env_list

# Sentinel for "no proxy" so the direct connection can take part in rotation as
# a peer of the real proxies rather than being a separate special case.
DIRECT = None

_DEFAULT_COOLDOWN = 120.0
_MAX_COOLDOWN = 900.0


@dataclass
class _Entry:
    url: str | None
    last_used: float = 0.0
    strikes: int = 0
    blocked_until: float = 0.0
    successes: int = 0
    failures: int = 0

    @property
    def label(self) -> str:
        return self.url or "direct"

    def healthy(self, now: float) -> bool:
        return now >= self.blocked_until


class ProxyPool:
    """Thread-safe rotation over proxy URLs with per-proxy cooldown.

    Selection picks the healthy entry that has gone longest without use, which
    spreads load evenly across scan worker threads. Strict round-robin would
    clump under concurrency because several workers can grab the same index
    before any of them records a use.
    """

    def __init__(self, urls: list[str], cooldown: float = _DEFAULT_COOLDOWN,
                 allow_direct: bool = False):
        entries = [_Entry(url=u) for u in urls]
        # The direct connection is only worth rotating in when proxies exist;
        # with an empty pool it is the sole path anyway.
        if entries and allow_direct:
            entries.append(_Entry(url=DIRECT))
        self._entries = entries
        self._cooldown = cooldown
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self._entries)

    def acquire(self) -> str | None:
        """Return the proxy URL to use next, or None for a direct connection."""
        if not self._entries:
            return DIRECT
        now = time.monotonic()
        with self._lock:
            healthy = [e for e in self._entries if e.healthy(now)]
            # Everything is benched: fall back to whichever recovers soonest
            # rather than refusing to make the request. search_utils still has
            # its own backoff, so this degrades to the old single-IP behaviour.
            pick = min(healthy or self._entries,
                       key=lambda e: (e.last_used if healthy else e.blocked_until))
            pick.last_used = now
            return pick.url

    def _find(self, url: str | None) -> _Entry | None:
        for entry in self._entries:
            if entry.url == url:
                return entry
        return None

    def reward(self, url: str | None):
        """Record a successful fetch — clears accumulated strikes."""
        with self._lock:
            entry = self._find(url)
            if entry:
                entry.successes += 1
                entry.strikes = 0
                entry.blocked_until = 0.0

    def penalise(self, url: str | None, reason: str = "") -> float:
        """Bench a proxy after a block. Returns the cooldown applied (seconds).

        Cooldown doubles per consecutive strike so a permanently dead proxy
        drops out of rotation quickly instead of being retried every cycle.
        """
        with self._lock:
            entry = self._find(url)
            if not entry:
                return 0.0
            entry.failures += 1
            entry.strikes += 1
            cooldown = min(self._cooldown * (2 ** (entry.strikes - 1)), _MAX_COOLDOWN)
            entry.blocked_until = time.monotonic() + cooldown
            return cooldown

    def snapshot(self) -> list[dict]:
        """Current health of every entry, for status output and tests."""
        now = time.monotonic()
        with self._lock:
            return [
                {
                    "proxy": e.label,
                    "healthy": e.healthy(now),
                    "strikes": e.strikes,
                    "successes": e.successes,
                    "failures": e.failures,
                    "cooldown_remaining": max(0.0, round(e.blocked_until - now, 1)),
                }
                for e in self._entries
            ]


_pool: ProxyPool | None = None
_pool_lock = threading.Lock()


def get_pool() -> ProxyPool:
    """Process-wide pool built from .env on first use."""
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ProxyPool(
                urls=env_list("FLIGHTCLAW_PROXIES"),
                cooldown=env_float("FLIGHTCLAW_PROXY_COOLDOWN", _DEFAULT_COOLDOWN),
                allow_direct=env_bool("FLIGHTCLAW_PROXY_ALLOW_DIRECT", False),
            )
        return _pool


def reset_pool(pool: ProxyPool | None = None):
    """Swap the singleton — for tests and for re-reading config after an edit."""
    global _pool
    with _pool_lock:
        _pool = pool


def as_curl_proxies(url: str | None) -> dict | None:
    """Shape a proxy URL for curl_cffi / requests `proxies=` kwargs."""
    if not url:
        return None
    return {"http": url, "https": url}
