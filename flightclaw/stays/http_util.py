"""Minimal JSON HTTP for stay providers, with failures classified not swallowed.

Reuses the flight side's category vocabulary (source_health) so a stay source
being soft-blocked, a stay source being down, and a city genuinely having no
rooms are three visibly different things rather than three identical blanks.
That distinction is the reason source_health exists at all; stays would have
repeated the mistake for free otherwise.

urllib rather than requests/httpx: no new dependency, and every call here is a
single small JSON GET.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

try:
    from .. import source_health
except ImportError:  # package loaded as top-level `stays`, parent on sys.path
    import source_health

USER_AGENT = "flightclaw/1.0 (+stay)"
DEFAULT_TIMEOUT = 15


class HttpError(RuntimeError):
    """An HTTP failure that already knows which source_health category it is."""

    def __init__(self, message: str, category: str, status: int | None = None):
        super().__init__(message)
        self.category = category
        self.status = status


def _classify(status: int | None, body: str) -> str:
    if status == 429:
        return source_health.RATE_LIMITED
    if status in (401, 403):
        # Not a transport problem: retrying with the same bad key forever is
        # exactly the loop that makes a source look "flaky" instead of "wrong".
        return source_health.ERROR
    if status and 500 <= status < 600:
        return source_health.CONNECTION
    if "quota" in body.lower() or "limit" in body.lower():
        return source_health.RATE_LIMITED
    return source_health.ERROR


def get_json(url: str, params: dict | None = None, headers: dict | None = None,
             timeout: int = DEFAULT_TIMEOUT) -> dict:
    if params:
        clean = {k: v for k, v in params.items() if v is not None}
        url = f"{url}?{urllib.parse.urlencode(clean, doseq=True)}"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                                   "Accept": "application/json",
                                                   **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")[:400]
        except Exception:  # noqa: BLE001
            pass
        raise HttpError(f"HTTP {exc.code}: {body}", _classify(exc.code, body), exc.code) from exc
    except urllib.error.URLError as exc:
        raise HttpError(str(exc.reason), source_health.CONNECTION) from exc
    except (TimeoutError, OSError) as exc:
        raise HttpError(str(exc), source_health.CONNECTION) from exc
    except ValueError as exc:
        raise HttpError(f"回應不是 JSON: {exc}", source_health.ERROR) from exc


def post_form(url: str, data: dict, headers: dict | None = None,
              timeout: int = DEFAULT_TIMEOUT) -> dict:
    payload = urllib.parse.urlencode(data).encode()
    request = urllib.request.Request(
        url, data=payload,
        headers={"User-Agent": USER_AGENT,
                 "Content-Type": "application/x-www-form-urlencoded",
                 **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")[:400]
        except Exception:  # noqa: BLE001
            pass
        raise HttpError(f"HTTP {exc.code}: {body}", _classify(exc.code, body), exc.code) from exc
    except urllib.error.URLError as exc:
        raise HttpError(str(exc.reason), source_health.CONNECTION) from exc
    except (TimeoutError, OSError) as exc:
        raise HttpError(str(exc), source_health.CONNECTION) from exc
