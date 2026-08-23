"""Tests for the proxy rotation and pluggable-fetcher layers.

These cover the failover behaviour that only shows up when Google starts
blocking, which is exactly when it is hardest to debug live.
"""

import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "flightclaw" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import fetchers  # noqa: E402
import proxy_pool  # noqa: E402
from fetchers import FetcherChain, FetchResult, RpcFetcher  # noqa: E402
from proxy_pool import ProxyPool  # noqa: E402


class ProxyPoolTests(unittest.TestCase):
    def test_empty_pool_is_a_no_op(self):
        """No FLIGHTCLAW_PROXIES → every call takes the direct connection."""
        pool = ProxyPool(urls=[])
        self.assertFalse(pool.enabled)
        self.assertIsNone(pool.acquire())
        self.assertEqual(pool.snapshot(), [])

    def test_rotation_spreads_across_entries(self):
        pool = ProxyPool(urls=["http://a", "http://b", "http://c"])
        picked = {pool.acquire() for _ in range(3)}
        self.assertEqual(picked, {"http://a", "http://b", "http://c"})

    def test_direct_joins_rotation_only_when_opted_in(self):
        without = ProxyPool(urls=["http://a"], allow_direct=False)
        self.assertEqual([e["proxy"] for e in without.snapshot()], ["http://a"])

        with_direct = ProxyPool(urls=["http://a"], allow_direct=True)
        self.assertEqual(
            sorted(e["proxy"] for e in with_direct.snapshot()), ["direct", "http://a"]
        )

    def test_penalised_proxy_is_skipped(self):
        pool = ProxyPool(urls=["http://a", "http://b"], cooldown=60)
        pool.penalise("http://a")
        self.assertEqual({pool.acquire() for _ in range(4)}, {"http://b"})

    def test_cooldown_doubles_per_consecutive_strike(self):
        pool = ProxyPool(urls=["http://a"], cooldown=10)
        self.assertEqual(pool.penalise("http://a"), 10)
        self.assertEqual(pool.penalise("http://a"), 20)
        self.assertEqual(pool.penalise("http://a"), 40)

    def test_reward_clears_strikes_and_cooldown(self):
        pool = ProxyPool(urls=["http://a", "http://b"], cooldown=10)
        pool.penalise("http://a")
        pool.penalise("http://a")
        pool.reward("http://a")
        entry = next(e for e in pool.snapshot() if e["proxy"] == "http://a")
        self.assertEqual(entry["strikes"], 0)
        self.assertTrue(entry["healthy"])
        # Next strike starts the ladder over rather than resuming at 40s.
        self.assertEqual(pool.penalise("http://a"), 10)

    def test_fully_benched_pool_still_returns_a_proxy(self):
        """Refusing to make the request would be worse than a throttled one."""
        pool = ProxyPool(urls=["http://a", "http://b"], cooldown=600)
        pool.penalise("http://a")
        pool.penalise("http://b")
        self.assertIn(pool.acquire(), {"http://a", "http://b"})


class _StubFetcher(RpcFetcher):
    def __init__(self, name, text=None, error=None):
        self.name = name
        self._text = text
        self._error = error
        self.calls = 0

    def fetch(self, encoded):
        self.calls += 1
        if self._error:
            raise self._error
        return FetchResult(text=self._text, fetcher=self.name)


class FetcherChainTests(unittest.TestCase):
    def setUp(self):
        # Chain code consults the pool on block/reward; keep it empty and inert.
        proxy_pool.reset_pool(ProxyPool(urls=[]))

    def tearDown(self):
        proxy_pool.reset_pool(None)
        fetchers.reset_chain(None)

    def test_primary_is_used_when_healthy(self):
        primary = _StubFetcher("primary", text="ok")
        backup = _StubFetcher("backup", text="backup")
        chain = FetcherChain([primary, backup], cooldown=60)
        self.assertEqual(chain.fetch("q").text, "ok")
        self.assertEqual(backup.calls, 0)

    def test_transport_failure_falls_through_to_backup(self):
        primary = _StubFetcher("primary", error=RuntimeError("boom"))
        backup = _StubFetcher("backup", text="backup")
        chain = FetcherChain([primary, backup], cooldown=60)
        result = chain.fetch("q")
        self.assertEqual(result.text, "backup")
        self.assertEqual(result.fetcher, "backup")

    def test_all_fetchers_failing_reraises_last_error(self):
        chain = FetcherChain(
            [_StubFetcher("a", error=RuntimeError("a-failed")),
             _StubFetcher("b", error=RuntimeError("b-failed"))],
            cooldown=60,
        )
        with self.assertRaises(RuntimeError) as ctx:
            chain.fetch("q")
        self.assertIn("b-failed", str(ctx.exception))

    def test_blocked_fetcher_is_benched_and_next_one_takes_over(self):
        primary = _StubFetcher("primary", text="empty")
        backup = _StubFetcher("backup", text="backup")
        chain = FetcherChain([primary, backup], cooldown=600)
        blocked = chain.fetch("q")
        chain.report_blocked(blocked)
        self.assertEqual(chain.fetch("q").fetcher, "backup")

    def test_report_ok_unbenches_a_fetcher(self):
        primary = _StubFetcher("primary", text="ok")
        backup = _StubFetcher("backup", text="backup")
        chain = FetcherChain([primary, backup], cooldown=600)
        chain.report_blocked(FetchResult(text="", fetcher="primary"))
        self.assertEqual(chain.fetch("q").fetcher, "backup")
        chain.report_ok(FetchResult(text="ok", fetcher="primary"))
        self.assertEqual(chain.fetch("q").fetcher, "primary")

    def test_fully_benched_chain_still_tries_its_primary(self):
        primary = _StubFetcher("primary", text="ok")
        chain = FetcherChain([primary], cooldown=600)
        chain.report_blocked(FetchResult(text="", fetcher="primary"))
        self.assertEqual(chain.fetch("q").text, "ok")


class DefaultConfigTests(unittest.TestCase):
    """The whole layer must stay dormant until it is explicitly configured."""

    def tearDown(self):
        fetchers.reset_chain(None)
        proxy_pool.reset_pool(None)

    def test_default_chain_is_direct_only(self):
        fetchers.reset_chain(None)
        self.assertEqual(fetchers.get_chain().names, ["direct"])


if __name__ == "__main__":
    unittest.main()
