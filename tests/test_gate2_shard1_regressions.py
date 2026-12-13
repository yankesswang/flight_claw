"""Regression tests discovered during Gate 2 Shard 1 empirical probing."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

from tests._dbfixture import TempDatabase


class TempDatabaseEnvIsolationRegressionTests(unittest.TestCase):
    """Verify TempDatabase scrubs .env keys across all env_config module aliases."""

    def test_package_env_config_aliases_do_not_reload_dotenv_after_start(self):
        import env_config as bare_ec
        import flightclaw.scripts.env_config as pkg_ec
        import scripts.env_config as scripts_ec

        # Save original state for all three module instances
        mods = (bare_ec, pkg_ec, scripts_ec)
        saved_roots = {m: m.PROJECT_ROOT for m in mods}
        saved_loaded = {m: m._loaded for m in mods}
        saved_env = {
            k: os.environ.get(k)
            for k in ("COMPOSIO_API_KEY", "SERPAPI_API_KEY")
        }

        with tempfile.TemporaryDirectory(prefix="fc-dotenv-iso-") as tmpdir:
            dotenv = Path(tmpdir) / ".env"
            dotenv.write_text(
                "COMPOSIO_API_KEY=leaked-composio-key\n"
                "SERPAPI_API_KEY=leaked-serpapi-key\n",
                encoding="utf-8",
            )
            for m in mods:
                m.PROJECT_ROOT = tmpdir
                m._loaded = False

            os.environ.pop("COMPOSIO_API_KEY", None)
            os.environ.pop("SERPAPI_API_KEY", None)

            db = TempDatabase(prefix="flightclaw-g2s1-")
            db.start()
            try:
                self.assertNotIn("COMPOSIO_API_KEY", os.environ)
                self.assertNotIn("SERPAPI_API_KEY", os.environ)

                # Calling env_str() via package-qualified import paths must NOT
                # re-parse .env and re-populate scrubbed paid keys into os.environ.
                self.assertEqual(pkg_ec.env_str("COMPOSIO_API_KEY", ""), "")
                self.assertEqual(scripts_ec.env_str("SERPAPI_API_KEY", ""), "")
                self.assertNotIn("COMPOSIO_API_KEY", os.environ)
                self.assertNotIn("SERPAPI_API_KEY", os.environ)
            finally:
                db.stop()
                for m in mods:
                    m.PROJECT_ROOT = saved_roots[m]
                    m._loaded = saved_loaded[m]
                for k, old in saved_env.items():
                    if old is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = old


if __name__ == "__main__":
    unittest.main()
