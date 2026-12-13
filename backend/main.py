from __future__ import annotations

import re
from pathlib import Path
from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.config import ROOT_DIR, get_settings
from backend.economics import enrich_orders_with_economics
from backend.sheets_db import get_store
from backend.voice_gateway import handle_order_voice_ws

settings = get_settings()

app = FastAPI(
    title="KiranaKart Voice API",
    version="0.2.0",
    description="Real-time code-switched voice ordering backend (Gemini Live + ADK + Google Sheets + Gmail).",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin, "http://localhost:5173", "http://127.0.0.1:5173"],
    allow_origin_regex=r"https://.*\.run\.app",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _extract_lang_tag(transcript: str) -> str:
    m = re.match(r"^\[([^\]]+)\]", transcript.strip())
    return m.group(1) if m else "Hi+En"


@app.get("/api/health")
def health() -> dict[str, object]:
    curr = get_settings()
    store = get_store()
    return {
        "ok": True,
        "storage_mode": store.mode,
        "live_sheets_configured": curr.has_live_sheets,
        "live_gmail_configured": curr.has_live_gmail,
        "credentials_file_present": curr.credentials_path.exists(),
        "gemini_live_model": curr.gemini_live_model,
    }


@app.get("/api/retailers")
def list_retailers() -> dict[str, object]:
    store = get_store()
    return {"retailers": store.get_retailers()}


@app.get("/api/catalog")
def list_catalog() -> dict[str, object]:
    store = get_store()
    catalog = store.get_catalog()
    out_of_stock = [c for c in catalog if c["stock_qty"] <= 0]
    return {
        "catalog": catalog,
        "total_skus": len(catalog),
        "out_of_stock_count": len(out_of_stock),
    }


@app.get("/api/dashboard")
def dashboard_snapshot() -> dict[str, object]:
    store = get_store()
    retailers = {r["retailer_id"]: r for r in store.get_retailers()}
    orders = store.get_orders()
    handoffs = store.get_handoffs()
    catalog = store.get_catalog()

    automated_count = len(orders)
    handoff_count = len(handoffs)
    total_interactions = automated_count + handoff_count
    automation_pct = (
        round((automated_count / total_interactions) * 100, 1) if total_interactions else 100.0
    )
    total_revenue_inr = round(sum(float(o.get("total_inr", 0) or 0) for o in orders), 2)

    orders_with_econ, unit_economics = enrich_orders_with_economics(orders, catalog)

    enriched_orders = []
    for o in reversed(orders_with_econ):
        rid = str(o.get("retailer_id", ""))
        shop = retailers.get(rid, {}).get("shop_name", rid)
        transcript = str(o.get("transcript", ""))
        enriched_orders.append(
            {
                **o,
                "shop_name": shop,
                "language_tag": _extract_lang_tag(transcript),
            }
        )

    enriched_handoffs = []
    for h in reversed(handoffs):
        rid = str(h.get("retailer_id", ""))
        shop = retailers.get(rid, {}).get("shop_name", rid)
        transcript = str(h.get("transcript", ""))
        enriched_handoffs.append(
            {
                **h,
                "shop_name": shop,
                "language_tag": _extract_lang_tag(transcript),
            }
        )

    return {
        "storage_mode": store.mode,
        "kpis": {
            "orders_today": total_interactions,
            "fully_automated": automated_count,
            "automation_rate_pct": automation_pct,
            "handoffs_pending": handoff_count,
            "total_revenue_inr": total_revenue_inr,
        },
        "unit_economics": unit_economics,
        "orders": enriched_orders,
        "handoffs": enriched_handoffs,
        "out_of_stock_skus": [c for c in catalog if c["stock_qty"] <= 0],
    }


@app.post("/api/reset-demo-stock")
def reset_demo_stock() -> dict[str, object]:
    store = get_store()
    store.reset_catalog_stock_only()
    return {
        "reset": True,
        "storage_mode": store.mode,
        "message": "Catalogue_Stock restored (SKU-201 5kg Sugar reset to 0 stock for substitution demo).",
    }


@app.websocket("/ws/order/{retailer_id}")
async def ws_order_endpoint(websocket: WebSocket, retailer_id: str) -> None:
    await handle_order_voice_ws(websocket, retailer_id)


# Single-container production static serving (Cloud Run Phase 4 ready)
FRONTEND_DIST: Path = ROOT_DIR / "frontend" / "dist"
if (FRONTEND_DIST / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST / "assets")), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str) -> FileResponse:
        candidate = FRONTEND_DIST / full_path
        if full_path and candidate.is_file():
            return FileResponse(str(candidate))
        return FileResponse(str(FRONTEND_DIST / "index.html"))
