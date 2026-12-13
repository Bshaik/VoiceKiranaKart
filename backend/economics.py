"""Unit economics, token cost modeling, and persistent call telemetry for KiranaKart Voice."""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any

from backend.config import LOCAL_RUNTIME_DB_DIR

# Transparent Indian wholesale distribution & Gemini Live unit-economics assumptions
BLENDED_INR_PER_1K_TOKENS = 0.25  # ~USD 0.003 / 1K blended native-audio + text tokens @ ₹85/USD
INFRA_COST_PER_CALL_INR = 0.15    # Cloud Run WebSocket compute share (Sheets & Gmail API = ₹0)
HUMAN_ORDER_COST_INR = 28.0       # Manual distributor telesales/billing desk cost per order
MANUAL_ORDER_MINUTES = 3.5        # Average manual phone + billing re-entry time per order
DEFAULT_EST_TOKENS_PER_ORDER = 8500  # Baseline ~4-turn call when live token count is unavailable
DEFAULT_FALLBACK_MARGIN_PCT = 0.09

# Fallback wholesale distributor purchase costs (INR) when live Google Sheet omits `cost_inr`
DEFAULT_SKU_WHOLESALE_COST: dict[str, float] = {
    "SKU-101": 595.0,
    "SKU-102": 705.0,
    "SKU-103": 368.0,
    "SKU-201": 219.0,
    "SKU-202": 44.0,
    "SKU-203": 54.0,
    "SKU-301": 1245.0,
    "SKU-302": 440.0,
    "SKU-303": 222.0,
    "SKU-304": 47.0,
    "SKU-401": 139.0,
    "SKU-402": 114.0,
    "SKU-501": 122.0,
    "SKU-502": 154.0,
    "SKU-601": 20.0,
    "SKU-602": 124.0,
    "SKU-603": 49.0,
    "SKU-701": 82.0,
}

_TELEMETRY_LOCK = threading.Lock()
_TELEMETRY_PATH = LOCAL_RUNTIME_DB_DIR / "order_telemetry.json"


def resolve_sku_cost_inr(sku_id: str, price_inr: float, raw_cost: Any = None) -> float:
    """Return explicit cost_inr if provided, else fallback wholesale cost or 9% margin estimate."""
    try:
        if raw_cost is not None and str(raw_cost).strip() != "":
            val = float(raw_cost)
            if val > 0:
                return round(val, 2)
    except Exception:
        pass
    sku = sku_id.strip().upper()
    if sku in DEFAULT_SKU_WHOLESALE_COST:
        return DEFAULT_SKU_WHOLESALE_COST[sku]
    return round(price_inr * (1.0 - DEFAULT_FALLBACK_MARGIN_PCT), 2)


def compute_ai_cost_inr(total_tokens: int | None) -> float:
    """Estimate end-to-end Gemini Live + Cloud Run cost (INR) for one voice order call."""
    tokens = total_tokens if (total_tokens and total_tokens > 0) else DEFAULT_EST_TOKENS_PER_ORDER
    token_cost = (tokens / 1000.0) * BLENDED_INR_PER_1K_TOKENS
    return round(token_cost + INFRA_COST_PER_CALL_INR, 2)


def parse_order_lines_from_summary(items_summary: str) -> list[tuple[str, int]]:
    """Extract (SKU-NNN, qty) pairs from persisted items_summary strings."""
    matches = re.findall(r"(\d+)\s*x\s+[^\[\]]+?\[(SKU-\d+)\]", items_summary or "", flags=re.IGNORECASE)
    return [(sku.upper(), int(qty)) for qty, sku in matches]


def compute_order_margin_and_recovery(
    items_summary: str,
    total_inr: float,
    catalog_by_sku: dict[str, dict[str, Any]],
    transcript: str = "",
    used_substitute_flag: bool | None = None,
) -> dict[str, Any]:
    """Compute gross wholesale margin and OOS substitute revenue recovered for an order."""
    parsed = parse_order_lines_from_summary(items_summary)
    gross_margin = 0.0
    sub_recovered = 0.0
    has_sub_sku = False

    if parsed:
        for sku, qty in parsed:
            item = catalog_by_sku.get(sku)
            if item:
                price = float(item.get("price_inr", 0) or 0)
                cost = resolve_sku_cost_inr(sku, price, item.get("cost_inr"))
                gross_margin += max(0.0, (price - cost) * qty)
                if sku == "SKU-202":
                    has_sub_sku = True
                    sub_recovered += price * qty
    else:
        gross_margin = total_inr * DEFAULT_FALLBACK_MARGIN_PCT

    transcript_mentions_sub = "substitute" in (transcript or "").lower()
    is_sub = bool(used_substitute_flag) if used_substitute_flag is not None else (has_sub_sku or transcript_mentions_sub)
    if not is_sub:
        sub_recovered = 0.0

    return {
        "gross_margin_inr": round(gross_margin, 2),
        "used_substitute": is_sub,
        "substitute_recovered_inr": round(sub_recovered, 2),
    }


def record_order_telemetry(
    order_id: str,
    total_tokens: int = 0,
    call_duration_sec: float = 0.0,
    first_audio_latency_ms: int | None = None,
    used_substitute: bool = False,
) -> dict[str, Any]:
    """Persist per-order voice AI telemetry sidecar without altering Google Sheet tab columns."""
    oid = order_id.strip().upper()
    ai_cost = compute_ai_cost_inr(total_tokens if total_tokens > 0 else None)
    entry = {
        "order_id": oid,
        "total_tokens": int(max(0, total_tokens)),
        "tokens_estimated": total_tokens <= 0,
        "call_duration_sec": round(max(0.0, call_duration_sec), 1),
        "ai_cost_inr": ai_cost,
        "human_cost_saved_inr": round(HUMAN_ORDER_COST_INR - ai_cost, 2),
        "first_audio_latency_ms": first_audio_latency_ms,
        "used_substitute": bool(used_substitute),
    }
    with _TELEMETRY_LOCK:
        _TELEMETRY_PATH.parent.mkdir(parents=True, exist_ok=True)
        data: dict[str, Any] = {}
        if _TELEMETRY_PATH.exists():
            try:
                data = json.loads(_TELEMETRY_PATH.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        data[oid] = entry
        _TELEMETRY_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return entry


def load_all_telemetry(path: Path | None = None) -> dict[str, dict[str, Any]]:
    target = path or _TELEMETRY_PATH
    with _TELEMETRY_LOCK:
        if not target.exists():
            return {}
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}


def enrich_orders_with_economics(
    orders: list[dict[str, Any]],
    catalog: list[dict[str, Any]],
    telemetry_map: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Enrich order rows with unit economics and compute aggregate distributor ROI KPIs."""
    by_sku = {str(c.get("sku_id", "")).upper(): c for c in catalog}
    tmap = telemetry_map if telemetry_map is not None else load_all_telemetry()

    enriched: list[dict[str, Any]] = []
    total_revenue = 0.0
    total_margin = 0.0
    total_ai_cost = 0.0
    total_sub_recovered = 0.0
    sub_orders_count = 0
    measured_orders = 0

    for ord_row in orders:
        oid = str(ord_row.get("order_id", "")).strip().upper()
        total_inr = float(ord_row.get("total_inr", 0) or 0)
        tel = tmap.get(oid, {})

        tokens = int(tel.get("total_tokens", 0) or 0)
        tokens_estimated = bool(tel.get("tokens_estimated", tokens <= 0))
        if not tokens_estimated and tokens > 0:
            measured_orders += 1

        ai_cost = float(tel.get("ai_cost_inr") or compute_ai_cost_inr(tokens if tokens > 0 else None))
        duration_sec = float(tel.get("call_duration_sec", 0) or 0)

        m_info = compute_order_margin_and_recovery(
            items_summary=str(ord_row.get("items_summary", "")),
            total_inr=total_inr,
            catalog_by_sku=by_sku,
            transcript=str(ord_row.get("transcript", "")),
            used_substitute_flag=tel.get("used_substitute"),
        )
        gross_margin = m_info["gross_margin_inr"]
        net_savings = round(HUMAN_ORDER_COST_INR - ai_cost, 2)
        net_contribution = round(gross_margin - ai_cost, 2)

        total_revenue += total_inr
        total_margin += gross_margin
        total_ai_cost += ai_cost
        if m_info["used_substitute"]:
            sub_orders_count += 1
            total_sub_recovered += m_info["substitute_recovered_inr"]

        enriched.append(
            {
                **ord_row,
                "economics": {
                    "gross_margin_inr": gross_margin,
                    "ai_cost_inr": ai_cost,
                    "human_baseline_inr": HUMAN_ORDER_COST_INR,
                    "net_ops_savings_inr": net_savings,
                    "net_contribution_inr": net_contribution,
                    "total_tokens": tokens if tokens > 0 else DEFAULT_EST_TOKENS_PER_ORDER,
                    "tokens_estimated": tokens_estimated,
                    "call_duration_sec": duration_sec,
                    "used_substitute": m_info["used_substitute"],
                    "substitute_recovered_inr": m_info["substitute_recovered_inr"],
                },
            }
        )

    n = len(orders)
    aov = round(total_revenue / n, 2) if n else 0.0
    avg_margin = round(total_margin / n, 2) if n else 0.0
    avg_ai_cost = round(total_ai_cost / n, 2) if n else compute_ai_cost_inr(None)
    avg_savings = round(HUMAN_ORDER_COST_INR - avg_ai_cost, 2)
    margin_pct = round((total_margin / total_revenue) * 100, 1) if total_revenue else 0.0
    ai_pct_gmv = round((total_ai_cost / total_revenue) * 100, 2) if total_revenue else 0.0
    total_ops_savings = round((HUMAN_ORDER_COST_INR * n) - total_ai_cost, 2)

    summary = {
        "order_count": n,
        "measured_token_orders": measured_orders,
        "avg_order_value_inr": aov,
        "total_gross_margin_inr": round(total_margin, 2),
        "avg_gross_margin_inr": avg_margin,
        "gross_margin_pct": margin_pct,
        "avg_ai_cost_per_order_inr": avg_ai_cost,
        "total_ai_cost_inr": round(total_ai_cost, 2),
        "ai_cost_pct_of_gmv": ai_pct_gmv,
        "human_cost_per_order_inr": HUMAN_ORDER_COST_INR,
        "net_ops_savings_per_order_inr": avg_savings,
        "total_ops_savings_inr": total_ops_savings,
        "net_contribution_per_order_inr": round(avg_margin - avg_ai_cost, 2),
        "oos_substitute_orders": sub_orders_count,
        "oos_revenue_recovered_inr": round(total_sub_recovered, 2),
        # Scale projection: 100 kirana shops x 15 reorders/month = 1,500 orders/month
        "projected_monthly_savings_100_shops_inr": round(avg_savings * 100 * 15, 0),
        "assumptions": {
            "blended_inr_per_1k_tokens": BLENDED_INR_PER_1K_TOKENS,
            "infra_cost_per_call_inr": INFRA_COST_PER_CALL_INR,
            "human_telesales_cost_inr": HUMAN_ORDER_COST_INR,
            "manual_order_minutes": MANUAL_ORDER_MINUTES,
        },
    }
    return enriched, summary
