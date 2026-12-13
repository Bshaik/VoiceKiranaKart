from __future__ import annotations

import difflib
import json
import re
from typing import Any

from backend.config import get_settings
from backend.mailer import dispatch_order_email, render_receipt_html
from backend.sheets_db import get_store, now_ist_iso

# Cache structured line items and full order metadata for recently created orders
_RECENT_ORDER_LINES: dict[str, list[dict[str, Any]]] = {}
_RECENT_ORDERS: dict[str, dict[str, Any]] = {}

_STOPWORDS = {
    "bhejo",
    "pampinchu",
    "chahiye",
    "kavali",
    "give",
    "send",
    "order",
    "bhaiya",
    "anna",
    "garu",
    "please",
    "aur",
    "inka",
    "mariyu",
    "and",
    "ka",
    "ke",
    "ki",
    "lo",
    "bhi",
    "ab",
}

_INDIC_PHRASE_MAP: dict[str, str] = {
    # Hindi (Devanagari) numbers, units & grocery terms
    "एक": "1",
    "दो": "2",
    "तीन": "3",
    "चार": "4",
    "पांच": "5",
    "पाँच": "5",
    "छह": "6",
    "दस": "10",
    "क्रेट": "crate",
    "पेटी": "peti",
    "किलो": "kilo",
    "पैकेट": "packet",
    "बस्ता": "bag",
    "बैग": "bag",
    "बाल्टी": "bucket",
    "लीटर": "litre",
    "भेजो": "bhejo",
    "चाहिए": "chahiye",
    "भैया": "bhaiya",
    "और": "aur",
    "दूध": "doodh",
    "टोंड": "toned",
    "फुल": "full",
    "क्रीम": "cream",
    "मलाई": "malai",
    "ताजा": "taaza",
    "ताज़ा": "taaza",
    "दही": "dahi",
    "चीनी": "cheeni",
    "शक्कर": "cheeni",
    "शुगर": "sugar",
    "गुड़": "gud",
    "गुड़": "gud",
    "चावल": "chawal",
    "सोना": "sona",
    "मसूरी": "masoori",
    "बासमती": "basmati",
    "आटा": "atta",
    "गेहूं": "gehu",
    "गेहूँ": "gehu",
    "तूर": "toor",
    "अरहर": "arhar",
    "दाल": "dal",
    "मूंग": "moong",
    "तेल": "tel",
    "सूरजमुखी": "sunflower",
    "सनफ्लावर": "sunflower",
    "मूंगफली": "groundnut",
    "नमक": "namak",
    "मिर्च": "mirch",
    "लाल": "lal",
    "हल्दी": "haldi",
    "चाय": "chai",
    "पत्ती": "patti",
    # Telugu script numbers, units & grocery terms
    "ఒకటి": "1",
    "ఒక": "1",
    "రెండు": "2",
    "మూడు": "3",
    "నాలుగు": "4",
    "ఐదు": "5",
    "ఆరు": "6",
    "పది": "10",
    "క్రేట్": "crate",
    "కిలో": "kilo",
    "ప్యాకెట్": "packet",
    "ప్యాకెట్లు": "packet",
    "బస్తా": "bag",
    "బ్యాగ్": "bag",
    "బకెట్": "bucket",
    "లీటర్": "litre",
    "పంపించు": "pampinchu",
    "పంపించండి": "pampinchu",
    "కావాలి": "kavali",
    "అన్న": "anna",
    "గారు": "garu",
    "మరియు": "mariyu",
    "పాలు": "paalu",
    "టోన్డ్": "toned",
    "చిక్కటి": "chikkati",
    "పెరుగు": "perugu",
    "చక్కెర": "chakkera",
    "పంచదార": "panchadaara",
    "షుగర్": "sugar",
    "బెల్లం": "bellam",
    "బియ్యం": "biyyam",
    "సోనా": "sona",
    "మసూరి": "masoori",
    "బాస్మతి": "basmati",
    "గోధుమ": "godhuma",
    "పిండి": "pindi",
    "ఆటా": "atta",
    "కందిపప్పు": "kandipappu",
    "పప్పు": "pappu",
    "పెసరపప్పు": "pesara pappu",
    "వంట": "vanta",
    "నూనె": "noone",
    "వేరుశనగ": "verusenaga",
    "సన్": "sun",
    "ఫ్లవర్": "flower",
    "ఉప్పు": "uppu",
    "కారం": "kaaram",
    "మిర్చి": "mirchi",
    "పసుపు": "pasupu",
    "టీ": "tea",
    "పొడి": "podi",
    "చాయ్": "chai",
}

_SPOKEN_NUM_MAP: dict[str, int] = {
    "ek": 1, "oka": 1, "okati": 1, "one": 1,
    "do": 2, "rendu": 2, "two": 2,
    "teen": 3, "moodu": 3, "three": 3,
    "chaar": 4, "char": 4, "naalugu": 4, "four": 4,
    "paanch": 5, "panch": 5, "aidhu": 5, "aidu": 5, "five": 5,
    "chhe": 6, "aaru": 6, "six": 6,
    "das": 10, "padi": 10, "ten": 10,
}


def _normalize_multilingual_text(text: str) -> str:
    """Translate Devanagari/Telugu grocery & number tokens into searchable ASCII tokens."""
    # Separate punctuation while keeping Unicode letters/combining marks intact
    cleaned = re.sub(r"[^\w\s\u0900-\u097F\u0C00-\u0C7F]", " ", text.lower())
    out_tokens: list[str] = []
    for tok in cleaned.split():
        mapped = _INDIC_PHRASE_MAP.get(tok)
        if mapped:
            out_tokens.extend(mapped.split())
        else:
            out_tokens.append(tok)
    return " ".join(out_tokens)


def _tokenize(text: str) -> list[str]:
    normalized = _normalize_multilingual_text(text)
    cleaned = re.sub(r"[^a-z0-9\s]", " ", normalized)
    return [tok for tok in cleaned.split() if tok and tok not in _STOPWORDS]


def _extract_pack_kg_or_l(item_name: str) -> float | None:
    m = re.search(r"(\d+(?:\.\d+)?)\s*(kg|kilo|l|litre|liter)\b", item_name.lower())
    if m:
        return float(m.group(1))
    return None


def _parse_items_spec(
    raw_spec: Any, catalog_by_sku: dict[str, dict[str, Any]]
) -> list[tuple[str, int]]:
    """Parse flat CSV string ('SKU-101:3, SKU-202:5') OR list/dict structures into [(sku_id, qty), ...]."""
    if not raw_spec:
        return []

    # Handle flat string like "SKU-101:3, SKU-202:5" or "3x SKU-101; 5x SKU-202" or JSON string
    if isinstance(raw_spec, str):
        s = raw_spec.strip()
        if not s:
            return []
        if s.startswith("[") or s.startswith("{"):
            try:
                return _parse_items_spec(json.loads(s), catalog_by_sku)
            except Exception:
                pass

        # Fast-path: find all SKU-NNN paired with quantities
        direct_pairs = re.findall(
            r"(SKU-\d+)\s*[:=x×*,-]?\s*(\d+)|(\d+)\s*[x×*]?\s*(SKU-\d+)",
            s,
            flags=re.IGNORECASE,
        )
        if direct_pairs:
            out: list[tuple[str, int]] = []
            for sku1, qty1, qty2, sku2 in direct_pairs:
                if sku1:
                    out.append((sku1.upper(), int(qty1)))
                elif sku2:
                    out.append((sku2.upper(), int(qty2)))
            return out

        parts = [p.strip() for p in re.split(r"[,;\n]+", s) if p.strip()]
        return _parse_items_spec(parts, catalog_by_sku)

    if isinstance(raw_spec, dict):
        if "sku_id" in raw_spec or "sku" in raw_spec or "item_name" in raw_spec:
            raw_spec = [raw_spec]
        else:
            raw_spec = [{"sku_id": k, "qty": v} for k, v in raw_spec.items()]

    parsed: list[tuple[str, int]] = []
    for entry in list(raw_spec):
        sku_candidate = ""
        qty_val = 1

        if hasattr(entry, "sku_id") and hasattr(entry, "qty"):
            sku_candidate = str(entry.sku_id)
            qty_val = int(entry.qty)
        elif isinstance(entry, dict):
            sku_candidate = str(
                entry.get("sku_id")
                or entry.get("sku")
                or entry.get("id")
                or entry.get("product_id")
                or entry.get("item")
                or entry.get("item_name")
                or ""
            ).strip()
            raw_qty = (
                entry.get("qty")
                if entry.get("qty") is not None
                else entry.get("quantity", entry.get("count", 1))
            )
            try:
                qty_val = int(float(raw_qty))
            except Exception:
                qty_val = 1
        elif isinstance(entry, str):
            seg = entry.strip()
            colon_m = re.match(r"^([^:]+):\s*(\d+)$", seg)
            sku_m = re.search(r"(SKU-\d+)", seg, flags=re.IGNORECASE)
            if colon_m:
                sku_candidate = colon_m.group(1).strip()
                qty_val = int(colon_m.group(2))
            elif sku_m:
                sku_candidate = sku_m.group(1).upper()
                rest = seg.replace(sku_m.group(0), " ")
                qm = re.search(r"(\d+)", rest)
                qty_val = int(qm.group(1)) if qm else 1
            else:
                norm_seg = _normalize_multilingual_text(seg)
                qm = re.search(
                    r"^(\d+)\s*(?:x|crate|crates|pack|packs|packet|packets|bag|bags|pouch|pouches|bucket|kilo|kg)?\s+(.+)$",
                    norm_seg,
                    flags=re.IGNORECASE,
                )
                if qm:
                    qty_val = int(qm.group(1))
                    sku_candidate = qm.group(2).strip()
                else:
                    parts = norm_seg.split()
                    if len(parts) >= 2 and parts[0] in _SPOKEN_NUM_MAP:
                        qty_val = _SPOKEN_NUM_MAP[parts[0]]
                        sku_candidate = " ".join(parts[1:])
                    else:
                        sku_candidate = norm_seg

        if not sku_candidate:
            continue

        upper_sku = sku_candidate.upper()
        embedded = re.search(r"(SKU-\d+)", upper_sku)
        if embedded and embedded.group(1) in catalog_by_sku:
            upper_sku = embedded.group(1)
        elif upper_sku not in catalog_by_sku:
            found = search_catalog(sku_candidate)
            if found["matches"]:
                in_stock = [m for m in found["matches"] if m["stock_qty"] >= max(1, qty_val)]
                chosen = in_stock[0] if in_stock else found["matches"][0]
                upper_sku = chosen["sku_id"].upper()

        parsed.append((upper_sku, qty_val))

    return parsed


def search_catalog(query: str) -> dict[str, Any]:
    """Search the distributor FMCG catalog using English, Hindi/Hinglish, or Telugu/Teluglish terms.

    Args:
        query: Spoken product name or code-switched phrase (e.g. 'toned milk', 'doodh',
            'paalu', '5 kilo cheeni', 'aidhu kilo chakkera', 'kandipappu', 'sunflower noone').

    Returns:
        Dictionary with matching catalog SKUs, unit prices, live stock quantities, and substitute IDs.
    """
    store = get_store()
    catalog = store.get_catalog()
    q_norm = _normalize_multilingual_text(query.strip().lower())
    q_tokens = _tokenize(query)

    scored: list[tuple[float, dict[str, Any]]] = []
    for item in catalog:
        haystack = f"{item['sku_id']} {item['item_name']} {item['aliases']} {item['unit']}".lower()
        alias_list = [a.strip().lower() for a in item["aliases"].split(",") if a.strip()]
        name_lower = item["item_name"].lower()

        score = 0.0
        if q_norm and (q_norm in name_lower or any(q_norm == a for a in alias_list)):
            score += 5.0
        elif q_norm and any(q_norm in a or a in q_norm for a in alias_list):
            score += 3.0

        hay_tokens = set(_tokenize(haystack))
        for tok in q_tokens:
            if tok in hay_tokens:
                score += 1.5
            else:
                best_ratio = max(
                    (difflib.SequenceMatcher(None, tok, ht).ratio() for ht in hay_tokens),
                    default=0.0,
                )
                if best_ratio >= 0.78:
                    score += best_ratio

        q_pack = _extract_pack_kg_or_l(q_norm)
        item_pack = _extract_pack_kg_or_l(name_lower)
        if q_pack is not None and item_pack is not None and q_pack == item_pack:
            score += 4.0

        if score > 0:
            scored.append((score, item))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    matches = [item for _, item in scored[:5]]

    return {
        "query": query,
        "match_count": len(matches),
        "matches": matches,
    }


def check_stock(sku_id: str, qty: int) -> dict[str, Any]:
    """Check live stock availability and unit price for a specific SKU, returning a substitute if out of stock.

    Args:
        sku_id: Exact catalog SKU identifier (e.g. 'SKU-101', 'SKU-201', 'SKU-202').
        qty: Requested quantity in the SKU's unit.

    Returns:
        Availability status, live stock, unit price, line subtotal, and substitute SKU details if short.
    """
    if qty <= 0:
        return {"error": "Quantity must be at least 1.", "sku_id": sku_id}

    store = get_store()
    catalog = store.get_catalog()
    by_sku = {c["sku_id"].upper(): c for c in catalog}

    norm = _parse_items_spec(f"{sku_id}:{qty}", by_sku)
    resolved_sku = norm[0][0] if norm else sku_id.strip().upper()
    item = by_sku.get(resolved_sku)
    if not item:
        return {"found": False, "sku_id": sku_id, "error": f"SKU '{sku_id}' not found in catalog."}

    available = item["stock_qty"] >= qty
    result: dict[str, Any] = {
        "found": True,
        "sku_id": item["sku_id"],
        "item_name": item["item_name"],
        "unit": item["unit"],
        "requested_qty": qty,
        "available_stock": item["stock_qty"],
        "available": available,
        "price_inr": item["price_inr"],
        "subtotal_inr": round(item["price_inr"] * qty, 2),
    }

    sub_id = item.get("substitute_sku_id", "").strip().upper()
    if not available and sub_id and sub_id in by_sku:
        sub_item = by_sku[sub_id]
        orig_size = _extract_pack_kg_or_l(item["item_name"])
        sub_size = _extract_pack_kg_or_l(sub_item["item_name"])
        if orig_size and sub_size and sub_size > 0:
            suggested_sub_qty = max(1, round((orig_size * qty) / sub_size))
        else:
            suggested_sub_qty = qty

        result["substitute"] = {
            "sku_id": sub_item["sku_id"],
            "item_name": sub_item["item_name"],
            "unit": sub_item["unit"],
            "price_inr": sub_item["price_inr"],
            "available_stock": sub_item["stock_qty"],
            "suggested_qty": suggested_sub_qty,
            "suggested_subtotal_inr": round(sub_item["price_inr"] * suggested_sub_qty, 2),
            "substitute_in_stock": sub_item["stock_qty"] >= suggested_sub_qty,
        }

    return result


def get_last_order(retailer_id: str) -> dict[str, Any]:
    """Fetch the most recent confirmed or substitute-approved order for a retailer to support smart reorders.

    Args:
        retailer_id: Retailer identifier (e.g. 'RET-001', 'RET-002').

    Returns:
        Most recent order details or a flag indicating no prior order history.
    """
    store = get_store()
    rid = retailer_id.strip().upper()
    orders = [
        o
        for o in store.get_orders()
        if str(o.get("retailer_id", "")).strip().upper() == rid
        and str(o.get("status", "")).upper() in {"CONFIRMED", "SUBSTITUTE_OK"}
    ]
    if not orders:
        return {"retailer_id": rid, "has_previous_order": False}

    latest = orders[-1]
    return {
        "retailer_id": rid,
        "has_previous_order": True,
        "last_order": latest,
    }


def sync_cart_preview(items_csv: str) -> dict[str, Any]:
    """Update the live on-screen Session Cart for the retailer whenever items are added, corrected, or substituted.

    Args:
        items_csv: Comma-separated SKU:quantity pairs for the entire active cart,
            for example 'SKU-101:3, SKU-202:5'.

    Returns:
        Validated draft cart lines and running INR total.
    """
    store = get_store()
    catalog = {c["sku_id"].upper(): c for c in store.get_catalog()}
    normalized = _parse_items_spec(items_csv, catalog)

    lines: list[dict[str, Any]] = []
    total_inr = 0.0

    for sku, qty in normalized:
        if sku in catalog and qty > 0:
            item = catalog[sku]
            subtotal = round(item["price_inr"] * qty, 2)
            total_inr += subtotal
            lines.append(
                {
                    "sku_id": sku,
                    "item_name": item["item_name"],
                    "unit": item["unit"],
                    "qty": qty,
                    "price_inr": item["price_inr"],
                    "subtotal_inr": subtotal,
                    "in_stock": item["stock_qty"] >= qty,
                }
            )

    return {
        "cart_items": lines,
        "item_count": len(lines),
        "total_inr": round(total_inr, 2),
    }


def create_order(
    retailer_id: str,
    items_csv: str,
    confirmed: bool,
    used_substitute: bool = False,
    language_tag: str = "Hi+En",
    transcript: str = "",
) -> dict[str, Any]:
    """Create and persist a confirmed wholesale order in Google Sheets after reading back items and total.

    IMPORTANT GUARDRAIL: Never pass confirmed=True until you have explicitly read back the itemized cart
    and total INR amount to the retailer and heard their clear verbal confirmation ('Haan confirm', 'Avunu confirm', 'Yes', 'Sahi hai').

    Args:
        retailer_id: Retailer identifier (e.g. 'RET-001', 'RET-002').
        items_csv: Comma-separated SKU:quantity pairs to order, e.g. 'SKU-101:3, SKU-202:5'.
        confirmed: Must be True ONLY after explicit verbal confirmation from the retailer.
        used_substitute: True if an out-of-stock substitute SKU was accepted during this order.
        language_tag: Language mix detected in the call ('Hi+En' or 'Te+En').
        transcript: Short summary of the voice conversation.

    Returns:
        Order confirmation payload with order_id and total_inr, or a guardrail block if confirmed is False.
    """
    if not confirmed:
        return {
            "created": False,
            "status": "CONFIRMATION_REQUIRED",
            "message": (
                "Order NOT saved yet. Read back all items, quantities, and total INR to the retailer "
                "and obtain explicit verbal confirmation before calling create_order with confirmed=True."
            ),
        }

    store = get_store()
    catalog = {c["sku_id"].upper(): c for c in store.get_catalog()}
    normalized = _parse_items_spec(items_csv, catalog)

    if not normalized:
        return {
            "created": False,
            "status": "EMPTY_CART",
            "message": "Provide items_csv formatted as 'SKU-101:3, SKU-202:5'.",
        }

    merged_qty: dict[str, int] = {}
    for sku, qty in normalized:
        if qty > 0:
            merged_qty[sku] = qty

    if not merged_qty:
        return {
            "created": False,
            "status": "EMPTY_CART",
            "message": "Provide items_csv formatted as 'SKU-101:3, SKU-202:5'.",
        }

    result = store.create_order_atomic(
        retailer_id=retailer_id,
        requested_qty=merged_qty,
        language_tag=language_tag,
        transcript=transcript,
    )
    if result.get("created") and result.get("order_id"):
        oid_key = str(result["order_id"]).strip().upper()
        _RECENT_ORDER_LINES[oid_key] = list(result.get("line_items", []))
        _RECENT_ORDERS[oid_key] = dict(result)
    return result


def send_email_receipt(order_id: str, retailer_email: str = "") -> dict[str, Any]:
    """Send an itemized HTML order confirmation receipt to the retailer via Gmail.

    Args:
        order_id: Confirmed order ID returned by create_order (e.g. 'ORD-1004').
        retailer_email: Optional override email address; if blank, looks up the retailer's profile email.

    Returns:
        Email dispatch status and recipient details.
    """
    store = get_store()
    oid = order_id.strip().upper()
    order = _RECENT_ORDERS.get(oid)
    if order is None:
        orders = [o for o in store.get_orders() if str(o.get("order_id", "")).strip().upper() == oid]
        if not orders:
            return {"sent": False, "error": f"Order '{oid}' not found."}
        order = orders[-1]
    rid = str(order.get("retailer_id", "")).strip().upper()
    retailers = {
        str(r.get("retailer_id", "")).strip().upper(): r for r in store.get_retailers()
    }
    profile = retailers.get(rid, {})

    curr_settings = get_settings()
    profile_email = str(profile.get("email", "")).strip()
    if profile_email == "demo.retailer@example.com":
        profile_email = ""

    target_email = (
        retailer_email.strip()
        or profile_email
        or curr_settings.gmail_user
        or "shaik.babu@gmail.com"
    )
    shop_name = str(profile.get("shop_name", rid))
    owner_name = str(profile.get("owner_name", shop_name))
    total_inr = float(order.get("total_inr", 0) or 0)

    html_body = render_receipt_html(
        order_id=oid,
        shop_name=shop_name,
        owner_name=owner_name,
        timestamp=str(order.get("timestamp", "")),
        line_items=_RECENT_ORDER_LINES.get(oid),
        items_summary=str(order.get("items_summary", "")),
        total_inr=total_inr,
    )
    subject = f"[KiranaKart] Order {oid} Confirmed — ₹{total_inr:,.0f} ({shop_name})"
    return dispatch_order_email(
        to_email=target_email,
        subject=subject,
        html_body=html_body,
        order_id=oid,
    )


def handoff_to_human(retailer_id: str, reason: str, transcript: str = "") -> dict[str, Any]:
    """Escalate the call to human distributor staff when confidence is low or policy disputes arise.

    Args:
        retailer_id: Retailer identifier (e.g. 'RET-001').
        reason: Concise explanation of why human intervention is needed.
        transcript: Conversation context captured before escalation.

    Returns:
        Logged handoff ticket ID and timestamp.
    """
    store = get_store()
    row = store.create_handoff_atomic(
        retailer_id=retailer_id,
        reason=reason,
        transcript=transcript,
    )
    return {
        "escalated": True,
        "handoff_id": row["handoff_id"],
        "timestamp": row["timestamp"],
        "retailer_id": row["retailer_id"],
        "reason": row["reason"],
        "message": "Logged to Handoff_Queue for immediate distributor desk callback.",
    }


ADK_TOOLS = [
    search_catalog,
    check_stock,
    get_last_order,
    sync_cart_preview,
    create_order,
    send_email_receipt,
    handoff_to_human,
]

TOOL_REGISTRY = {fn.__name__: fn for fn in ADK_TOOLS}
