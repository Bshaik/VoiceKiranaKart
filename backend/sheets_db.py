from __future__ import annotations

import csv
import fcntl
import re
import shutil
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Iterator

from backend.config import LOCAL_RUNTIME_DB_DIR, SEED_DATA_DIR, get_settings
from backend.economics import resolve_sku_cost_inr

IST = timezone(timedelta(hours=5, minutes=30))

TAB_SCHEMAS: dict[str, list[str]] = {
    "Catalogue_Stock": [
        "sku_id",
        "item_name",
        "aliases",
        "unit",
        "price_inr",
        "stock_qty",
        "substitute_sku_id",
    ],
    "Retailers": [
        "retailer_id",
        "shop_name",
        "owner_name",
        "email",
        "preferred_lang",
    ],
    "Orders": [
        "order_id",
        "timestamp",
        "retailer_id",
        "items_summary",
        "total_inr",
        "status",
        "transcript",
    ],
    "Handoff_Queue": [
        "handoff_id",
        "timestamp",
        "retailer_id",
        "reason",
        "transcript",
    ],
}


def now_ist_iso() -> str:
    return datetime.now(IST).isoformat(timespec="seconds")


def _next_prefixed_id(rows: list[dict[str, Any]], key: str, prefix: str, floor: int) -> str:
    """Generate a collision-proof monotonic ID (max existing numeric suffix + 1)."""
    max_num = floor - 1
    pattern = re.compile(rf"^{re.escape(prefix)}-(\d+)$", re.IGNORECASE)
    for r in rows:
        m = pattern.match(str(r.get(key, "")).strip())
        if m:
            max_num = max(max_num, int(m.group(1)))
    return f"{prefix}-{max_num + 1}"


def _validate_and_build_order(
    by_sku: dict[str, dict[str, Any]],
    requested_qty: dict[str, int],
    retailer_id: str,
    existing_orders: list[dict[str, Any]],
    language_tag: str,
    transcript: str,
    storage_mode: str,
    lock_wait_ms: float,
) -> tuple[dict[str, Any] | None, dict[str, int], dict[str, Any], dict[str, Any]]:
    """Validate fresh stock without overselling and build atomic order payloads."""
    validated_lines: list[dict[str, Any]] = []
    deductions: dict[str, int] = {}
    total_inr = 0.0
    total_margin_inr = 0.0

    for sku, qty in requested_qty.items():
        if sku not in by_sku:
            return (
                {
                    "created": False,
                    "status": "INVALID_SKU",
                    "message": f"Unknown SKU '{sku}'. Valid SKUs look like SKU-101, SKU-202.",
                },
                {},
                {},
                {},
            )
        item = by_sku[sku]
        if item["stock_qty"] < qty:
            sub_id = item.get("substitute_sku_id", "").strip().upper()
            sub_item = by_sku.get(sub_id) if sub_id else None
            return (
                {
                    "created": False,
                    "status": "INSUFFICIENT_STOCK",
                    "sku_id": sku,
                    "available_stock": item["stock_qty"],
                    "requested_qty": qty,
                    "substitute_sku_id": sub_id,
                    "substitute_available_stock": sub_item["stock_qty"] if sub_item else None,
                    "lock_wait_ms": lock_wait_ms,
                    "message": (
                        f"{item['item_name']} ({sku}) only has {item['stock_qty']} in stock. "
                        f"Use substitute {sub_id} instead."
                    ),
                },
                {},
                {},
                {},
            )
        subtotal = round(item["price_inr"] * qty, 2)
        line_margin = round(max(0.0, item["price_inr"] - item.get("cost_inr", item["price_inr"])) * qty, 2)
        total_inr += subtotal
        total_margin_inr += line_margin
        deductions[sku] = qty
        validated_lines.append(
            {
                "sku_id": sku,
                "item_name": item["item_name"],
                "unit": item["unit"],
                "qty": qty,
                "price_inr": item["price_inr"],
                "cost_inr": item.get("cost_inr", item["price_inr"]),
                "margin_inr": line_margin,
                "subtotal_inr": subtotal,
            }
        )

    order_id = _next_prefixed_id(existing_orders, "order_id", "ORD", 1001)
    timestamp = now_ist_iso()
    items_summary = ", ".join(
        f"{line['qty']}x {line['item_name']} [{line['sku_id']}]" for line in validated_lines
    )
    tagged_transcript = (
        transcript if transcript.startswith("[") else f"[{language_tag}] {transcript}".strip()
    )
    rid = retailer_id.strip().upper()
    total_rounded = round(total_inr, 2)

    order_row = {
        "order_id": order_id,
        "timestamp": timestamp,
        "retailer_id": rid,
        "items_summary": items_summary,
        "total_inr": total_rounded,
        "status": "CONFIRMED",
        "transcript": tagged_transcript,
    }
    response = {
        "created": True,
        "order_id": order_id,
        "timestamp": timestamp,
        "retailer_id": rid,
        "status": "CONFIRMED",
        "line_items": validated_lines,
        "items_summary": items_summary,
        "total_inr": total_rounded,
        "gross_margin_inr": round(total_margin_inr, 2),
        "storage_mode": storage_mode,
        "lock_status": "ACQUIRED_ATOMIC",
        "lock_wait_ms": lock_wait_ms,
    }
    return None, deductions, order_row, response


def _normalize_catalog_row(row: dict[str, Any]) -> dict[str, Any]:
    sku_id = str(row.get("sku_id", "")).strip()
    price_inr = float(row.get("price_inr", 0) or 0)
    cost_inr = resolve_sku_cost_inr(sku_id, price_inr, row.get("cost_inr"))
    return {
        "sku_id": sku_id,
        "item_name": str(row.get("item_name", "")).strip(),
        "aliases": str(row.get("aliases", "")).strip(),
        "unit": str(row.get("unit", "")).strip(),
        "price_inr": price_inr,
        "cost_inr": cost_inr,
        "margin_inr": round(max(0.0, price_inr - cost_inr), 2),
        "stock_qty": int(float(row.get("stock_qty", 0) or 0)),
        "substitute_sku_id": str(row.get("substitute_sku_id", "")).strip(),
    }


class LocalCSVStore:
    """Zero-config local CSV mirror of KiranaKart_Master_DB for instant local dev & tests."""

    mode = "local_csv"

    def __init__(self, runtime_dir: Path = LOCAL_RUNTIME_DB_DIR) -> None:
        self.runtime_dir = runtime_dir
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._lock_file = self.runtime_dir / ".store.lock"
        self._ensure_seeded()

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """Thread + multi-process advisory file lock for atomic CSV read-modify-write."""
        with self._lock:
            with self._lock_file.open("a+", encoding="utf-8") as lf:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    def _ensure_seeded(self) -> None:
        with self._locked():
            for tab in TAB_SCHEMAS:
                dst = self.runtime_dir / f"{tab}.csv"
                src = SEED_DATA_DIR / f"{tab}.csv"
                if not dst.exists() and src.exists():
                    shutil.copy2(src, dst)

    def reset_from_seed(self) -> None:
        with self._locked():
            for tab in TAB_SCHEMAS:
                src = SEED_DATA_DIR / f"{tab}.csv"
                dst = self.runtime_dir / f"{tab}.csv"
                if src.exists():
                    shutil.copy2(src, dst)

    def reset_catalog_stock_only(self) -> None:
        with self._locked():
            src = SEED_DATA_DIR / "Catalogue_Stock.csv"
            dst = self.runtime_dir / "Catalogue_Stock.csv"
            if src.exists():
                shutil.copy2(src, dst)

    def _read_tab(self, tab: str) -> list[dict[str, str]]:
        path = self.runtime_dir / f"{tab}.csv"
        if not path.exists():
            return []
        with path.open("r", encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))

    def _write_tab(self, tab: str, rows: list[dict[str, Any]]) -> None:
        path = self.runtime_dir / f"{tab}.csv"
        headers = TAB_SCHEMAS[tab]
        with path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=headers)
            writer.writeheader()
            for r in rows:
                writer.writerow({h: r.get(h, "") for h in headers})

    def get_catalog(self) -> list[dict[str, Any]]:
        with self._locked():
            return [_normalize_catalog_row(r) for r in self._read_tab("Catalogue_Stock")]

    def get_retailers(self) -> list[dict[str, str]]:
        with self._locked():
            return self._read_tab("Retailers")

    def get_orders(self) -> list[dict[str, Any]]:
        with self._locked():
            rows = self._read_tab("Orders")
            for r in rows:
                r["total_inr"] = float(r.get("total_inr", 0) or 0)
            return rows

    def get_handoffs(self) -> list[dict[str, str]]:
        with self._locked():
            return self._read_tab("Handoff_Queue")

    def deduct_stock(self, deductions: dict[str, int]) -> None:
        with self._locked():
            rows = self._read_tab("Catalogue_Stock")
            for r in rows:
                sku = r["sku_id"].strip().upper()
                if sku in deductions:
                    current = int(float(r.get("stock_qty", 0) or 0))
                    r["stock_qty"] = str(max(0, current - deductions[sku]))
            self._write_tab("Catalogue_Stock", rows)

    def append_order(self, order_row: dict[str, Any]) -> None:
        with self._locked():
            rows = self._read_tab("Orders")
            rows.append({h: str(order_row.get(h, "")) for h in TAB_SCHEMAS["Orders"]})
            self._write_tab("Orders", rows)

    def append_handoff(self, handoff_row: dict[str, Any]) -> None:
        with self._locked():
            rows = self._read_tab("Handoff_Queue")
            rows.append({h: str(handoff_row.get(h, "")) for h in TAB_SCHEMAS["Handoff_Queue"]})
            self._write_tab("Handoff_Queue", rows)

    def create_order_atomic(
        self,
        retailer_id: str,
        requested_qty: dict[str, int],
        language_tag: str,
        transcript: str,
    ) -> dict[str, Any]:
        """Atomically validate fresh stock, deduct inventory, generate unique order_id, and save order."""
        wait_start = time.monotonic()
        with self._locked():
            lock_wait_ms = round((time.monotonic() - wait_start) * 1000, 2)
            raw_catalog = self._read_tab("Catalogue_Stock")
            by_sku = {r["sku_id"].strip().upper(): _normalize_catalog_row(r) for r in raw_catalog}
            existing_orders = self._read_tab("Orders")

            err, deductions, order_row, response = _validate_and_build_order(
                by_sku=by_sku,
                requested_qty=requested_qty,
                retailer_id=retailer_id,
                existing_orders=existing_orders,
                language_tag=language_tag,
                transcript=transcript,
                storage_mode=self.mode,
                lock_wait_ms=lock_wait_ms,
            )
            if err is not None:
                return err

            for r in raw_catalog:
                sku = r["sku_id"].strip().upper()
                if sku in deductions:
                    current = int(float(r.get("stock_qty", 0) or 0))
                    r["stock_qty"] = str(current - deductions[sku])
            self._write_tab("Catalogue_Stock", raw_catalog)

            existing_orders.append({h: str(order_row.get(h, "")) for h in TAB_SCHEMAS["Orders"]})
            self._write_tab("Orders", existing_orders)
            return response

    def create_handoff_atomic(
        self, retailer_id: str, reason: str, transcript: str
    ) -> dict[str, Any]:
        with self._locked():
            existing = self._read_tab("Handoff_Queue")
            handoff_id = _next_prefixed_id(existing, "handoff_id", "HO", 501)
            timestamp = now_ist_iso()
            row = {
                "handoff_id": handoff_id,
                "timestamp": timestamp,
                "retailer_id": retailer_id.strip().upper(),
                "reason": reason.strip(),
                "transcript": transcript.strip(),
            }
            existing.append({h: str(row.get(h, "")) for h in TAB_SCHEMAS["Handoff_Queue"]})
            self._write_tab("Handoff_Queue", existing)
            return row


class GoogleSheetsStore:
    """Live Google Sheets store with cached worksheet handles + TTL read cache to prevent 429 quota spikes."""

    mode = "google_sheets"

    def __init__(self, sheet_id: str, credentials_path: Path) -> None:
        import google.auth
        import gspread

        self.sheet_id = sheet_id
        if credentials_path.exists():
            self.client = gspread.service_account(filename=str(credentials_path))
        else:
            creds, _ = google.auth.default(
                scopes=[
                    "https://www.googleapis.com/auth/spreadsheets",
                    "https://www.googleapis.com/auth/drive",
                ]
            )
            self.client = gspread.authorize(creds)
        self.spreadsheet = self.client.open_by_key(sheet_id)
        self._lock = threading.Lock()
        self._tx_lock = threading.RLock()
        self._ws_cache: dict[str, Any] = {}
        self._data_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    def _ws(self, tab: str):
        if tab not in self._ws_cache:
            self._ws_cache[tab] = self.spreadsheet.worksheet(tab)
        return self._ws_cache[tab]

    def _read_cached(self, tab: str, ttl_sec: float) -> list[dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            cached = self._data_cache.get(tab)
            if cached and (now - cached[0]) < ttl_sec:
                return [dict(r) for r in cached[1]]

        try:
            records = self._ws(tab).get_all_records()
            with self._lock:
                self._data_cache[tab] = (time.monotonic(), records)
            return [dict(r) for r in records]
        except Exception:
            # If transient 429 occurs, serve stale cache if available rather than crashing
            with self._lock:
                if tab in self._data_cache:
                    return [dict(r) for r in self._data_cache[tab][1]]
            raise

    def _invalidate(self, *tabs: str) -> None:
        with self._lock:
            for t in tabs:
                self._data_cache.pop(t, None)

    def get_catalog(self) -> list[dict[str, Any]]:
        records = self._read_cached("Catalogue_Stock", ttl_sec=15.0)
        return [_normalize_catalog_row(r) for r in records]

    def get_retailers(self) -> list[dict[str, str]]:
        records = self._read_cached("Retailers", ttl_sec=30.0)
        return [{k: str(v) for k, v in r.items()} for r in records]

    def get_orders(self) -> list[dict[str, Any]]:
        rows = self._read_cached("Orders", ttl_sec=8.0)
        for r in rows:
            r["total_inr"] = float(r.get("total_inr", 0) or 0)
        return rows

    def get_handoffs(self) -> list[dict[str, str]]:
        records = self._read_cached("Handoff_Queue", ttl_sec=8.0)
        return [{k: str(v) for k, v in r.items()} for r in records]

    def deduct_stock(self, deductions: dict[str, int]) -> None:
        with self._tx_lock:
            ws = self._ws("Catalogue_Stock")
            all_values = ws.get_all_values()
            if not all_values:
                return
            headers = all_values[0]
            sku_idx = headers.index("sku_id")
            qty_idx = headers.index("stock_qty")
            for row_num, row in enumerate(all_values[1:], start=2):
                sku = row[sku_idx].strip().upper() if len(row) > sku_idx else ""
                if sku in deductions:
                    current = int(float(row[qty_idx] or 0)) if len(row) > qty_idx else 0
                    new_qty = max(0, current - deductions[sku])
                    ws.update_cell(row_num, qty_idx + 1, new_qty)
            self._invalidate("Catalogue_Stock")

    def append_order(self, order_row: dict[str, Any]) -> None:
        with self._tx_lock:
            ws = self._ws("Orders")
            values = [order_row.get(h, "") for h in TAB_SCHEMAS["Orders"]]
            ws.append_row(values, value_input_option="USER_ENTERED")
            self._invalidate("Orders")

    def append_handoff(self, handoff_row: dict[str, Any]) -> None:
        with self._tx_lock:
            ws = self._ws("Handoff_Queue")
            values = [handoff_row.get(h, "") for h in TAB_SCHEMAS["Handoff_Queue"]]
            ws.append_row(values, value_input_option="USER_ENTERED")
            self._invalidate("Handoff_Queue")

    def create_order_atomic(
        self,
        retailer_id: str,
        requested_qty: dict[str, int],
        language_tag: str,
        transcript: str,
    ) -> dict[str, Any]:
        """Bypass TTL cache under _tx_lock, verify fresh Sheets stock, deduct, and append order."""
        wait_start = time.monotonic()
        with self._tx_lock:
            lock_wait_ms = round((time.monotonic() - wait_start) * 1000, 2)
            ws_cat = self._ws("Catalogue_Stock")
            all_cat = ws_cat.get_all_values()
            if not all_cat:
                return {"created": False, "status": "EMPTY_CATALOG", "message": "Catalogue_Stock is empty."}

            cat_headers = [h.strip() for h in all_cat[0]]
            col_idx = {name: cat_headers.index(name) for name in TAB_SCHEMAS["Catalogue_Stock"] if name in cat_headers}
            sku_col = col_idx["sku_id"]
            qty_col = col_idx["stock_qty"]

            by_sku: dict[str, dict[str, Any]] = {}
            row_map: dict[str, int] = {}
            for row_num, row in enumerate(all_cat[1:], start=2):
                row_dict = {
                    name: (row[col_idx[name]] if name in col_idx and len(row) > col_idx[name] else "")
                    for name in TAB_SCHEMAS["Catalogue_Stock"]
                }
                norm = _normalize_catalog_row(row_dict)
                if norm["sku_id"]:
                    key = norm["sku_id"].upper()
                    by_sku[key] = norm
                    row_map[key] = row_num

            ws_orders = self._ws("Orders")
            existing_orders = ws_orders.get_all_records()

            err, deductions, order_row, response = _validate_and_build_order(
                by_sku=by_sku,
                requested_qty=requested_qty,
                retailer_id=retailer_id,
                existing_orders=existing_orders,
                language_tag=language_tag,
                transcript=transcript,
                storage_mode=self.mode,
                lock_wait_ms=lock_wait_ms,
            )
            if err is not None:
                return err

            for sku, qty in deductions.items():
                new_qty = by_sku[sku]["stock_qty"] - qty
                ws_cat.update_cell(row_map[sku], qty_col + 1, new_qty)

            ws_orders.append_row(
                [order_row.get(h, "") for h in TAB_SCHEMAS["Orders"]],
                value_input_option="USER_ENTERED",
            )
            self._invalidate("Catalogue_Stock", "Orders")
            return response

    def create_handoff_atomic(
        self, retailer_id: str, reason: str, transcript: str
    ) -> dict[str, Any]:
        with self._tx_lock:
            ws = self._ws("Handoff_Queue")
            existing = ws.get_all_records()
            handoff_id = _next_prefixed_id(existing, "handoff_id", "HO", 501)
            timestamp = now_ist_iso()
            row = {
                "handoff_id": handoff_id,
                "timestamp": timestamp,
                "retailer_id": retailer_id.strip().upper(),
                "reason": reason.strip(),
                "transcript": transcript.strip(),
            }
            ws.append_row(
                [row.get(h, "") for h in TAB_SCHEMAS["Handoff_Queue"]],
                value_input_option="USER_ENTERED",
            )
            self._invalidate("Handoff_Queue")
            return row

    def reset_catalog_stock_only(self) -> None:
        with self._tx_lock:
            src = SEED_DATA_DIR / "Catalogue_Stock.csv"
            if not src.exists():
                return
            with src.open("r", encoding="utf-8", newline="") as f:
                rows = list(csv.reader(f))
            ws = self._ws("Catalogue_Stock")
            ws.clear()
            ws.update(rows, value_input_option="USER_ENTERED")
            self._invalidate("Catalogue_Stock")


_STORE_SINGLETON: LocalCSVStore | GoogleSheetsStore | None = None


def get_store(force_refresh: bool = False) -> LocalCSVStore | GoogleSheetsStore:
    global _STORE_SINGLETON
    if _STORE_SINGLETON is not None and not force_refresh:
        return _STORE_SINGLETON

    settings = get_settings()
    if settings.has_live_sheets:
        _STORE_SINGLETON = GoogleSheetsStore(
            sheet_id=settings.sheet_id,
            credentials_path=settings.credentials_path,
        )
    else:
        _STORE_SINGLETON = LocalCSVStore()
    return _STORE_SINGLETON
