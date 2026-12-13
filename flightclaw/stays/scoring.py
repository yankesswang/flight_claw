"""What 「適合」 means, expressed so a person can disagree with it.

The user asked for suitable accommodation, not the cheapest — and suitability
is mostly location, then price *position*, then reputation, plus hardware
modernity/space, brand CP perks, and review aspect red-flag checks (P0-3 & P1-2).
Three decisions shape this module:

**Hard conditions never become score.** Occupancy, budget ceiling, must/avoid
and "must be refundable" are boolean and filter; folding them into a weighted
sum produces a highly-rated result that sleeps three people in a double.

**Absolute price is not a signal, position is.** NT$3,120 means nothing on its
own. NT$3,120 when the same area that week runs NT$3,900 at the median is the
whole message, which is why scoring takes the band as an argument and simply
declines to score price when there is no usable band.

**Unknown is not false.** Providers differ in what they report (see
providers.capabilities). An attribute nobody can verify does not silently
eliminate every candidate — it passes, and the result says it could not be
checked. A filter that returns an empty list without explaining is worse than
no filter, which is the same reasoning that made 今日機會's chips show counts.
"""

from __future__ import annotations

import csv
import math
import os
import re
import threading
import unicodedata
from datetime import date

# Attributes this app can actually evaluate from provider / property data.
# Anything else a profile asks for is reported as unverifiable rather than
# silently ignored or silently enforced.
KNOWN_ATTRS = {
    "free_cancel",
    "breakfast",
    "non_smoking",
    "twin_beds",
    "onsen",
    "elevator_access",
    "min_sqm",
}

ATTR_LABELS = {
    "free_cancel": "免費取消",
    "breakfast": "含早餐",
    "non_smoking": "禁菸房",
    "twin_beds": "雙床 (Twin)",
    "onsen": "大浴場／溫泉",
    "elevator_access": "電梯無障礙",
    "min_sqm": "房型寬敞（可開雙 29 吋箱）",
}

CONDITION_LABELS = {
    "budget": "超過每晚預算",
    "stars": "星級不足",
    "rating": "評分不足",
    "missing": "缺少必要條件",
    "excluded": "命中排除條件",
    "area": "不在指定區域",
    "walk": "步行太遠",
}

WEIGHTS = {
    "price": 0.34,
    "location": 0.25,
    "rating": 0.16,
    "amenity": 0.09,
    "hardware": 0.08,
    "brand_cp": 0.08,
}

# ---------- brand CP table (stay_brands.csv) ----------

BRANDS_CSV = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "stay_brands.csv",
)

_BRAND_LOCK = threading.Lock()
_BRAND_CACHE: list[dict] | None = None

BRAND_TIER_SCORES = {
    "luxury": 0.95,
    "upscale": 0.85,
    "upper_midscale": 0.78,
    "midscale": 0.65,
    "budget": 0.45,
}

BRAND_TIER_LABELS = {
    "luxury": "奢華級",
    "upscale": "高端",
    "upper_midscale": "中高端",
    "midscale": "中階",
    "budget": "商旅經濟",
}

PERK_LABELS = {
    "onsen": "天然／大浴場",
    "late_ramen": "免費宵夜拉麵",
    "lounge": "住客酒廊",
    "breakfast_quality": "特色優質早餐",
    "laundry": "房內洗脫烘",
    "kitchenette": "簡易廚房",
    "spacious_room": "寬敞房型",
    "welcome_drink": "迎賓飲品",
}

_BRAND_PUNCT_RE = re.compile(r"[\s\-_‧・·,，.。'’\"“”()（）&/]+")


def _norm_brand_text(text: str | None) -> str:
    if not text:
        return ""
    norm = unicodedata.normalize("NFKC", str(text)).strip().lower()
    return _BRAND_PUNCT_RE.sub("", norm)


def load_brands() -> list[dict]:
    global _BRAND_CACHE
    with _BRAND_LOCK:
        if _BRAND_CACHE is not None:
            return _BRAND_CACHE
        rows: list[dict] = []
        try:
            with open(BRANDS_CSV, newline="", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    perks = [p.strip() for p in (row.get("perks") or "").split(";") if p.strip()]
                    raw_aliases = [row.get("brand_name") or ""]
                    raw_aliases.extend((row.get("aliases") or "").split("|"))
                    aliases = sorted(
                        {a.strip() for a in raw_aliases if a and a.strip()},
                        key=lambda s: len(_norm_brand_text(s)),
                        reverse=True,
                    )
                    try:
                        perk_val = int(float(row.get("perk_value_twd") or 0))
                    except (TypeError, ValueError):
                        perk_val = 0
                    rows.append({
                        "brand_id": (row.get("brand_id") or "").strip(),
                        "brand_name": (row.get("brand_name") or "").strip(),
                        "brand_tier": (row.get("brand_tier") or "midscale").strip(),
                        "perks": perks,
                        "perk_value_twd": perk_val,
                        "aliases": aliases,
                        "norm_aliases": [
                            (a, _norm_brand_text(a)) for a in aliases if _norm_brand_text(a)
                        ],
                        "note": (row.get("note") or "").strip(),
                    })
        except OSError:
            rows = []
        _BRAND_CACHE = rows
        return rows


def refresh_brands() -> None:
    global _BRAND_CACHE
    with _BRAND_LOCK:
        _BRAND_CACHE = None


def match_brand(name: str | None, name_en: str | None = None) -> dict | None:
    """Match a hotel name / English name against `stay_brands.csv`."""
    candidates = [_norm_brand_text(name), _norm_brand_text(name_en)]
    candidates = [c for c in candidates if c]
    if not candidates:
        return None

    best_brand = None
    best_len = 0
    for brand in load_brands():
        for _, norm_alias in brand["norm_aliases"]:
            if len(norm_alias) < 2:
                continue
            if any(norm_alias in c for c in candidates):
                if len(norm_alias) > best_len:
                    best_len = len(norm_alias)
                    best_brand = brand
    if best_brand is None:
        return None
    return {
        "brand_id": best_brand["brand_id"],
        "brand_name": best_brand["brand_name"],
        "brand_tier": best_brand["brand_tier"],
        "brand_tier_label": BRAND_TIER_LABELS.get(best_brand["brand_tier"], best_brand["brand_tier"]),
        "perks": list(best_brand["perks"]),
        "perk_labels": [PERK_LABELS.get(p, p) for p in best_brand["perks"]],
        "perk_value_twd": best_brand["perk_value_twd"],
        "note": best_brand["note"],
    }


# ---------- review 6-aspect red-flag analysis ----------

REVIEW_ASPECTS = ("soundproofing", "bathroom", "cleanliness", "smoke", "ac", "elevator")

ASPECT_LABELS = {
    "soundproofing": "隔音",
    "bathroom": "浴室",
    "cleanliness": "乾淨度",
    "smoke": "煙味",
    "ac": "空調",
    "elevator": "電梯",
}

_ASPECT_KEYWORDS: dict[str, dict[str, tuple[str, ...]]] = {
    "soundproofing": {
        "neg": (
            "隔音差", "隔音不好", "隔音很差", "隔音不佳", "隔音太差", "隔音不太好",
            "不是很安靜", "不夠安靜", "很吵",
            "噪音", "聽得到隔壁", "聽得見隔壁", "聽得見腳步聲", "走廊聲音",
            "車流聲", "太吵", "noisy", "thin walls", "paper thin", "hear everything",
            "street noise", "bad soundproofing", "poor soundproofing", "loud",
            "うるさい", "音が響く", "防音",
        ),
        "pos": (
            "隔音好", "隔音不錯", "很安靜", "安靜", "quiet", "soundproof", "peaceful", "静か",
        ),
    },
    "bathroom": {
        "neg": (
            "浴室小", "浴室很小", "發霉", "霉味", "排水慢", "積水", "沒乾濕分離",
            "水壓小", "水壓很弱", "水溫不穩", "下水道味", "浴缸發霉", "陳舊浴室",
            "mold", "mildew", "tiny bathroom", "cramped bathroom", "slow drain",
            "clogged", "low water pressure", "moldy", "カビ", "下水臭",
        ),
        "pos": (
            "乾濕分離", "大浴場", "浴室大", "浴室寬敞", "水壓強", "免治馬桶",
            "spacious bathroom", "separate shower", "great shower", "clean bathroom",
        ),
    },
    "cleanliness": {
        "neg": (
            "不是很乾淨", "不太乾淨", "不夠乾淨", "沒有很乾淨", "不算乾淨", "不乾淨",
            "很髒", "好髒", "灰塵", "頭髮", "污漬", "汙漬", "床單有",
            "沒打掃", "沒清乾淨", "有異味", "發臭", "蟑螂", "蟲",
            "not very clean", "not clean", "dirty", "dust", "dusty", "stain",
            "stained", "hair on", "unclean", "filthy", "dirty carpet",
            "汚い", "ホコリ", "清掃不足",
        ),
        "pos": (
            "很乾淨", "非常乾淨", "乾淨", "整潔", "一塵不染", "打掃得很仔細",
            "clean", "spotless", "immaculate", "very clean", "清潔", "きれい",
        ),
    },
    "smoke": {
        "neg": (
            "煙味", "菸味", "煙臭", "菸臭", "殘留煙味", "走廊有煙", "烟味",
            "smoke smell", "smells like smoke", "cigarette smell", "tobacco smell",
            "smoky", "タバコ臭", "たばこ臭",
        ),
        "pos": (
            "無煙味", "沒有煙味", "完全沒煙味", "no smoke", "smoke-free", "no cigarette smell",
        ),
    },
    "ac": {
        "neg": (
            "冷氣不涼", "冷氣壞", "空調壞", "空調太熱", "中央空調不能調", "不能調溫度",
            "暖氣太強", "很悶", "悶熱", "空調很吵", "冷氣很吵", "冷氣有霉味",
            "ac broken", "a/c broken", "too warm", "too hot", "stuffy",
            "no individual ac", "central heating", "air conditioning not working",
            "エアコンが効かない", "空調が暑い",
        ),
        "pos": (
            "冷氣涼", "空調舒適", "獨立空調", "air conditioning works well", "individual ac",
        ),
    },
    "elevator": {
        "neg": (
            "只有一部電梯", "只有一台電梯", "等電梯很久", "電梯等很久", "等很久電梯",
            "沒電梯", "沒有電梯", "無電梯", "爬樓梯", "扛行李爬樓梯", "電梯很小",
            "電梯故障", "no elevator", "no lift", "wait for elevator",
            "slow elevator", "stairs only", "エレベーターが来ない", "階段のみ",
        ),
        "pos": (
            "電梯快", "電梯多", "不用等電梯", "fast elevator", "multiple elevators",
        ),
    },
}


def analyze_reviews(
    reviews: list[str] | None,
    description: str | None = None,
    *,
    existing_aspect_scores: dict | None = None,
    existing_red_flags: list[dict] | None = None,
) -> dict:
    """Deterministic 6-aspect review analysis + red-flag detector.

    Preserves unknown-is-not-false: unmentioned aspects remain `None` in
    `aspect_scores` rather than being fabricated as 1.0 or 0.0.
    """
    texts = [str(r).strip() for r in (reviews or []) if isinstance(r, str) and r.strip()]
    aspect_scores: dict[str, float | None] = {a: None for a in REVIEW_ASPECTS}
    red_flags: list[dict] = []

    if isinstance(existing_aspect_scores, dict):
        for aspect in REVIEW_ASPECTS:
            if existing_aspect_scores.get(aspect) is not None:
                try:
                    aspect_scores[aspect] = float(existing_aspect_scores[aspect])
                except (TypeError, ValueError):
                    pass

    if not texts:
        if isinstance(existing_red_flags, list):
            red_flags = [f for f in existing_red_flags if isinstance(f, dict)]
        # Description-only structural check for explicit no-elevator warning
        if description:
            desc_l = unicodedata.normalize("NFKC", description).lower()
            if any(k in desc_l for k in ("沒電梯", "無電梯", "no elevator", "no lift", "stairs only")):
                aspect_scores["elevator"] = 0.2
                red_flags.append({
                    "aspect": "elevator",
                    "label": ASPECT_LABELS["elevator"],
                    "severity": "high",
                    "negative_mentions": 1,
                    "positive_mentions": 0,
                    "evidence": [description[:120]],
                })
        return {"aspect_scores": aspect_scores, "red_flags": red_flags}

    for aspect in REVIEW_ASPECTS:
        spec = _ASPECT_KEYWORDS[aspect]
        pos_hits = 0
        neg_hits = 0
        evidence: list[str] = []
        for raw in texts:
            norm = unicodedata.normalize("NFKC", raw).lower()
            # 1) Strip explicit positive phrases that contain a negative substring
            #    (e.g. "無煙味" / "沒有煙味" contains "煙味"), EXCEPT when a
            #    negative phrase itself contains a positive substring (e.g.
            #    "不是很乾淨" contains "乾淨").
            neg_scan = norm
            for pkw in spec["pos"]:
                if not any(pkw in nkw and pkw != nkw for nkw in spec["neg"]):
                    neg_scan = neg_scan.replace(pkw, " ")
            has_neg = any(nkw in neg_scan for nkw in spec["neg"])

            # 2) Strip matched negative phrases (longest first) before checking
            #    positives so "不是很乾淨" or "not clean" never counts as positive.
            pos_scan = norm
            for nkw in sorted(spec["neg"], key=len, reverse=True):
                pos_scan = pos_scan.replace(nkw, " ")
            has_pos = any(pkw in pos_scan for pkw in spec["pos"])

            if has_pos:
                pos_hits += 1
            if has_neg:
                neg_hits += 1
                if len(evidence) < 2:
                    evidence.append(raw[:140])

        if pos_hits == 0 and neg_hits == 0:
            continue

        # Smooth deterministic score in [0.05, 0.98]
        raw_score = (pos_hits + 0.45) / (pos_hits + neg_hits + 0.90)
        if neg_hits > pos_hits:
            raw_score = max(0.05, raw_score - 0.15 * min(2, neg_hits - pos_hits))
        score_val = round(max(0.0, min(1.0, raw_score)), 3)
        aspect_scores[aspect] = score_val

        if neg_hits > pos_hits or (neg_hits >= 1 and score_val < 0.50):
            red_flags.append({
                "aspect": aspect,
                "label": ASPECT_LABELS[aspect],
                "severity": "high" if (neg_hits >= 2 or score_val <= 0.25) else "medium",
                "negative_mentions": neg_hits,
                "positive_mentions": pos_hits,
                "evidence": evidence,
            })

    if not red_flags and isinstance(existing_red_flags, list):
        red_flags = [f for f in existing_red_flags if isinstance(f, dict)]

    return {"aspect_scores": aspect_scores, "red_flags": red_flags}


# ---------- hardware & brand CP assessment ----------

def assess_hardware(
    prop: dict,
    content: dict | None = None,
    *,
    ref_year: int | None = None,
) -> dict:
    """Assess interior modernity (opened/renovated year, VLM) and room sqm for 2x29" suitcases.

    Unknown-is-not-false: returns `score=None` when all hardware fields are missing.
    """
    year_now = ref_year or date.today().year
    opened = prop.get("opened_year")
    renovated = prop.get("renovated_year")
    sqm = prop.get("room_sqm")
    vlm = (content or {}).get("vlm_interior") or prop.get("vlm_interior")
    if not isinstance(vlm, dict):
        vlm = None

    sub_scores: list[float] = []
    notes: list[str] = []

    effective_year: int | None = None
    years = [int(y) for y in (opened, renovated) if y is not None]
    if years:
        effective_year = max(years)
        age = max(0, year_now - effective_year)
        if age <= 3:
            age_score = 1.0
        elif age <= 6:
            age_score = 0.85
        elif age <= 10:
            age_score = 0.65
        elif age <= 15:
            age_score = 0.45
        elif age <= 25:
            age_score = 0.25
        else:
            age_score = 0.12
        sub_scores.append(age_score)
        if renovated and (not opened or renovated > opened):
            notes.append(f"{renovated} 翻新")
        elif opened:
            notes.append(f"{opened} 開幕")

    suitcases_2x29: str | None = None
    if sqm is not None:
        sqm_val = float(sqm)
        if sqm_val >= 28.0:
            sqm_score, suitcases_2x29 = 1.0, "comfortable"
        elif sqm_val >= 22.0:
            sqm_score, suitcases_2x29 = 0.88, "comfortable"
        elif sqm_val >= 20.0:
            sqm_score, suitcases_2x29 = 0.78, "comfortable"
        elif sqm_val >= 16.0:
            sqm_score, suitcases_2x29 = 0.52, "tight"
        else:
            sqm_score, suitcases_2x29 = 0.22, "cramped"
        sub_scores.append(sqm_score)
        if suitcases_2x29 == "comfortable":
            notes.append(f"{sqm_val:g}㎡（可開兩咖 29 吋箱）")
        elif suitcases_2x29 == "tight":
            notes.append(f"{sqm_val:g}㎡（雙 29 吋箱偏緊湊）")
        else:
            notes.append(f"{sqm_val:g}㎡（雙 29 吋箱難同時攤開）")
    else:
        sqm_val = None

    vlm_mod: float | None = None
    if vlm and vlm.get("modernity_score") is not None:
        try:
            raw_mod = float(vlm["modernity_score"])
            vlm_mod = raw_mod / 10.0 if raw_mod > 1.0 else raw_mod
            vlm_mod = max(0.0, min(1.0, vlm_mod))
            sub_scores.append(vlm_mod)
            notes.append(f"內裝現代感 {round(vlm_mod * 10, 1)}/10")
        except (TypeError, ValueError):
            vlm_mod = None

    if not sub_scores:
        return {
            "score": None,
            "effective_year": None,
            "opened_year": opened,
            "renovated_year": renovated,
            "room_sqm": sqm_val,
            "suitcases_2x29": None,
            "vlm_modernity": None,
            "detail": None,
        }

    hw_score = round(sum(sub_scores) / len(sub_scores), 4)
    return {
        "score": hw_score,
        "effective_year": effective_year,
        "opened_year": opened,
        "renovated_year": renovated,
        "room_sqm": sqm_val,
        "suitcases_2x29": suitcases_2x29,
        "vlm_modernity": round(vlm_mod, 3) if vlm_mod is not None else None,
        "detail": "・".join(notes) if notes else None,
    }


def assess_brand_cp(
    prop: dict,
    quote: dict | None = None,
    band: dict | None = None,
) -> dict:
    """Evaluate brand tier + hidden perks value (onsen, late ramen, lounge, etc.)."""
    matched = match_brand(prop.get("name"), prop.get("name_en"))
    explicit_tier = prop.get("brand_tier")
    tier = (matched["brand_tier"] if matched else None) or explicit_tier
    if not tier:
        return {
            "score": None,
            "brand_id": None,
            "brand_name": None,
            "brand_tier": None,
            "brand_tier_label": None,
            "perks": [],
            "perk_labels": [],
            "perk_value_twd": 0,
            "effective_price_twd": None,
            "detail": None,
        }

    perks = list(matched["perks"]) if matched else []
    perk_val = int(matched["perk_value_twd"]) if matched else 0
    # Do not credit breakfast_quality value when the quote explicitly excludes breakfast.
    if quote and quote.get("breakfast") is False and "breakfast_quality" in perks:
        perk_val = max(0, perk_val - 200)

    nightly = None
    if quote:
        nightly = quote.get("price_twd") if quote.get("price_twd") is not None else quote.get("price")
    effective_price = max(0.0, round(float(nightly) - perk_val, 2)) if nightly else None

    base = BRAND_TIER_SCORES.get(tier, 0.65)
    denom = float(nightly) if nightly and float(nightly) > 0 else 3500.0
    perk_boost = min(0.22, perk_val / max(denom, 1500.0))
    cp_score = base * 0.80 + perk_boost

    if band and band.get("usable") and band.get("p50") and effective_price is not None:
        if effective_price <= band["p50"]:
            cp_score += 0.10
    cp_score = round(max(0.0, min(1.0, cp_score)), 4)

    tier_label = BRAND_TIER_LABELS.get(tier, tier)
    brand_label = matched["brand_name"] if matched else tier_label
    perk_labels = [PERK_LABELS.get(p, p) for p in perks]
    parts = [f"{brand_label}（{tier_label}）"]
    if perk_labels:
        parts.append("附 " + "、".join(perk_labels[:3]))
    if perk_val > 0:
        parts.append(f"隱形福利約 NT${perk_val:,}/晚")

    return {
        "score": cp_score,
        "brand_id": matched["brand_id"] if matched else None,
        "brand_name": matched["brand_name"] if matched else None,
        "brand_tier": tier,
        "brand_tier_label": tier_label,
        "perks": perks,
        "perk_labels": perk_labels,
        "perk_value_twd": perk_val,
        "effective_price_twd": effective_price,
        "detail": "｜".join(parts),
    }


def enrich_property_quality(
    prop: dict,
    content: dict | None = None,
    *,
    use_vlm: bool = False,
) -> dict:
    """Compute hardware, brand CP, 6-aspect review red-flags, and optional VLM interior check.

    When `use_vlm=True`, calls `flightclaw.vision.complete_vision_json()` on cached
    interior images / review excerpts, falling back gracefully when offline,
    unconfigured, or blocked in `FLIGHTCLAW_TEST_MODE=1`.
    """
    content = content or {}
    reviews = content.get("reviews") or []
    description = content.get("description")
    det = analyze_reviews(
        reviews,
        description,
        existing_aspect_scores=content.get("aspect_scores"),
        existing_red_flags=content.get("red_flags"),
    )
    aspect_scores = dict(det["aspect_scores"])
    red_flags = list(det["red_flags"])
    vlm_interior = content.get("vlm_interior") if isinstance(content.get("vlm_interior"), dict) else None

    if use_vlm and vlm_interior is None and (content.get("images_b64") or content.get("images") or reviews or description):
        try:
            try:
                from .. import vision
            except ImportError:
                import vision
            system_prompt = (
                "You evaluate hotel interior photos and guest reviews. "
                "Return strict JSON with keys: modernity_score (1-10 number or null), "
                "bath_modernity (1-10 or null), space_for_two_29in (true/false/null), "
                "summary (short Traditional Chinese phrase), "
                "aspect_flags (object mapping any of soundproofing,bathroom,cleanliness,smoke,ac,elevator to null or 0-1 score)."
            )
            excerpt_lines = []
            if prop.get("name"):
                excerpt_lines.append(f"Hotel: {prop['name']}")
            if description:
                excerpt_lines.append(f"Description: {str(description)[:400]}")
            if reviews:
                excerpt_lines.append("Guest reviews:\n" + "\n".join(f"- {r[:220]}" for r in reviews[:8]))
            if content.get("images") and not content.get("images_b64"):
                excerpt_lines.append(f"Gallery photo count: {len(content['images'])}")
            vlm_resp = vision.complete_vision_json(
                system_prompt,
                "\n".join(excerpt_lines) or "Evaluate hotel interior quality.",
                images_b64=content.get("images_b64"),
                operation="stays.interior_quality",
            )
            if isinstance(vlm_resp, dict):
                vlm_interior = vlm_resp
                vlm_flags = vlm_resp.get("aspect_flags")
                if isinstance(vlm_flags, dict):
                    for aspect in REVIEW_ASPECTS:
                        val = vlm_flags.get(aspect)
                        if val is None:
                            continue
                        try:
                            num = float(val)
                            if 0.0 <= num <= 1.0:
                                if aspect_scores[aspect] is None:
                                    aspect_scores[aspect] = round(num, 3)
                                if num < 0.45 and not any(f["aspect"] == aspect for f in red_flags):
                                    red_flags.append({
                                        "aspect": aspect,
                                        "label": ASPECT_LABELS[aspect],
                                        "severity": "medium",
                                        "negative_mentions": 1,
                                        "positive_mentions": 0,
                                        "evidence": [str(vlm_resp.get("summary") or "VLM/LLM 評論檢查警示")[:120]],
                                    })
                        except (TypeError, ValueError):
                            pass
        except Exception:  # noqa: BLE001 - graceful offline/test-mode fallback
            pass

    brand_cp = assess_brand_cp(prop)
    hardware = assess_hardware(prop, {**content, "vlm_interior": vlm_interior})
    return {
        "brand_cp": brand_cp,
        "hardware": hardware,
        "aspect_scores": aspect_scores,
        "red_flags": red_flags,
        "vlm_interior": vlm_interior,
    }


# ---------- tri-state attribute evaluation ----------

def _amenities_collection(prop: dict, content: dict | None = None):
    raw = prop.get("amenities")
    if raw is None and content:
        raw = content.get("amenities")
    return raw


def _has(attr: str, prop: dict, quote: dict, spec: dict | None = None,
         content: dict | None = None) -> bool | None:
    """Tri-state: True / False / None-for-unknown."""
    if attr == "free_cancel":
        if quote.get("free_cancel_until"):
            return True
        return quote.get("refundable")

    if attr == "breakfast":
        return quote.get("breakfast")

    if attr == "non_smoking":
        smoking = str(quote.get("smoking") or "").strip().lower()
        if smoking:
            if any(tok in smoking for tok in ("non_smoking", "non-smoking", "nonsmoking", "smoke_free", "禁菸", "禁煙")):
                return True
            if smoking in ("smoking", "吸菸", "吸煙") or "smoking" in smoking:
                return False
        if prop.get("non_smoking") is not None:
            return bool(prop["non_smoking"])
        room_txt = f"{quote.get('room_type') or ''}".lower()
        if any(tok in room_txt for tok in ("禁菸", "禁煙", "non-smoking", "non smoking", "smoke-free")):
            return True
        if any(tok in room_txt for tok in ("吸菸房", "吸煙房", "smoking room")):
            return False
        amenities = _amenities_collection(prop, content)
        if isinstance(amenities, dict) and "non_smoking" in amenities and amenities["non_smoking"] is not None:
            return bool(amenities["non_smoking"])
        if isinstance(amenities, (list, tuple, set)):
            lowered = [str(a).strip().lower() for a in amenities]
            if any("non-smoking" in a or "smoke-free" in a or "禁菸" in a or "禁煙" in a for a in lowered):
                return True
        return None

    if attr == "twin_beds":
        bed = str(quote.get("bed_type") or "").strip().lower()
        if bed:
            if any(tok in bed for tok in ("twin", "雙床", "兩床", "two beds")):
                return True
            if any(tok in bed for tok in ("double", "queen", "king", "single", "一大床", "單人")):
                return False
        room_txt = f"{quote.get('room_type') or ''}".lower()
        if any(tok in room_txt for tok in ("twin", "雙床", "兩床")):
            return True
        if any(tok in room_txt for tok in ("一大床", "double", "king", "queen", "單人房", "single room")):
            return False
        return None

    if attr == "onsen":
        if prop.get("onsen") is not None:
            return bool(prop["onsen"])
        bath = str(quote.get("bath_type") or "").strip().lower()
        if any(tok in bath for tok in ("onsen", "大浴場", "溫泉", "温泉", "hot spring")):
            return True
        amenities = _amenities_collection(prop, content)
        if isinstance(amenities, dict) and "onsen" in amenities and amenities["onsen"] is not None:
            return bool(amenities["onsen"])
        if isinstance(amenities, (list, tuple, set)):
            lowered = [str(a).strip().lower() for a in amenities]
            if any(tok in a for a in lowered for tok in ("onsen", "hot spring", "public bath", "大浴場", "溫泉", "温泉")):
                return True
        brand = match_brand(prop.get("name"), prop.get("name_en"))
        if brand and "onsen" in brand["perks"]:
            return True
        return None

    if attr == "elevator_access":
        if prop.get("elevator_access") is not None:
            return bool(prop["elevator_access"])
        no_elevator_tokens = ("沒電梯", "無電梯", "沒有電梯", "no elevator", "no lift", "stairs only", "爬樓梯")
        amenities = _amenities_collection(prop, content)
        if isinstance(amenities, dict):
            for key in ("elevator_access", "elevator"):
                if key in amenities and amenities[key] is not None:
                    return bool(amenities[key])
        if isinstance(amenities, (list, tuple, set)):
            lowered = [str(a).strip().lower() for a in amenities]
            if any(tok in a for a in lowered for tok in no_elevator_tokens):
                return False
            if any(tok in a for a in lowered for tok in ("elevator", "lift", "電梯", "無障礙", "wheelchair")):
                return True
        red_flags = prop.get("red_flags")
        if red_flags is None and content:
            red_flags = content.get("red_flags")
        for flag in red_flags or []:
            if isinstance(flag, dict) and flag.get("aspect") == "elevator":
                ev = " ".join(str(x).lower() for x in (flag.get("evidence") or []))
                if any(tok in ev for tok in no_elevator_tokens):
                    return False
        return None

    if attr == "min_sqm":
        sqm = prop.get("room_sqm") if prop.get("room_sqm") is not None else quote.get("room_sqm")
        if sqm is None:
            return None
        threshold = (spec or {}).get("min_room_sqm") or 20.0
        try:
            return float(sqm) >= float(threshold)
        except (TypeError, ValueError):
            return None

    return None


def hard_filter(prop: dict, quote: dict, spec: dict,
                content: dict | None = None) -> dict:
    """Apply the boolean conditions. Returns {passed, reasons, codes, unverifiable}."""
    reasons: list[str] = []
    codes: list[str] = []
    unverifiable: list[str] = []

    def reject(code: str, text: str):
        codes.append(code)
        reasons.append(text)

    budget = (spec.get("budget_nightly") or {}).get("max")
    price = quote.get("price_twd") or quote.get("price")
    if budget and price and price > budget:
        reject("budget", f"每晚 NT${round(price):,} 超過上限 NT${round(budget):,}")

    min_stars = spec.get("min_stars")
    if min_stars and prop.get("stars") is not None and prop["stars"] < min_stars:
        reject("stars", f"{prop['stars']:g}★ 低於 {min_stars:g}★")

    min_rating = spec.get("min_rating")
    if min_rating and prop.get("rating") is not None and prop["rating"] < min_rating:
        reject("rating", f"評分 {prop['rating']} 低於 {min_rating}")

    for attr in spec.get("must") or []:
        if attr not in KNOWN_ATTRS:
            unverifiable.append(attr)
            continue
        value = _has(attr, prop, quote, spec, content=content)
        if value is None:
            unverifiable.append(attr)
        elif not value:
            reject("missing", f"沒有{ATTR_LABELS.get(attr, attr)}")

    for attr in spec.get("avoid") or []:
        if attr not in KNOWN_ATTRS:
            unverifiable.append(attr)
            continue
        if _has(attr, prop, quote, spec, content=content):
            reject("excluded", f"排除{ATTR_LABELS.get(attr, attr)}")

    location = spec.get("location") or {}
    areas = location.get("areas") or []
    if areas and prop.get("area_id") not in areas:
        reject("area", "不在指定區域")

    max_walk = location.get("max_walk_min")
    if max_walk and prop.get("walk_min") is not None and prop["walk_min"] > max_walk:
        reject("walk", f"步行 {prop['walk_min']} 分超過 {max_walk} 分")

    return {
        "passed": not reasons,
        "reasons": reasons,
        "codes": codes,
        "unverifiable": sorted(set(unverifiable)),
    }


def _price_component(quote: dict, band: dict | None) -> tuple[float | None, str | None]:
    """Where this price sits in the band. None when the band cannot support it."""
    price = quote.get("price_twd") or quote.get("price")
    if not price or not band or not band.get("usable"):
        return None, None
    p25, p50, p75 = band.get("p25"), band.get("p50"), band.get("p75")
    if p50 is None:
        return None, None
    if p25 is not None and price <= p25:
        return 1.0, f"同區同級距的 P25 以下（中位 NT${round(p50):,}）"
    if price <= p50:
        span = max(1.0, p50 - (p25 or p50 * 0.8))
        return 0.75 + 0.25 * (p50 - price) / span, f"低於中位 NT${round(p50):,}"
    if p75 is not None and price <= p75:
        span = max(1.0, p75 - p50)
        return 0.35 * (p75 - price) / span, f"高於中位 NT${round(p50):,}"
    return 0.0, f"落在同區最貴的四分之一（中位 NT${round(p50):,}）"


def _location_component(prop: dict, spec: dict) -> tuple[float | None, str | None]:
    walk = prop.get("walk_min")
    if walk is None:
        return None, None
    target = (spec.get("location") or {}).get("max_walk_min") or 12
    station = prop.get("hub_station") or prop.get("area_name") or "市中心"
    score = max(0.0, min(1.0, 1.0 - (walk - 2) / (target * 2)))
    return score, f"{station}步行約 {walk} 分"


def _rating_component(prop: dict) -> tuple[float | None, str | None]:
    rating = prop.get("rating")
    if rating is None:
        return None, None
    reviews = prop.get("review_count") or 0
    confidence = min(1.0, math.log10(1 + reviews) / math.log10(2001)) if reviews else 0.35
    detail = f"{rating} 分（{reviews:,} 則）" if reviews else f"{rating} 分（評論數不明）"
    return min(1.0, rating / 10) * (0.55 + 0.45 * confidence), detail


def _amenity_component(prop: dict, quote: dict, spec: dict) -> tuple[float | None, str | None]:
    wanted = [a for a in (spec.get("nice") or []) if a in KNOWN_ATTRS]
    if not wanted:
        return None, None
    hits = [a for a in wanted if _has(a, prop, quote, spec)]
    if not hits:
        return 0.0, None
    return len(hits) / len(wanted), "、".join(ATTR_LABELS.get(a, a) for a in hits)


def score(prop: dict, quote: dict, band: dict | None, spec: dict,
          content: dict | None = None) -> dict:
    """Rank one candidate and say why, in arguable lines.

    Components that cannot be computed are dropped and the weights renormalise,
    rather than counting as zero — unknown is not false.
    """
    hw = assess_hardware(prop, content)
    bcp = assess_brand_cp(prop, quote, band)
    review_diag = analyze_reviews(
        (content or {}).get("reviews") or prop.get("reviews"),
        (content or {}).get("description"),
        existing_aspect_scores=(content or {}).get("aspect_scores") or prop.get("aspect_scores"),
        existing_red_flags=(content or {}).get("red_flags") or prop.get("red_flags"),
    )
    red_flags = review_diag["red_flags"]

    parts = {
        "price": _price_component(quote, band),
        "location": _location_component(prop, spec),
        "rating": _rating_component(prop),
        "amenity": _amenity_component(prop, quote, spec),
        "hardware": (hw["score"], hw["detail"]),
        "brand_cp": (bcp["score"], bcp["detail"]),
    }
    total_weight = sum(WEIGHTS[k] for k, (value, _) in parts.items() if value is not None)
    if total_weight <= 0:
        total = 0.0
    else:
        total = sum(WEIGHTS[k] * value for k, (value, _) in parts.items()
                    if value is not None) / total_weight

    if red_flags:
        penalty = min(0.18, sum(0.08 if f.get("severity") == "high" else 0.05 for f in red_flags))
        total = max(0.0, total - penalty)

    reasons: list[str] = []
    location_detail = parts["location"][1]
    if location_detail:
        extras = []
        rating_detail = parts["rating"][1]
        if rating_detail:
            extras.append(rating_detail)
        if quote.get("free_cancel_until"):
            extras.append(f"免費取消到 {quote['free_cancel_until']}")
        elif quote.get("refundable"):
            extras.append("可免費取消（未給期限）")
        reasons.append(" ｜ ".join([location_detail, *extras]))
    price_detail = parts["price"][1]
    if price_detail:
        reasons.append(price_detail)
    if hw["detail"]:
        reasons.append(hw["detail"])
    if bcp["detail"]:
        reasons.append(bcp["detail"])
    if red_flags:
        flag_names = "、".join(f["label"] for f in red_flags[:3])
        reasons.append(f"⚠️ 評論警訊：{flag_names}")
    amenity_detail = parts["amenity"][1]
    if amenity_detail:
        reasons.append(amenity_detail)

    return {
        "score": round(total, 4),
        "components": {k: (round(v, 4) if v is not None else None)
                       for k, (v, _) in parts.items()},
        "reasons": reasons,
        "priced_against_band": parts["price"][0] is not None,
        "quality": {
            "hardware": hw,
            "brand_cp": bcp,
            "aspect_scores": review_diag["aspect_scores"],
            "red_flags": red_flags,
        },
    }


def rank(candidates: list[dict], band: dict | None, spec: dict,
         limit: int | None = None) -> dict:
    """Filter then order. Returns the survivors plus what was excluded and why."""
    kept: list[dict] = []
    rejected: list[dict] = []
    unverifiable: set[str] = set()

    for entry in candidates:
        prop, quote = entry["property"], entry["quote"]
        content = entry.get("content")
        verdict = hard_filter(prop, quote, spec, content=content)
        unverifiable.update(verdict["unverifiable"])
        if not verdict["passed"]:
            rejected.append({"property": prop, "quote": quote,
                             "reasons": verdict["reasons"],
                             "codes": verdict["codes"]})
            continue
        scored = score(prop, quote, band, spec, content=content)
        kept.append({**entry, **scored})

    kept.sort(key=lambda item: (-item["score"],
                                item["quote"].get("price_twd") or item["quote"].get("price") or 0))
    if limit:
        kept = kept[:limit]
    return {
        "results": kept,
        "rejected_count": len(rejected),
        "rejected_reasons": _summarise(rejected),
        "unverifiable": sorted(unverifiable),
        "band_used": bool(band and band.get("usable")),
    }


def _summarise(rejected: list[dict]) -> list[dict]:
    """Count which *condition* excluded things, so the user knows what to relax."""
    counts: dict[str, int] = {}
    for entry in rejected:
        for code in entry.get("codes") or []:
            counts[code] = counts.get(code, 0) + 1
    return [{"code": code, "reason": CONDITION_LABELS.get(code, code), "count": count}
            for code, count in sorted(counts.items(), key=lambda kv: -kv[1])]
