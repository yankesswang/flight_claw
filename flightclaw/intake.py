"""Receipt OCR, confirmation email/PDF draft parser (P0-9), and social/blog place extractor (P1-5).

Deterministic boundary:
- File size guard (`MAX_INTAKE_BYTES = 10 MB`), MIME/HTML/zlib-PDF text extraction,
  field validation, and DB commits (`commit_intake`) are 100% deterministic.
- `parse_intake()` NEVER writes to the database; it only produces an uncommitted
  draft `{kind, confidence, fields, warnings}`.
- `extract_places_from_source()` uses LLM/VLM only to extract candidate place names,
  then verifies every place deterministically via `maps.places.search()` before
  inserting into `itinerary.add_item(..., day_index=None, status="candidate")`.
"""

from __future__ import annotations

import asyncio
import base64
import email
import email.policy
import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import zlib
from html.parser import HTMLParser
from typing import Any

try:
    from . import (
        agent, cities, itinerary, trip_bookings, trip_expenses, trips, vision, web_enrich,
    )
    from .maps import client as maps_client
    from .maps import places as maps_places
except ImportError:  # loaded via sys.path
    import agent
    import cities
    import itinerary
    import trip_bookings
    import trip_expenses
    import trips
    import vision
    import web_enrich
    from maps import client as maps_client
    from maps import places as maps_places

MAX_INTAKE_BYTES = 10 * 1024 * 1024  # 10 MB hard cap (HTTP 413)
INTAKE_KINDS = ("expense", "stay", "flight", "reservation")

_ORIG_WEB_ENRICH_FETCH = web_enrich._fetch_pages


class IntakeTooLargeError(ValueError):
    """Raised when uploaded file / payload exceeds MAX_INTAKE_BYTES (HTTP 413)."""


def _is_test_mode() -> bool:
    return (os.environ.get("FLIGHTCLAW_TEST_MODE") or "").strip() == "1"


# ---------- stdlib HTML / EML / PDF text extraction ----------

class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag.lower() in ("script", "style", "noscript", "head"):
            self._skip_depth += 1
        elif tag.lower() in ("br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4"):
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in ("script", "style", "noscript", "head") and self._skip_depth > 0:
            self._skip_depth -= 1
        elif tag.lower() in ("p", "div", "li", "tr", "h1", "h2", "h3", "h4"):
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._chunks.append(data)

    def get_text(self) -> str:
        raw = html.unescape("".join(self._chunks))
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines()]
        return "\n".join(ln for ln in lines if ln)


def extract_text_from_html(html_text: str) -> str:
    parser = _HTMLTextExtractor()
    parser.feed(html_text or "")
    parser.close()
    return parser.get_text()


def extract_text_from_eml(raw_bytes: bytes) -> str:
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(raw_bytes)
    headers = []
    for h in ("Subject", "From", "Date"):
        val = msg.get(h)
        if val:
            headers.append(f"{h}: {val}")

    plain_parts: list[str] = []
    html_parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            try:
                content = part.get_content()
            except Exception:
                payload = part.get_payload(decode=True) or b""
                content = payload.decode("utf-8", errors="replace")
            if not isinstance(content, str):
                continue
            if ctype == "text/plain":
                plain_parts.append(content.strip())
            elif ctype == "text/html":
                html_parts.append(extract_text_from_html(content))
    else:
        ctype = (msg.get_content_type() or "").lower()
        try:
            content = msg.get_content()
        except Exception:
            content = (msg.get_payload(decode=True) or b"").decode("utf-8", errors="replace")
        if isinstance(content, str):
            if ctype == "text/html":
                html_parts.append(extract_text_from_html(content))
            else:
                plain_parts.append(content.strip())

    body = "\n\n".join(p for p in plain_parts if p) or "\n\n".join(h for h in html_parts if h)
    return "\n".join(headers + ([""] if headers and body else []) + ([body] if body else [])).strip()


def _decode_pdf_literal(raw: bytes) -> str:
    """Decode a PDF literal string `(...)` handling escape sequences."""
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == 92 and i + 1 < n:  # backslash
            nxt = raw[i + 1]
            escapes = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12,
                       ord("("): 40, ord(")"): 41, ord("\\"): 92}
            if nxt in escapes:
                out.append(escapes[nxt])
                i += 2
                continue
            if 48 <= nxt <= 55:  # octal \ddd
                oct_digits = bytes([nxt])
                j = i + 2
                while j < min(i + 4, n) and 48 <= raw[j] <= 55:
                    oct_digits += bytes([raw[j]])
                    j += 1
                out.append(int(oct_digits, 8) & 0xFF)
                i = j
                continue
            if nxt in (10, 13):  # line continuation
                i += 2
                if nxt == 13 and i < n and raw[i] == 10:
                    i += 1
                continue
        out.append(ch)
        i += 1
    if out.startswith(b"\xfe\xff"):
        return out[2:].decode("utf-16-be", errors="replace")
    return out.decode("utf-8", errors="replace")


def _extract_pdf_text_from_stream(stream_bytes: bytes) -> list[str]:
    texts: list[str] = []
    # Prefer BT...ET blocks, or fall back to entire stream if BT/ET omitted
    blocks = re.findall(rb"BT\b(.*?)\bET", stream_bytes, flags=re.DOTALL) or [stream_bytes]
    for block in blocks:
        # Match literal strings (...) followed by Tj or inside [...] TJ
        for m in re.finditer(rb"\((?:\\.|[^\\()])*\)\s*Tj|\[(.*?)\]\s*TJ", block, flags=re.DOTALL):
            if m.group(1) is not None:
                parts = re.findall(rb"\((?:\\.|[^\\()])*\)", m.group(1), flags=re.DOTALL)
                joined = "".join(_decode_pdf_literal(p[1:-1]) for p in parts)
                if joined.strip():
                    texts.append(joined.strip())
            else:
                raw_lit = m.group(0)
                end_paren = raw_lit.rfind(b")")
                if end_paren > 0:
                    decoded = _decode_pdf_literal(raw_lit[1:end_paren])
                    if decoded.strip():
                        texts.append(decoded.strip())
        # Hex strings <FEFF...> Tj
        for m in re.finditer(rb"<([0-9A-Fa-f\s]+)>\s*Tj", block):
            hex_clean = re.sub(rb"\s+", b"", m.group(1))
            if len(hex_clean) % 2 == 0 and hex_clean:
                try:
                    raw_hex = bytes.fromhex(hex_clean.decode("ascii"))
                    if raw_hex.startswith(b"\xfe\xff"):
                        s = raw_hex[2:].decode("utf-16-be", errors="replace")
                    else:
                        s = raw_hex.decode("utf-8", errors="replace")
                    if s.strip():
                        texts.append(s.strip())
                except ValueError:
                    pass
    return texts


def extract_text_from_pdf(raw_bytes: bytes) -> str:
    """Lightweight stdlib zlib/BT-ET PDF text extractor (no pypdf/pdftotext required)."""
    if not raw_bytes:
        return ""
    lines: list[str] = []
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\n?endstream", raw_bytes, flags=re.DOTALL):
        chunk = m.group(1)
        decoded_stream = None
        for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS, zlib.MAX_WBITS | 32):
            try:
                decoded_stream = zlib.decompress(chunk, wbits)
                break
            except zlib.error:
                continue
        if decoded_stream is None:
            decoded_stream = chunk
        lines.extend(_extract_pdf_text_from_stream(decoded_stream))

    if not lines:
        lines.extend(_extract_pdf_text_from_stream(raw_bytes))

    cleaned = [re.sub(r"\s+", " ", ln).strip() for ln in lines if ln.strip()]
    return "\n".join(cleaned)


def _check_size_limit(raw_bytes: bytes | None, raw_text: str | None,
                      images_b64: list[dict] | None) -> int:
    total = 0
    if raw_bytes is not None:
        if len(raw_bytes) > MAX_INTAKE_BYTES:
            raise IntakeTooLargeError(f"檔案大小 {len(raw_bytes):,} bytes 超過 10 MB 上限")
        total += len(raw_bytes)
    if raw_text:
        tb = len(raw_text.encode("utf-8", errors="replace"))
        if tb > MAX_INTAKE_BYTES:
            raise IntakeTooLargeError(f"輸入文字 {tb:,} bytes 超過 10 MB 上限")
        total += tb
    for img in images_b64 or []:
        if not isinstance(img, dict):
            continue
        data = str(img.get("data") or "")
        if data.startswith("data:") and "," in data:
            data = data.split(",", 1)[1]
        approx_bytes = (len(data) * 3) // 4
        total += approx_bytes
        if total > MAX_INTAKE_BYTES:
            raise IntakeTooLargeError("上傳圖片或附件總大小超過 10 MB 上限")
    return total


# ---------- Intake parsing (P0-9) ----------

_SYSTEM_INTAKE = """你是旅遊憑證與收據解析助理。請從提供的收據圖片、訂房／機票／票券確認信或文字內容中，擷取成結構化草稿。

只回傳單一合法 JSON 物件：
{
  "kind": "expense" | "stay" | "flight" | "reservation",
  "confidence": 0.0~1.0,
  "fields": { ... },
  "warnings": ["不確定或待使用者確認的地方"]
}

各 kind 對應的 fields 鍵名：
- expense: {"title": str, "amount": float, "currency": "TWD"|"JPY"|"USD"|..., "category": "food"|"transport"|"shopping"|"activity"|"stay"|"flight"|"transfer"|"visa"|"other", "spent_on": "YYYY-MM-DD"|null, "note": str|null}
- stay: {"name": str, "checkin_date": "YYYY-MM-DD", "checkout_date": "YYYY-MM-DD", "checkin_time": "HH:MM"|null, "checkout_time": "HH:MM"|null, "address": str|null, "confirmation": str|null, "platform": str|null, "price_twd": float|null, "free_cancel_until": "YYYY-MM-DD"|null, "notes": str|null}
- flight: {"pnr": str|null, "airline": str|null, "platform": str|null, "outbound_dep": "YYYY-MM-DD HH:MM"|null, "outbound_arr": "YYYY-MM-DD HH:MM"|null, "inbound_dep": "YYYY-MM-DD HH:MM"|null, "inbound_arr": "YYYY-MM-DD HH:MM"|null, "outbound_terminal": str|null, "booked_flight_twd": float|null, "notes": str|null}
- reservation: {"title": str, "kind": "train"|"bus"|"ferry"|"car"|"taxi"|"restaurant"|"activity"|"flight"|"other", "start_at": "YYYY-MM-DD HH:MM"|null, "end_at": "YYYY-MM-DD HH:MM"|null, "from_name": str|null, "to_name": str|null, "location": str|null, "confirmation": str|null, "provider": str|null, "price_twd": float|null, "notes": str|null}

規則：
1. 只填有根據的欄位，不知道就填 null，絕不編造確認碼、金額或日期。
2. 若資訊模糊或幣別非台幣而無法確認台幣金額，請寫進 warnings。"""


def _heuristic_parse_intake(text: str) -> dict:
    """Deterministic fallback parser when LLM/VLM is unavailable or in offline mode."""
    t = text or ""
    low = t.lower()
    warnings: list[str] = []

    dates = re.findall(r"(20\d{2}[-/]\d{1,2}[-/]\d{1,2})", t)
    norm_dates = []
    for d in dates:
        parts = re.split(r"[-/]", d)
        norm_dates.append(f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}")

    conf_m = re.search(
        r"(?:pnr|booking\s*(?:id|ref|code|number)|confirmation(?:\s*#|\s*code)?|訂位代號|確認碼|預訂編號)\s*[:：#]?\s*([A-Z0-9-]{5,16})",
        t, re.IGNORECASE,
    )
    confirmation = conf_m.group(1).strip() if conf_m else None

    cur_m = re.search(
        r"(?:(TWD|NT\$|JPY|¥|USD|\$|EUR|€|KRW|₩|THB|HKD|SGD)\s*([0-9][0-9,]*(?:\.\d{1,2})?))|"
        r"([0-9][0-9,]*(?:\.\d{1,2})?)\s*(TWD|JPY|USD|EUR|KRW|THB|HKD|SGD|日圓|日幣|台幣|元)",
        t, re.IGNORECASE,
    )
    amount = None
    currency = "TWD"
    if cur_m:
        if cur_m.group(1) and cur_m.group(2):
            raw_cur, raw_amt = cur_m.group(1), cur_m.group(2)
        else:
            raw_amt, raw_cur = cur_m.group(3), cur_m.group(4)
        try:
            amount = float(raw_amt.replace(",", ""))
        except ValueError:
            amount = None
        cur_map = {
            "NT$": "TWD", "台幣": "TWD", "元": "TWD", "TWD": "TWD",
            "¥": "JPY", "日圓": "JPY", "日幣": "JPY", "JPY": "JPY",
            "$": "USD", "USD": "USD", "€": "EUR", "EUR": "EUR",
            "₩": "KRW", "KRW": "KRW",
        }
        currency = cur_map.get(raw_cur.upper(), cur_map.get(raw_cur, raw_cur.upper()))

    if any(k in low for k in ("check-in", "checkin", "hotel", "入住", "退房", "booking.com", "agoda", "飯店", "旅館")):
        kind = "stay"
        name_m = re.search(r"(?:hotel|property|飯店|旅館|住宿)[:：\s]+([^\n]{2,60})", t, re.IGNORECASE)
        name = name_m.group(1).strip() if name_m else (t.splitlines()[0].strip()[:60] if t.strip() else "未命名住宿")
        cancel_m = re.search(r"(?:free cancel(?:lation)?(?:\s*until)?|免費取消(?:截止|至|到)?)\s*[:：]?\s*(20\d{2}[-/]\d{1,2}[-/]\d{1,2})", t, re.IGNORECASE)
        free_cancel = None
        if cancel_m:
            p = re.split(r"[-/]", cancel_m.group(1))
            free_cancel = f"{int(p[0]):04d}-{int(p[1]):02d}-{int(p[2]):02d}"
        fields = {
            "name": name,
            "checkin_date": norm_dates[0] if len(norm_dates) >= 1 else None,
            "checkout_date": norm_dates[1] if len(norm_dates) >= 2 else None,
            "confirmation": confirmation,
            "price_twd": amount if currency == "TWD" else None,
            "free_cancel_until": free_cancel,
        }
        if not fields["checkin_date"] or not fields["checkout_date"]:
            warnings.append("未能確認入住與退房日期，請手動補齊。")
        confidence = 0.55
    elif any(k in low for k in ("pnr", "flight", "boarding", "airline", "航班", "登機", "起飛", "航空")):
        kind = "flight"
        times = re.findall(r"(20\d{2}[-/]\d{1,2}[-/]\d{1,2})\s+(\d{1,2}:\d{2})", t)
        norm_times = []
        for d, hm in times:
            p = re.split(r"[-/]", d)
            norm_times.append(f"{int(p[0]):04d}-{int(p[1]):02d}-{int(p[2]):02d} {hm.zfill(5)}")
        fields = {
            "pnr": confirmation,
            "outbound_dep": norm_times[0] if len(norm_times) >= 1 else None,
            "outbound_arr": norm_times[1] if len(norm_times) >= 2 else None,
            "booked_flight_twd": amount if currency == "TWD" else None,
        }
        confidence = 0.55
    elif any(k in low for k in ("shinkansen", "train", "新幹線", "jr", "reservation", "訂位", "門票", "ticket")):
        kind = "reservation"
        title = (t.splitlines()[0].strip()[:60] if t.strip() else "預訂項目")
        fields = {
            "title": title,
            "kind": "train" if any(k in low for k in ("shinkansen", "train", "新幹線", "jr")) else "activity",
            "start_at": norm_dates[0] if norm_dates else None,
            "confirmation": confirmation,
            "price_twd": amount if currency == "TWD" else None,
        }
        confidence = 0.5
    else:
        kind = "expense"
        title = (t.splitlines()[0].strip()[:60] if t.strip() else "收據消費")
        fields = {
            "title": title,
            "amount": amount,
            "currency": currency,
            "category": "food" if any(k in low for k in ("ramen", "cafe", "coffee", "餐廳", "拉麵", "咖啡")) else "other",
            "spent_on": norm_dates[0] if norm_dates else None,
        }
        if amount is None:
            warnings.append("未能擷取金額，請手動填入後再儲存。")
        confidence = 0.5 if amount else 0.3

    return {"kind": kind, "confidence": confidence, "fields": fields, "warnings": warnings}


def parse_intake(
    trip_id: str | None = None,
    *,
    raw_text: str | None = None,
    raw_bytes: bytes | None = None,
    filename: str | None = None,
    content_type: str | None = None,
    images_b64: list[dict] | None = None,
    use_llm: bool = True,
) -> dict:
    """Parse a receipt image, EML confirmation, HTML, PDF, or plain text into an uncommitted draft."""
    _check_size_limit(raw_bytes, raw_text, images_b64)

    warnings: list[str] = []
    extracted_parts: list[str] = []
    if raw_text and raw_text.strip():
        extracted_parts.append(raw_text.strip())

    fname = (filename or "").lower()
    ctype = (content_type or "").lower()

    if raw_bytes:
        if raw_bytes.lstrip().startswith(b"%PDF-") or fname.endswith(".pdf") or "pdf" in ctype:
            pdf_text = extract_text_from_pdf(raw_bytes)
            if pdf_text:
                extracted_parts.append(pdf_text)
            else:
                warnings.append("PDF 未包含可直接擷取的文字（可能是掃描影像），建議上傳截圖或手動補填欄位。")
        elif fname.endswith(".eml") or "message/rfc822" in ctype:
            eml_text = extract_text_from_eml(raw_bytes)
            if eml_text:
                extracted_parts.append(eml_text)
        elif fname.endswith((".html", ".htm")) or "text/html" in ctype:
            html_txt = extract_text_from_html(raw_bytes.decode("utf-8", errors="replace"))
            if html_txt:
                extracted_parts.append(html_txt)
        elif fname.endswith((".png", ".jpg", ".jpeg", ".webp")) or ctype.startswith("image/"):
            mime = ctype.split(";")[0].strip() if ctype.startswith("image/") else (
                "image/png" if fname.endswith(".png")
                else "image/webp" if fname.endswith(".webp")
                else "image/jpeg"
            )
            images_b64 = list(images_b64 or []) + [{
                "mime": mime,
                "data": base64.b64encode(raw_bytes).decode("ascii"),
            }]
        else:
            decoded = raw_bytes.decode("utf-8", errors="replace").strip()
            if decoded:
                extracted_parts.append(decoded)

    combined_text = "\n\n".join(p for p in extracted_parts if p).strip()
    if not combined_text and not images_b64:
        return {
            "draft": True,
            "committed": False,
            "trip_id": trip_id,
            "kind": "expense",
            "confidence": 0.0,
            "fields": {},
            "warnings": warnings or ["沒有提供可解析的文字、檔案或圖片。"],
            "extracted_text_preview": "",
        }

    parsed: dict | None = None
    if use_llm:
        prompt_parts = []
        if trip_id:
            prompt_parts.append(f"旅程 ID：{trip_id}")
        if filename:
            prompt_parts.append(f"檔案名稱：{filename}")
        if combined_text:
            prompt_parts.append("文字內容：\n" + combined_text[:12000])
        user_prompt = "\n\n".join(prompt_parts) or "請從圖片擷取旅遊收據或訂位確認資訊。"
        try:
            parsed = vision.complete_vision_json(
                _SYSTEM_INTAKE,
                user_prompt,
                images_b64=images_b64,
                operation="intake.parse",
            )
        except Exception as exc:  # noqa: BLE001 - graceful fallback in offline/test mode
            warnings.append(f"AI 擷取未啟用或失敗，已改用規則解析草稿：{exc}")

    if not isinstance(parsed, dict) or not parsed.get("fields"):
        fallback = _heuristic_parse_intake(combined_text)
        parsed = fallback
        warnings.extend(fallback.get("warnings") or [])
    else:
        warnings.extend(str(w) for w in (parsed.get("warnings") or []) if w)

    kind = str(parsed.get("kind") or "expense").strip().lower()
    if kind not in INTAKE_KINDS:
        kind = "expense"

    try:
        conf = max(0.0, min(1.0, float(parsed.get("confidence") or 0.7)))
    except (TypeError, ValueError):
        conf = 0.7

    fields = parsed.get("fields") if isinstance(parsed.get("fields"), dict) else {}
    # Deduplicate warnings while preserving order
    dedup_warnings = list(dict.fromkeys(w for w in warnings if w))

    return {
        "draft": True,
        "committed": False,
        "trip_id": trip_id,
        "kind": kind,
        "confidence": round(conf, 2),
        "fields": fields,
        "warnings": dedup_warnings,
        "extracted_text_preview": combined_text[:400],
    }


def commit_intake(trip_id: str, kind: str, fields: dict) -> dict:
    """Deterministically validate and persist a user-confirmed intake draft."""
    if not isinstance(fields, dict):
        return {"error": "fields 必須是物件", "status": 400}
    trip = trips.get(trip_id)
    if trip is None:
        return {"error": "找不到這趟旅程", "status": 404}

    clean_kind = (kind or "").strip().lower()
    if clean_kind not in INTAKE_KINDS:
        return {"error": f"不支援的種類：{kind}", "status": 400}

    if clean_kind == "expense":
        amount = fields.get("amount")
        try:
            amount_val = float(amount) if amount is not None else None
        except (TypeError, ValueError):
            amount_val = None
        payload = {
            "title": fields.get("title") or "收據消費",
            "amount": amount_val,
            "currency": (fields.get("currency") or "TWD").upper(),
            "category": fields.get("category") if fields.get("category") in trip_expenses.CATEGORIES else "other",
            "spent_on": fields.get("spent_on"),
            "paid_by": fields.get("paid_by"),
            "split": fields.get("split"),
            "note": fields.get("note"),
            "amount_twd": fields.get("amount_twd"),
        }
        res = trip_expenses.add(trip_id, **payload)
        if res.get("error"):
            return res
        return {"ok": True, "committed": True, "kind": "expense", "trip_id": trip_id, "result": res}

    if clean_kind == "stay":
        payload = {
            "name": fields.get("name"),
            "checkin_date": fields.get("checkin_date"),
            "checkout_date": fields.get("checkout_date"),
            "checkin_time": fields.get("checkin_time"),
            "checkout_time": fields.get("checkout_time"),
            "address": fields.get("address"),
            "lat": fields.get("lat"),
            "lon": fields.get("lon"),
            "place_id": fields.get("place_id"),
            "confirmation": fields.get("confirmation"),
            "platform": fields.get("platform"),
            "price_twd": fields.get("price_twd"),
            "free_cancel_until": fields.get("free_cancel_until"),
            "notes": fields.get("notes"),
        }
        res = trip_bookings.add_stay(trip_id, **payload)
        if res.get("error"):
            return res
        return {"ok": True, "committed": True, "kind": "stay", "trip_id": trip_id, "result": res}

    if clean_kind == "reservation":
        r_kind = fields.get("kind") or "other"
        if r_kind not in trip_bookings.RESERVATION_KINDS:
            r_kind = "other"
        payload = {
            "title": fields.get("title"),
            "kind": r_kind,
            "start_at": fields.get("start_at"),
            "end_at": fields.get("end_at"),
            "from_name": fields.get("from_name"),
            "to_name": fields.get("to_name"),
            "location": fields.get("location"),
            "lat": fields.get("lat"),
            "lon": fields.get("lon"),
            "confirmation": fields.get("confirmation"),
            "provider": fields.get("provider"),
            "price_twd": fields.get("price_twd"),
            "status": fields.get("status") or "confirmed",
            "notes": fields.get("notes"),
        }
        res = trip_bookings.add_reservation(trip_id, **payload)
        if res.get("error"):
            return res
        return {"ok": True, "committed": True, "kind": "reservation", "trip_id": trip_id, "result": res}

    # clean_kind == "flight"
    allowed = {
        "status", "pnr", "airline", "platform",
        "outbound_dep", "outbound_arr", "inbound_dep", "inbound_arr",
        "outbound_terminal", "booked_flight_twd", "notes",
    }
    patch = {k: v for k, v in fields.items() if k in allowed and v is not None}
    if any(patch.get(k) for k in ("pnr", "outbound_dep", "booked_flight_twd")) and "status" not in patch:
        patch["status"] = "booked"
    if not patch:
        return {"error": "沒有可寫入的航班欄位", "status": 400}
    updated = trips.update(trip_id, **patch)
    if updated is None:
        return {"error": "找不到這趟旅程", "status": 404}
    return {"ok": True, "committed": True, "kind": "flight", "trip_id": trip_id, "result": {"trip": updated}}


# ---------- Social / Blog / URL Place Extractor (P1-5) ----------

_SYSTEM_EXTRACT_PLACES = """你是旅遊攻略與社群貼文解析助理。請從提供的部落格文章、IG/Threads 貼文文字、地圖清單或截圖中，擷取具體提到的景點、餐廳、咖啡廳或商店。

只回傳單一合法 JSON 物件：
{
  "places": [
    {
      "name": "店名或景點正式名稱",
      "query": "城市 + 店名/景點（給 Google Places 搜尋）",
      "kind": "sight" | "food" | "shop" | "activity",
      "note": "文章提到的一句話亮點或必點（可選）"
    }
  ]
}

規則：
1. 只列具體地點，不要列「市區」「老街美食」「某國」這種空泛詞。
2. 最多回傳 12 個地點。"""


def _is_http_url(text: str) -> bool:
    s = (text or "").strip()
    if not s or "\n" in s or " " in s:
        return False
    parsed = urllib.parse.urlparse(s)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _fetch_url_text(url: str) -> str | None:
    """Fetch web page markdown/text via web_enrich/crawl4ai, failing closed in test mode unless mocked."""
    # Allow if test explicitly patched web_enrich._fetch_pages
    if _is_test_mode() and web_enrich._fetch_pages is _ORIG_WEB_ENRICH_FETCH:
        return None
    try:
        if getattr(web_enrich, "_CRAWL4AI_AVAILABLE", False) or web_enrich._fetch_pages is not _ORIG_WEB_ENRICH_FETCH:
            pages = asyncio.run(web_enrich._fetch_pages([url]))
            if pages and url in pages:
                return pages[url]
    except Exception:
        pass
    if _is_test_mode():
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "flightclaw/1.0 (+intake)"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
        return extract_text_from_html(raw)
    except Exception:
        return None


def _heuristic_extract_places(text: str, city_hint: str) -> list[dict]:
    """Minimal fallback when LLM is unavailable: extract quoted or bulleted place names."""
    candidates: list[str] = []
    for m in re.finditer(r"[「『《【\"]([^」』》】\"\n]{2,32})[」』》】\"]", text or ""):
        name = m.group(1).strip()
        if name and name not in candidates:
            candidates.append(name)
    if not candidates:
        for ln in (text or "").splitlines():
            m = re.match(r"^\s*(?:[-*•]|\d+[.)、])\s*([^\n]{2,40})$", ln)
            if m:
                val = m.group(1).split("：")[0].split(":")[0].strip()
                if val and val not in candidates:
                    candidates.append(val)
    return [
        {"name": name, "query": f"{city_hint} {name}".strip(), "kind": "sight", "note": None}
        for name in candidates[:12]
    ]


def extract_places_from_source(
    trip_id: str,
    url_or_text: str,
    *,
    images_b64: list[dict] | None = None,
    import_to_candidates: bool = True,
    max_places: int = 12,
) -> dict:
    """Extract places from a blog/social URL, text, or screenshot, verify via Google Places,
    and import verified stops into `itinerary` candidate pool (`day_index=None`).
    """
    trip = trips.get(trip_id)
    if trip is None:
        return {"error": "找不到這趟旅程", "status": 404}

    src = (url_or_text or "").strip()
    if not src and not images_b64:
        return {"error": "請提供貼文連結、文字或截圖", "status": 400}

    _check_size_limit(None, src, images_b64)

    warnings: list[str] = []
    is_url = _is_http_url(src)
    content_text = src
    source_url = src if is_url else None

    if is_url:
        fetched = _fetch_url_text(src)
        if fetched:
            content_text = fetched
        else:
            warnings.append("無法直接抓取該網址內容（可能為測試模式或網站封鎖），請改貼文章文字或截圖。")
            return {
                "trip_id": trip_id,
                "source_url": source_url,
                "extracted_count": 0,
                "verified": [],
                "added": [],
                "unverified": [],
                "warnings": warnings,
            }

    city_hint = trip.get("city_name") or trip.get("destination_label") or trip.get("destination") or ""
    raw_places: list[dict] = []
    prompt = f"目的地：{city_hint}\n\n來源內容：\n{content_text[:10000]}"
    try:
        if images_b64:
            parsed = vision.complete_vision_json(
                _SYSTEM_EXTRACT_PLACES, prompt, images_b64=images_b64, operation="intake.extract_places",
            )
        else:
            parsed = agent.complete_json(
                _SYSTEM_EXTRACT_PLACES, prompt, operation="intake.extract_places",
            )
        raw_places = [p for p in (parsed.get("places") or []) if isinstance(p, dict) and p.get("name")]
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"AI 地點擷取未啟用或失敗，改以文字比對：{exc}")
        raw_places = _heuristic_extract_places(content_text, city_hint)

    limit = max(1, min(int(max_places or 12), 20))
    raw_places = raw_places[:limit]

    existing_plan = itinerary.plan(trip_id) or {"days": [], "candidates": []}
    existing_items = [
        item
        for d in (existing_plan.get("days") or [])
        for item in (d.get("items") or []) + (d.get("overflow") or [])
    ] + (existing_plan.get("candidates") or [])
    seen_place_ids = {i["place_id"] for i in existing_items if i.get("place_id")}
    seen_names = {str(i["name"]).strip().casefold() for i in existing_items if i.get("name")}

    verified: list[dict] = []
    added: list[dict] = []
    unverified: list[dict] = []

    for spot in raw_places:
        name = str(spot.get("name") or "").strip()
        query = str(spot.get("query") or f"{city_hint} {name}").strip()
        kind = str(spot.get("kind") or "sight").strip().lower()
        if kind not in itinerary.DEFAULT_DWELL:
            kind = "sight"
        note = str(spot.get("note") or "").strip() or None
        if source_url and note:
            note = f"{note}（來源：{source_url}）"
        elif source_url:
            note = f"來源：{source_url}"

        try:
            found = maps_places.search(query, limit=1, expected_name=name, trip_id=trip_id)
        except (maps_client.MapsError, maps_client.MapsUnconfigured) as exc:
            unverified.append({"name": name, "query": query, "reason": f"Google Places 無法查證：{exc}"})
            continue
        except Exception as exc:  # noqa: BLE001
            unverified.append({"name": name, "query": query, "reason": f"查證失敗：{exc}"})
            continue

        hit = (found.get("places") or [None])[0]
        if hit is None:
            unverified.append({"name": name, "query": query, "reason": "Google Places 查無此地點"})
            continue
        if not hit.get("place_like", True):
            unverified.append({"name": name, "query": query, "reason": f"Google 回傳行政區「{hit.get('name')}」，已略過"})
            continue

        verified_entry = {
            "asked_name": name,
            "name": hit.get("name") or name,
            "place_id": hit.get("place_id"),
            "address": hit.get("address"),
            "lat": hit.get("lat"),
            "lon": hit.get("lon"),
            "kind": kind,
        }
        verified.append(verified_entry)

        if import_to_candidates:
            pid = hit.get("place_id")
            norm_name = str(verified_entry["name"]).strip().casefold()
            if (pid and pid in seen_place_ids) or (norm_name and norm_name in seen_names):
                warnings.append(f"「{verified_entry['name']}」已在行程或候選池中，略過重複匯入。")
                continue
            created = itinerary.add_item(
                trip_id,
                verified_entry["name"],
                day_index=None,
                kind=kind,
                lat=hit.get("lat"),
                lon=hit.get("lon"),
                address=hit.get("address"),
                place_id=pid,
                hours_json=hit.get("hours_json"),
                note=note,
                source="intake",
                place_payload=hit,
            )
            if created and not created.get("error"):
                added.append(created)
                if pid:
                    seen_place_ids.add(pid)
                if norm_name:
                    seen_names.add(norm_name)

    return {
        "trip_id": trip_id,
        "source_url": source_url,
        "extracted_count": len(raw_places),
        "verified": verified,
        "added": added,
        "unverified": unverified,
        "warnings": list(dict.fromkeys(warnings)),
    }


# ---------- Wave 2 TOOL_SPECS (registered in M3 tool_registry.py) ----------

def _tool_parse_travel_intake(trip_id: str, raw_text: str, commit: bool = False) -> dict:
    draft = parse_intake(trip_id=trip_id, raw_text=raw_text)
    if commit and not draft.get("warnings"):
        return commit_intake(trip_id, draft["kind"], draft["fields"])
    return draft


def _tool_extract_places_from_source(
    trip_id: str, url_or_text: str, import_to_candidates: bool = True
) -> dict:
    return extract_places_from_source(
        trip_id, url_or_text, import_to_candidates=import_to_candidates
    )


TOOL_SPECS: list[dict[str, Any]] = [
    {
        "schema": {
            "type": "function",
            "function": {
                "name": "parse_travel_intake",
                "description": "解析電子機票、訂房確認信或收據文字成未寫入的草稿（預設僅預覽，不寫入資料庫）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "trip_id": {"type": "string", "description": "旅程 ID"},
                        "raw_text": {"type": "string", "description": "確認信或收據文字內容"},
                        "commit": {"type": "boolean", "description": "是否直接確認寫入（預設 false）"},
                    },
                    "required": ["trip_id", "raw_text"],
                },
            },
        },
        "impl": _tool_parse_travel_intake,
        "label": lambda a: "🧾 解析收據／確認信草稿",
        "mutating": False,
    },
    {
        "schema": {
            "type": "function",
            "function": {
                "name": "extract_places_from_source",
                "description": "從旅遊部落格、社群貼文網址或文字擷取景點／餐廳，經 Google Places 驗證後加入旅程候選池。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "trip_id": {"type": "string", "description": "旅程 ID"},
                        "url_or_text": {"type": "string", "description": "貼文／部落格網址或純文字"},
                        "import_to_candidates": {"type": "boolean", "description": "是否直接匯入候選池（預設 true）"},
                    },
                    "required": ["trip_id", "url_or_text"],
                },
            },
        },
        "impl": _tool_extract_places_from_source,
        "label": lambda a: "🔗 擷取貼文景點進候選池",
        "mutating": True,
    },
]
