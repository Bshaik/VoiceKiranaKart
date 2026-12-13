"""Unit economics & /api/dashboard verification for KiranaKart Voice.

Usage:
  .venv/bin/python -m tests.test_unit_economics
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

import backend.economics as econ
import backend.sheets_db as sdb
from backend.main import app
from backend.sheets_db import LocalCSVStore


def run_tests() -> None:
    store = LocalCSVStore()
    store.reset_from_seed()
    sdb._STORE_SINGLETON = store

    # Use isolated temp telemetry path so existing runtime telemetry stays untouched
    with tempfile.TemporaryDirectory() as tmpdir:
        orig_path = econ._TELEMETRY_PATH
        econ._TELEMETRY_PATH = Path(tmpdir) / "order_telemetry.json"
        try:
            tel = econ.record_order_telemetry(
                order_id="ORD-1002",
                total_tokens=9200,
                call_duration_sec=74.5,
                first_audio_latency_ms=1850,
                used_substitute=True,
            )
            assert tel["ai_cost_inr"] == 2.45, tel  # (9.2 * 0.25) + 0.15 = 2.45
            assert tel["human_cost_saved_inr"] == 25.55, tel

            client = TestClient(app)
            resp = client.get("/api/dashboard")
            assert resp.status_code == 200, resp.text
            data = resp.json()
            ue = data["unit_economics"]

            assert ue["order_count"] == 3, ue
            assert ue["measured_token_orders"] == 1, ue
            assert ue["avg_order_value_inr"] > 1900, ue
            assert ue["total_gross_margin_inr"] > 400, ue
            assert ue["avg_ai_cost_per_order_inr"] < 3.0, ue
            assert ue["net_ops_savings_per_order_inr"] > 25.0, ue
            assert ue["oos_substitute_orders"] == 1, ue
            assert ue["oos_revenue_recovered_inr"] == 240.0, ue  # 5 * ₹48 for SKU-202 in ORD-1002
            assert ue["projected_monthly_savings_100_shops_inr"] > 35000, ue

            print(
                f"[PASS] /api/dashboard unit_economics: AOV=₹{ue['avg_order_value_inr']}, "
                f"Margin={ue['gross_margin_pct']}% (₹{ue['avg_gross_margin_inr']}/ord), "
                f"AI Cost=₹{ue['avg_ai_cost_per_order_inr']}/ord ({ue['ai_cost_pct_of_gmv']}% GMV), "
                f"Net Savings=₹{ue['net_ops_savings_per_order_inr']}/ord, "
                f"OOS Recovered=₹{ue['oos_revenue_recovered_inr']}"
            )
        finally:
            econ._TELEMETRY_PATH = orig_path


if __name__ == "__main__":
    run_tests()
