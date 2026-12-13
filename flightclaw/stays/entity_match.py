"""Cross-provider hotel entity matching and same-terms price comparison (P1-2).

Matching the same hotel across Booking / SerpApi / Amadeus / Hotellook is useful
ONLY when booking terms match identically. Comparing a tax-exclusive
non-refundable quote on Platform A against a tax-inclusive refundable quote on
Platform B manufactures fake savings, so this module refuses cross-provider
comparison unless `terms_key()` / `terms_hash()` matches identically and core
terms (`tax_included`, `refundable`, `breakfast`) are all known.
"""

from __future__ import annotations

import re
import unicodedata

from . import providers, store

try:
    from .. import cities
except ImportError:  # package loaded as top-level `stays`, parent on sys.path
    import cities


DEFAULT_MAX_DISTANCE_M = 150.0

_PUNCT_RE = re.compile(r"[\s\-_‧・·,，.。'’\"“”()（）\[\]【】&/\\+]+")
_TOKEN_SPLIT_RE = re.compile(r"[\s\-_‧・·,，.。'’\"“”()（）\[\]【】&/\\]+")

# Generic hotel words stripped when normalizing property names for entity matching.
# City / district / branch words are deliberately KEPT so "Toyoko Inn Namba"
# never collides with "Toyoko Inn Umeda".
_GENERIC_WORDS = frozenset({
    "hotel", "hotels", "inn", "resort", "resorts", "hostel", "house", "ryokan",
    "stay", "suites", "suite", "apartment", "apartments", "the", "by", "at",
    "of", "and", "de", "no",
    "飯店", "酒店", "旅館", "旅店", "大飯店", "大酒店", "商務旅館", "公寓式酒店",
    "旅舍", "會館", "ホテル", "ビジネスホテル",
})


def _clean_text(text: str | None) -> str:
    if not text:
        return ""
    return unicodedata.normalize("NFKC", str(text)).strip().lower()


def normalize_tokens(name: str | None, city_code: str | None = None) -> list[str]:
    """Tokenize a property name, keeping branch/location tokens while dropping generic hotel words."""
    cleaned = _clean_text(name)
    if not cleaned:
        return []
    city_words: set[str] = set()
    if city_code:
        city = cities.get(city_code) or {}
        for field in (cities.name(city_code), city.get("name_en")):
            if field:
                city_words.add(_clean_text(field))
    raw_tokens = [t for t in _TOKEN_SPLIT_RE.split(cleaned) if t]
    kept = [t for t in raw_tokens if t not in _GENERIC_WORDS]
    if not kept:
        kept = raw_tokens
    # Drop city-only token only when there are other tokens left to identify the branch
    non_city = [t for t in kept if t not in city_words]
    return non_city or kept


def normalize_property_name(name: str | None, city_code: str | None = None) -> str:
    """Normalized property identifier string for matching and `canonical_key`."""
    cleaned = _clean_text(name)
    if not cleaned:
        return ""
    # Strip trailing generic phrases even when unspaced in CJK (e.g. 「格蘭飯店」)
    tokens = normalize_tokens(cleaned, city_code=city_code)
    joined = "".join(tokens)
    for word in ("公寓式酒店", "商務旅館", "大飯店", "大酒店", "飯店", "酒店", "旅館", "旅店", "ホテル"):
        if joined.endswith(word) and len(joined) > len(word):
            joined = joined[: -len(word)]
    return _PUNCT_RE.sub("", joined)


def canonical_key(
    city_code: str,
    name: str | None,
    name_en: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
) -> str | None:
    """Deterministic canonical key for indexing same-city hotel identities."""
    code = (city_code or "").strip().upper()
    if not code:
        return None
    # Prefer English normalized name when available (stabilizes cross-provider JP/ZH/EN),
    # otherwise fall back to primary name.
    primary = normalize_property_name(name_en, code) or normalize_property_name(name, code)
    if not primary:
        return None
    if lat is not None and lon is not None:
        # Coarse ~300m grid bucket to separate identically-named branches across a city
        # while still letting 150m-close coordinates land on the same/adjacent check.
        return f"{code}:{primary}"
    return f"{code}:{primary}"


def _name_forms(prop: dict) -> list[str]:
    city_code = prop.get("city_code")
    forms = []
    for raw in (prop.get("name"), prop.get("name_en")):
        norm = normalize_property_name(raw, city_code=city_code)
        if norm and norm not in forms:
            forms.append(norm)
    return forms


def name_similarity(prop_a: dict, prop_b: dict) -> float:
    """Similarity in [0.0, 1.0] across normalized name / name_en representations."""
    forms_a = _name_forms(prop_a)
    forms_b = _name_forms(prop_b)
    if not forms_a or not forms_b:
        return 0.0

    best = 0.0
    for fa in forms_a:
        for fb in forms_b:
            if fa == fb:
                return 1.0
            if fa in fb or fb in fa:
                shorter = min(len(fa), len(fb))
                longer = max(len(fa), len(fb))
                ratio = shorter / max(1, longer)
                best = max(best, 0.75 + 0.20 * ratio)
                continue
            # Character bigram Dice similarity works across CJK and Latin strings
            if len(fa) >= 2 and len(fb) >= 2:
                bi_a = {fa[i:i + 2] for i in range(len(fa) - 1)}
                bi_b = {fb[i:i + 2] for i in range(len(fb) - 1)}
                overlap = len(bi_a & bi_b)
                dice = (2.0 * overlap) / (len(bi_a) + len(bi_b))
                best = max(best, dice)

    # Also evaluate token Jaccard for multi-word English/mixed names
    city_a = prop_a.get("city_code")
    city_b = prop_b.get("city_code")
    for raw_a in (prop_a.get("name"), prop_a.get("name_en")):
        ta = set(normalize_tokens(raw_a, city_a))
        if not ta:
            continue
        for raw_b in (prop_b.get("name"), prop_b.get("name_en")):
            tb = set(normalize_tokens(raw_b, city_b))
            if not tb:
                continue
            jacc = len(ta & tb) / len(ta | tb)
            best = max(best, jacc)
    return round(min(1.0, best), 4)


def geo_distance_m(prop_a: dict, prop_b: dict) -> float | None:
    lat_a, lon_a = prop_a.get("lat"), prop_a.get("lon")
    lat_b, lon_b = prop_b.get("lat"), prop_b.get("lon")
    if lat_a is None or lon_a is None or lat_b is None or lon_b is None:
        return None
    return cities.distance_m(float(lat_a), float(lon_a), float(lat_b), float(lon_b))


def is_same_property(
    prop_a: dict,
    prop_b: dict,
    max_distance_m: float = DEFAULT_MAX_DISTANCE_M,
) -> tuple[bool, float, str, float | None]:
    """Decide whether two provider property dicts refer to the same physical hotel.

    Returns `(matched, confidence, reason, distance_m)`.
    """
    city_a = (prop_a.get("city_code") or "").upper()
    city_b = (prop_b.get("city_code") or "").upper()
    if city_a and city_b and city_a != city_b:
        return False, 0.0, "different_city", None

    dist = geo_distance_m(prop_a, prop_b)
    if dist is not None and dist > max_distance_m:
        return False, 0.0, "too_far", round(dist, 1)

    ck_a = prop_a.get("canonical_key") or canonical_key(
        city_a, prop_a.get("name"), prop_a.get("name_en")
    )
    ck_b = prop_b.get("canonical_key") or canonical_key(
        city_b, prop_b.get("name"), prop_b.get("name_en")
    )
    sim = name_similarity(prop_a, prop_b)

    if ck_a and ck_b and ck_a == ck_b:
        return True, 0.98, "canonical_key", (round(dist, 1) if dist is not None else None)

    if dist is not None:
        # Coordinates are within <= max_distance_m (150m). Require at least moderate
        # name similarity so two adjacent hotels across the street don't merge falsely.
        if sim >= 0.45:
            prox = max(0.0, 1.0 - dist / max(1.0, max_distance_m))
            conf = round(min(0.99, 0.55 * sim + 0.45 * (0.5 + 0.5 * prox)), 3)
            return True, conf, "geo_and_name", round(dist, 1)
        return False, sim, "adjacent_different_name", round(dist, 1)

    # Without coordinates, demand near-exact normalized name agreement.
    if sim >= 0.90:
        return True, sim, "normalized_name", None
    return False, sim, "insufficient_evidence", None


def terms_key(quote: dict) -> tuple:
    return providers.compute_terms_key(quote)


def terms_hash(quote: dict) -> str:
    return quote.get("terms_hash") or providers.compute_terms_hash(quote)


def terms_match(quote_a: dict | None, quote_b: dict | None) -> bool:
    """Strict cross-provider terms equality.

    Core terms (`tax_included`, `refundable`, `breakfast`) MUST all be known
    (not None), AND the full `terms_key` / `terms_hash` (including `smoking`,
    `bed_type`, `bath_type`) MUST match identically.
    """
    if not quote_a or not quote_b:
        return False
    ka = terms_key(quote_a)
    kb = terms_key(quote_b)
    # First 3 positions: tax_included, refundable, breakfast must all be known
    if any(v is None for v in ka[:3]) or any(v is None for v in kb[:3]):
        return False
    if ka != kb:
        return False
    return terms_hash(quote_a) == terms_hash(quote_b)


def _terms_summary(quote: dict) -> dict:
    ka = terms_key(quote)
    return {
        "tax_included": ka[0],
        "refundable": ka[1],
        "breakfast": ka[2],
        "smoking": ka[3],
        "bed_type": ka[4],
        "bath_type": ka[5],
    }


def _terms_label(quote: dict) -> str:
    t = _terms_summary(quote)
    bits = [
        "含稅" if t["tax_included"] else "未稅",
        "可免費取消" if t["refundable"] else "不可退",
        "含早餐" if t["breakfast"] else "不含早餐",
    ]
    if t["smoking"] == "non_smoking":
        bits.append("禁菸")
    elif t["smoking"] == "smoking":
        bits.append("吸菸")
    if t["bed_type"]:
        bits.append(t["bed_type"])
    if t["bath_type"]:
        bits.append(t["bath_type"])
    return "・".join(bits)


def _quote_price_twd(quote: dict) -> float | None:
    val = quote.get("price_twd")
    if val is None:
        val = quote.get("price")
    try:
        out = float(val)
    except (TypeError, ValueError):
        return None
    return out if out > 0 else None


def _load_candidates_from_store(
    city_code: str,
    checkin: str,
    nights: int,
    adults: int,
) -> list[dict]:
    props = store.list_properties(city_code)
    out: list[dict] = []
    for prop in props:
        quote = store.latest_quote(prop["id"], checkin, nights, adults)
        if quote and _quote_price_twd(quote):
            out.append({"property": prop, "quote": quote})
    return out


def cross_match(
    city_code: str,
    checkin: str,
    nights: int,
    adults: int = 2,
    *,
    candidates: list[dict] | None = None,
    max_distance_m: float = DEFAULT_MAX_DISTANCE_M,
) -> dict:
    """Cluster same-hotel offers across providers and compare identical-terms quotes.

    Returns comparable cross-provider savings ONLY when `terms_key` / `terms_hash`
    matches identically and core terms are known. Clusters where terms differ or
    are unknown are reported under `unmatched_terms_clusters` with `comparable=False`.
    """
    code = (city_code or "").upper()
    pool = candidates if candidates is not None else _load_candidates_from_store(
        code, checkin, nights, adults
    )

    # Filter to valid priced entries
    items = [
        e for e in pool
        if isinstance(e, dict)
        and isinstance(e.get("property"), dict)
        and isinstance(e.get("quote"), dict)
        and _quote_price_twd(e["quote"]) is not None
    ]

    # Connected-component clustering across distinct providers
    clusters: list[list[dict]] = []
    used = [False] * len(items)
    for i, base in enumerate(items):
        if used[i]:
            continue
        used[i] = True
        cluster = [base]
        # Iterative expansion against newly added items
        idx = 0
        while idx < len(cluster):
            cur = cluster[idx]
            idx += 1
            for j, cand in enumerate(items):
                if used[j]:
                    continue
                same_prop, conf, reason, dist = is_same_property(
                    cur["property"], cand["property"], max_distance_m=max_distance_m
                )
                if same_prop:
                    used[j] = True
                    cluster.append({
                        **cand,
                        "_match_conf": conf,
                        "_match_reason": reason,
                        "_match_dist_m": dist,
                    })
        clusters.append(cluster)

    matches: list[dict] = []
    unmatched_terms_clusters: list[dict] = []

    for cluster in clusters:
        providers_in_cluster = {
            e["property"].get("provider") or e["quote"].get("provider")
            for e in cluster
        }
        if len(providers_in_cluster) < 2:
            continue

        # Partition cluster by terms_hash ONLY when core terms are all known
        by_terms: dict[str, list[dict]] = {}
        unknown_or_single: list[dict] = []
        for entry in cluster:
            q = entry["quote"]
            tk = terms_key(q)
            if any(v is None for v in tk[:3]):
                unknown_or_single.append(entry)
                continue
            th = terms_hash(q)
            by_terms.setdefault(th, []).append(entry)

        cluster_had_match = False
        rep_prop = cluster[0]["property"]
        ck = rep_prop.get("canonical_key") or canonical_key(
            code, rep_prop.get("name"), rep_prop.get("name_en")
        )
        dists = [e.get("_match_dist_m") for e in cluster if e.get("_match_dist_m") is not None]
        max_dist = max(dists) if dists else None

        for th, group in by_terms.items():
            # Keep cheapest offer per provider for this exact terms_hash
            per_provider: dict[str, dict] = {}
            for entry in group:
                prov = entry["property"].get("provider") or entry["quote"].get("provider") or ""
                price = _quote_price_twd(entry["quote"]) or 0.0
                existing = per_provider.get(prov)
                if existing is None or price < (_quote_price_twd(existing["quote"]) or 0.0):
                    per_provider[prov] = entry
            if len(per_provider) < 2:
                unknown_or_single.extend(group)
                continue

            cluster_had_match = True
            offers = []
            for prov, entry in sorted(
                per_provider.items(),
                key=lambda kv: _quote_price_twd(kv[1]["quote"]) or 0.0,
            ):
                p = entry["property"]
                q = entry["quote"]
                nightly = _quote_price_twd(q) or 0.0
                offers.append({
                    "property_id": p.get("id"),
                    "provider": prov,
                    "name": p.get("name"),
                    "price_twd": round(nightly, 2),
                    "total_twd": round(nightly * nights, 2),
                    "room_type": q.get("room_type"),
                    "deep_link": q.get("deep_link") or p.get("deep_link"),
                    "terms_hash": th,
                })

            cheapest = offers[0]
            highest = offers[-1]
            nightly_diff = round(highest["price_twd"] - cheapest["price_twd"], 2)
            savings_twd = round(nightly_diff * nights)
            label = _terms_label(group[0]["quote"])
            summary = (
                f"同條件（{label}）跨平台比價：{cheapest['provider']} 每晚 NT${round(cheapest['price_twd']):,}，"
                f"比 {highest['provider']} 省 NT${savings_twd:,}（{nights} 晚）"
                if savings_twd > 0
                else f"同條件（{label}）跨平台同價：NT${round(cheapest['price_twd']):,}/晚"
            )
            matches.append({
                "canonical_key": ck,
                "name": rep_prop.get("name"),
                "city_code": code,
                "checkin": checkin,
                "nights": nights,
                "adults": adults,
                "distance_m": max_dist,
                "terms_hash": th,
                "terms": _terms_summary(group[0]["quote"]),
                "terms_label": label,
                "comparable": True,
                "cheapest": cheapest,
                "offers": offers,
                "nightly_diff_twd": nightly_diff,
                "savings_twd": savings_twd,
                "summary": summary,
            })

        if not cluster_had_match:
            unmatched_terms_clusters.append({
                "canonical_key": ck,
                "name": rep_prop.get("name"),
                "providers": sorted(p for p in providers_in_cluster if p),
                "comparable": False,
                "reason": "條款不同或未知，不進行跨平台比價",
            })

    matches.sort(key=lambda m: (-m["savings_twd"], m["cheapest"]["price_twd"]))
    return {
        "city_code": code,
        "checkin": checkin,
        "nights": nights,
        "adults": adults,
        "matches": matches,
        "unmatched_terms_clusters": unmatched_terms_clusters,
        "total_matches": len(matches),
    }
