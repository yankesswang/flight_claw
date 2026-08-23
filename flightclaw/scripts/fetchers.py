"""Pluggable transports for Google Flights' GetShoppingResults RPC.

search_utils used to call fli's HTTP client inline, which left exactly one way
to reach Google. When that path got soft-blocked the only remedy was to sleep.
Splitting "how do we get bytes from Google" behind an interface gives us two
extra levers:

  * rotate the source IP per request (see proxy_pool)
  * escalate to a real browser context, which carries Google's consent/NID
    cookies and often answers when the bare HTTP client is being stonewalled

Selection order comes from FLIGHTCLAW_FETCHERS (default "direct"). A fetcher
that keeps getting blocked is benched for a cooldown and the chain moves to the
next one, so a scan degrades in stages instead of stalling.

    FLIGHTCLAW_FETCHERS=direct,playwright
    FLIGHTCLAW_FETCHER_COOLDOWN=180
"""

import atexit
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass

from env_config import env_float, env_str
from proxy_pool import as_curl_proxies, get_pool

BASE_URL = (
    "https://www.google.com/_/FlightsFrontendUi/data/"
    "travel.frontend.flights.FlightsFrontendService/GetShoppingResults"
)
FLIGHTS_PAGE = "https://www.google.com/travel/flights?hl=en"

_DEFAULT_FETCHER_COOLDOWN = 180.0


@dataclass
class FetchResult:
    """One RPC response plus the identity of whatever served it."""
    text: str
    fetcher: str
    proxy: str | None = None


class FetchUnavailable(Exception):
    """Raised when a fetcher cannot run at all (missing dep, browser, etc.)."""


class RpcFetcher(ABC):
    name = "base"

    def available(self) -> bool:
        return True

    @abstractmethod
    def fetch(self, encoded: str) -> FetchResult:
        """POST the encoded f.req payload and return the raw response body."""

    def close(self):
        """Release any long-lived resources."""


class DirectFetcher(RpcFetcher):
    """fli's curl-cffi client, with a rotating proxy when one is configured.

    Proxy selection happens per request rather than per session so a single
    scan spreads itself across the pool.
    """

    name = "direct"

    def fetch(self, encoded: str) -> FetchResult:
        from fli.search.client import get_client

        pool = get_pool()
        proxy = pool.acquire()
        kwargs = {
            "url": BASE_URL,
            "data": f"f.req={encoded}",
            "impersonate": "chrome",
            "allow_redirects": True,
        }
        proxies = as_curl_proxies(proxy)
        if proxies:
            kwargs["proxies"] = proxies
        try:
            response = get_client().post(**kwargs)
            response.raise_for_status()
        except Exception as exc:
            # Bench here rather than in FetcherChain: this is the only scope that
            # still knows which proxy served the failing request.
            if "429" in str(exc):
                pool.penalise(proxy, reason="429")
            raise
        return FetchResult(text=response.text, fetcher=self.name, proxy=proxy)


class PlaywrightFetcher(RpcFetcher):
    """Chromium context that warms real Google cookies, then posts the RPC.

    Grew out of scripts/test_playwright.py. Slower than DirectFetcher by an
    order of magnitude, so it is only ever reached as a fallback — but it gets
    answers when the bare HTTP client is being handed empty responses.

    sync_playwright is not thread-safe and a browser per scan worker would be
    far too heavy, so fetches through this class are serialised. That is
    acceptable precisely because we only arrive here once already throttled.
    """

    name = "playwright"

    def __init__(self):
        self._lock = threading.Lock()
        self._pw = None
        self._browser = None
        self._ctx = None
        self._warmed_at = 0.0
        self._proxy: str | None = None
        atexit.register(self.close)

    def available(self) -> bool:
        try:
            import playwright.sync_api  # noqa: F401
            return True
        except ImportError:
            return False

    def _ensure_context(self):
        """Start the browser, or restart it when the proxy assignment changes."""
        proxy = get_pool().acquire()
        if self._ctx is not None and proxy == self._proxy:
            return
        self._teardown()
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise FetchUnavailable("playwright is not installed") from exc

        self._pw = sync_playwright().start()
        launch_kwargs = {"headless": True}
        if proxy:
            launch_kwargs["proxy"] = {"server": proxy}
        self._browser = self._pw.chromium.launch(**launch_kwargs)
        self._ctx = self._browser.new_context(locale="en-US", timezone_id="Asia/Taipei")
        self._proxy = proxy
        self._warmed_at = 0.0

    def _warm(self):
        """Visit the flights page so the context picks up consent/NID cookies."""
        # Cookies go stale and the page visit is expensive, so refresh on a
        # timer rather than before every request.
        if time.monotonic() - self._warmed_at < 600:
            return
        page = self._ctx.new_page()
        try:
            page.goto(FLIGHTS_PAGE, wait_until="domcontentloaded", timeout=30_000)
            page.wait_for_timeout(1500)
        finally:
            page.close()
        self._warmed_at = time.monotonic()

    def fetch(self, encoded: str) -> FetchResult:
        with self._lock:
            self._ensure_context()
            self._warm()
            response = self._ctx.request.post(
                BASE_URL,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Referer": "https://www.google.com/travel/flights",
                },
                data=f"f.req={encoded}",
                timeout=45_000,
            )
            if not response.ok:
                raise RuntimeError(f"playwright fetch failed: HTTP {response.status}")
            return FetchResult(text=response.text(), fetcher=self.name, proxy=self._proxy)

    def _teardown(self):
        for closer in (self._ctx, self._browser, self._pw):
            try:
                if closer is not None:
                    (closer.stop if hasattr(closer, "stop") else closer.close)()
            except Exception:
                pass
        self._ctx = self._browser = self._pw = None

    def close(self):
        with self._lock:
            self._teardown()


_REGISTRY: dict[str, type[RpcFetcher]] = {
    DirectFetcher.name: DirectFetcher,
    PlaywrightFetcher.name: PlaywrightFetcher,
}


class FetcherChain:
    """Ordered fetchers with per-fetcher cooldown after repeated blocks."""

    def __init__(self, fetchers: list[RpcFetcher], cooldown: float):
        self._fetchers = fetchers
        self._cooldown = cooldown
        self._benched: dict[str, float] = {}
        self._lock = threading.Lock()

    @property
    def names(self) -> list[str]:
        return [f.name for f in self._fetchers]

    def _active(self) -> list[RpcFetcher]:
        now = time.monotonic()
        with self._lock:
            ready = [f for f in self._fetchers if self._benched.get(f.name, 0.0) <= now]
        # Never return an empty list: a fully benched chain should still try its
        # primary rather than fail outright.
        return ready or self._fetchers[:1]

    def fetch(self, encoded: str) -> FetchResult:
        """Try each active fetcher in order; raise the last error if all fail."""
        last_error: Exception | None = None
        for fetcher in self._active():
            if not fetcher.available():
                continue
            try:
                return fetcher.fetch(encoded)
            except Exception as exc:  # transport failure → try the next one
                # Proxy-level penalties are applied by the fetcher itself, which
                # is the only place that knows which exit was in play.
                last_error = exc
                continue
        raise last_error or FetchUnavailable("no fetcher available")

    def report_ok(self, result: FetchResult):
        get_pool().reward(result.proxy)
        with self._lock:
            self._benched.pop(result.fetcher, None)

    def report_blocked(self, result: FetchResult) -> float:
        """Mark a soft block: bench both the proxy and the fetcher."""
        get_pool().penalise(result.proxy, reason="soft-block")
        with self._lock:
            self._benched[result.fetcher] = time.monotonic() + self._cooldown
        return self._cooldown

    def close(self):
        for fetcher in self._fetchers:
            fetcher.close()


_chain: FetcherChain | None = None
_chain_lock = threading.Lock()


def get_chain() -> FetcherChain:
    """Process-wide chain built from FLIGHTCLAW_FETCHERS on first use."""
    global _chain
    with _chain_lock:
        if _chain is None:
            names = [n.strip() for n in env_str("FLIGHTCLAW_FETCHERS", "direct").split(",")]
            fetchers: list[RpcFetcher] = []
            for name in names:
                cls = _REGISTRY.get(name)
                if cls is None:
                    continue
                instance = cls()
                if instance.available():
                    fetchers.append(instance)
            if not fetchers:
                fetchers = [DirectFetcher()]
            _chain = FetcherChain(
                fetchers,
                cooldown=env_float("FLIGHTCLAW_FETCHER_COOLDOWN", _DEFAULT_FETCHER_COOLDOWN),
            )
        return _chain


def reset_chain(chain: FetcherChain | None = None):
    """Swap the singleton — for tests and post-config reload."""
    global _chain
    with _chain_lock:
        _chain = chain


_fli_patched = False


def install_fli_proxy_rotation():
    """Route fli's own searchers (SearchDates, SearchFlights) through the pool.

    The price-graph scan calls fli.search.SearchDates directly rather than going
    through FetcherChain, and that is the bulk of scan traffic — roughly six
    calls per route across ~190 routes. Without this it would keep hammering a
    single exit IP while the tracked-flight path rotated happily.

    Wrapping fli's shared Client is intentionally narrow: an explicit `proxies`
    kwarg from the caller always wins, so DirectFetcher keeps full control of
    its own selection. Idempotent, and a no-op when no proxies are configured.
    """
    global _fli_patched
    if _fli_patched:
        return
    if not get_pool().enabled:
        return  # nothing to rotate through; leave fli untouched

    from fli.search.client import Client

    def _wrap(method_name: str):
        original = getattr(Client, method_name)

        def wrapper(self, url: str, **kwargs):
            if "proxies" not in kwargs:
                proxies = as_curl_proxies(get_pool().acquire())
                if proxies:
                    kwargs["proxies"] = proxies
            return original(self, url, **kwargs)

        wrapper.__name__ = original.__name__
        wrapper.__doc__ = original.__doc__
        setattr(Client, method_name, wrapper)

    _wrap("get")
    _wrap("post")
    _fli_patched = True
