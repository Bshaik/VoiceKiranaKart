"""Multi-threaded concurrency & atomic lock verification for KiranaKart Voice.

Proves zero inventory overselling, stale-cache bypass, and collision-proof
order_id / handoff_id generation across both LocalCSVStore and GoogleSheetsStore.

Usage:
  .venv/bin/python -m tests.test_concurrent_orders
"""
from __future__ import annotations

import threading
import time
from typing import Any

import backend.sheets_db as sdb
from backend.sheets_db import TAB_SCHEMAS, GoogleSheetsStore, LocalCSVStore
from backend.tools import check_stock, create_order, handoff_to_human


class _FakeWorksheet:
    """In-memory Google Sheet tab with artificial network latency to expose race conditions."""

    def __init__(self, headers: list[str], rows: list[list[Any]]) -> None:
        self.headers = list(headers)
        self.rows = [list(r) for r in rows]

    def get_all_values(self) -> list[list[Any]]:
        time.sleep(0.015)
        return [list(self.headers)] + [list(r) for r in self.rows]

    def get_all_records(self) -> list[dict[str, Any]]:
        time.sleep(0.015)
        out: list[dict[str, Any]] = []
        for r in self.rows:
            out.append({h: (r[i] if i < len(r) else "") for i, h in enumerate(self.headers)})
        return out

    def update_cell(self, row_num: int, col_num: int, value: Any) -> None:
        time.sleep(0.015)
        idx = row_num - 2
        while len(self.rows[idx]) < col_num:
            self.rows[idx].append("")
        self.rows[idx][col_num - 1] = value

    def append_row(self, values: list[Any], value_input_option: str = "USER_ENTERED") -> None:
        time.sleep(0.015)
        self.rows.append(list(values))


def _run_barrier_orders(
    threads_count: int, retailer_prefix: str, items_csv: str
) -> list[dict[str, Any]]:
    barrier = threading.Barrier(threads_count)
    results: list[dict[str, Any]] = [{} for _ in range(threads_count)]

    def worker(idx: int) -> None:
        barrier.wait()
        results[idx] = create_order(
            retailer_id=f"{retailer_prefix}{idx + 1}",
            items_csv=items_csv,
            confirmed=True,
            language_tag="Hi+En",
            transcript=f"Concurrent caller #{idx + 1}",
        )

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(threads_count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def test_local_csv_concurrent_last_units_race() -> None:
    store = LocalCSVStore()
    store.reset_from_seed()
    sdb._STORE_SINGLETON = store

    # Seed SKU-101 has 45 crates. 5 threads simultaneously request 20 crates each -> max 2 succeed (5 left).
    results = _run_barrier_orders(5, "RET-00", "SKU-101:20")
    created = [r for r in results if r.get("created")]
    rejected = [r for r in results if not r.get("created")]

    assert len(created) == 2, f"Expected 2 created orders, got {len(created)}: {results}"
    assert len(rejected) == 3, f"Expected 3 rejected orders, got {len(rejected)}: {results}"
    assert all(r["status"] == "INSUFFICIENT_STOCK" for r in rejected), rejected
    assert all(r["available_stock"] == 5 for r in rejected), rejected
    assert all(r["lock_status"] == "ACQUIRED_ATOMIC" for r in created), created

    order_ids = [r["order_id"] for r in created]
    assert len(set(order_ids)) == 2, f"Duplicate order_ids detected: {order_ids}"

    remaining = check_stock("SKU-101", 1)["available_stock"]
    assert remaining == 5, f"Expected 5 crates remaining, got {remaining}"
    print(f"[PASS] LocalCSV 5-thread race (45 crates, 5x20 req): 2 confirmed {order_ids}, 3 blocked, 5 left")


def test_local_csv_exact_boundary_ten_threads() -> None:
    store = LocalCSVStore()
    store.reset_from_seed()
    sdb._STORE_SINGLETON = store

    # Seed SKU-103 has 22 buckets. 10 threads simultaneously request 5 each -> 4 succeed (2 left), 6 blocked.
    before_orders = len(store.get_orders())
    results = _run_barrier_orders(10, "RET-1", "SKU-103:5")
    created = [r for r in results if r.get("created")]
    rejected = [r for r in results if not r.get("created")]

    assert len(created) == 4, f"Expected 4 created, got {len(created)}: {results}"
    assert len(rejected) == 6, f"Expected 6 rejected, got {len(rejected)}: {results}"
    assert all(r["status"] == "INSUFFICIENT_STOCK" and r["available_stock"] == 2 for r in rejected), rejected

    order_ids = [r["order_id"] for r in created]
    assert len(set(order_ids)) == 4, f"Duplicate order_ids: {order_ids}"
    assert len(store.get_orders()) == before_orders + 4
    assert check_stock("SKU-103", 1)["available_stock"] == 2
    print(f"[PASS] LocalCSV 10-thread boundary race (22 buckets, 10x5 req): 4 confirmed {order_ids}, 6 blocked, 2 left")


def test_google_sheets_store_bypasses_stale_cache_and_serializes() -> None:
    local = LocalCSVStore()
    local.reset_from_seed()

    cat_rows = [
        [c.get(h, "") for h in TAB_SCHEMAS["Catalogue_Stock"]]
        for c in local._read_tab("Catalogue_Stock")
    ]
    ord_rows = [
        [o.get(h, "") for h in TAB_SCHEMAS["Orders"]]
        for o in local._read_tab("Orders")
    ]
    ho_rows = [
        [hrow.get(h, "") for h in TAB_SCHEMAS["Handoff_Queue"]]
        for hrow in local._read_tab("Handoff_Queue")
    ]

    ws_cat = _FakeWorksheet(TAB_SCHEMAS["Catalogue_Stock"], cat_rows)
    ws_ord = _FakeWorksheet(TAB_SCHEMAS["Orders"], ord_rows)
    ws_ho = _FakeWorksheet(TAB_SCHEMAS["Handoff_Queue"], ho_rows)

    gs = object.__new__(GoogleSheetsStore)
    gs.sheet_id = "fake-sheet"
    gs._lock = threading.Lock()
    gs._tx_lock = threading.RLock()
    gs._ws_cache = {
        "Catalogue_Stock": ws_cat,
        "Orders": ws_ord,
        "Handoff_Queue": ws_ho,
    }
    gs._data_cache = {}
    sdb._STORE_SINGLETON = gs

    # Warm the 15s TTL cache so it holds stale stock (SKU-101 = 45)
    warmed = {c["sku_id"]: c["stock_qty"] for c in gs.get_catalog()}
    assert warmed["SKU-101"] == 45

    # Another process reduces live sheet stock of SKU-101 to 5 inside the 15s cache window!
    qty_col = TAB_SCHEMAS["Catalogue_Stock"].index("stock_qty")
    for row in ws_cat.rows:
        if row[0] == "SKU-101":
            row[qty_col] = 5

    # 4 concurrent callers order 3 crates each: stale cache says 45, live sheet says 5 -> only 1 can succeed!
    results = _run_barrier_orders(4, "RET-00", "SKU-101:3")
    created = [r for r in results if r.get("created")]
    rejected = [r for r in results if not r.get("created")]

    assert len(created) == 1, f"Expected 1 created, got {len(created)}: {results}"
    assert len(rejected) == 3, f"Expected 3 rejected, got {len(rejected)}: {results}"
    assert all(r["status"] == "INSUFFICIENT_STOCK" for r in rejected), rejected
    assert all(r["available_stock"] == 2 for r in rejected), rejected
    assert all(r["substitute_sku_id"] == "SKU-102" for r in rejected), rejected

    # Live sheet stock must be 2 (5 - 3), never negative or stale 42
    sku_101_live = next(r[qty_col] for r in ws_cat.rows if r[0] == "SKU-101")
    assert int(sku_101_live) == 2, f"Expected live sheet stock=2, got {sku_101_live}"
    print(f"[PASS] GoogleSheetsStore stale-cache bypass + 4-thread race: 1 confirmed {created[0]['order_id']}, 3 blocked (sub=SKU-102), 2 left")


def test_concurrent_handoff_ids_unique() -> None:
    store = LocalCSVStore()
    store.reset_from_seed()
    sdb._STORE_SINGLETON = store

    barrier = threading.Barrier(6)
    results: list[dict[str, Any]] = [{} for _ in range(6)]

    def worker(idx: int) -> None:
        barrier.wait()
        results[idx] = handoff_to_human(
            retailer_id=f"RET-00{(idx % 4) + 1}",
            reason=f"Concurrent noise escalation #{idx + 1}",
            transcript="Horn noise",
        )

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    ho_ids = [r["handoff_id"] for r in results]
    assert len(set(ho_ids)) == 6, f"Duplicate handoff IDs: {ho_ids}"
    store.reset_from_seed()
    print(f"[PASS] 6-thread concurrent handoffs produced unique IDs: {ho_ids}")


def run_all() -> None:
    print("=== Verifying Concurrent Order Locks ===")
    test_local_csv_concurrent_last_units_race()
    test_local_csv_exact_boundary_ten_threads()
    test_google_sheets_store_bypasses_stale_cache_and_serializes()
    test_concurrent_handoff_ids_unique()
    print("=== ALL CONCURRENCY LOCK TESTS PASSED ===")


if __name__ == "__main__":
    run_all()
