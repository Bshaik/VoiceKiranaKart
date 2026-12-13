from __future__ import annotations

import os

import backend.sheets_db as sdb
from backend.sheets_db import LocalCSVStore
from backend.tools import (
    check_stock,
    create_order,
    get_last_order,
    handoff_to_human,
    search_catalog,
    send_email_receipt,
    sync_cart_preview,
)


def run_verification() -> None:
    # Always run automated assertions against isolated LocalCSVStore + local receipt preview
    os.environ["GMAIL_USER"] = ""
    os.environ["GMAIL_APP_PASSWORD"] = ""
    store = LocalCSVStore()
    store.reset_from_seed()
    sdb._STORE_SINGLETON = store
    print(f"=== Verifying KiranaKart Tools (isolated mode={store.mode}) ===")

    # 1. Multilingual search_catalog (Hinglish + Teluglish)
    hi_milk = search_catalog("doodh crate")
    assert hi_milk["match_count"] > 0 and hi_milk["matches"][0]["sku_id"] == "SKU-101", hi_milk
    print(f"[PASS] search_catalog('doodh crate') -> {hi_milk['matches'][0]['item_name']}")

    te_dal = search_catalog("kandipappu")
    assert te_dal["match_count"] > 0 and te_dal["matches"][0]["sku_id"] == "SKU-401", te_dal
    print(f"[PASS] search_catalog('kandipappu') -> {te_dal['matches'][0]['item_name']}")

    # 1b. Native Devanagari & Telugu script search_catalog
    hi_native = search_catalog("तीन क्रेट दूध")
    assert hi_native["match_count"] > 0 and hi_native["matches"][0]["sku_id"] == "SKU-101", hi_native
    print(f"[PASS] search_catalog('तीन क्रेट दूध') -> {hi_native['matches'][0]['item_name']}")

    te_native = search_catalog("రెండు క్రేట్ పాలు")
    assert te_native["match_count"] > 0 and te_native["matches"][0]["sku_id"] == "SKU-101", te_native
    print(f"[PASS] search_catalog('రెండు క్రేట్ పాలు') -> {te_native['matches'][0]['item_name']}")

    te_dal_native = search_catalog("కందిపప్పు")
    assert te_dal_native["match_count"] > 0 and te_dal_native["matches"][0]["sku_id"] == "SKU-401", te_dal_native
    print(f"[PASS] search_catalog('కందిపప్పు') -> {te_dal_native['matches'][0]['item_name']}")

    # 2. check_stock: Out-of-stock 5kg Sugar -> Substitute 5x 1kg Sugar
    oos = check_stock("SKU-201", 1)
    assert oos["available"] is False and oos["substitute"]["sku_id"] == "SKU-202"
    assert oos["substitute"]["suggested_qty"] == 5
    print(
        f"[PASS] check_stock('SKU-201', 1) -> OOS, suggested {oos['substitute']['suggested_qty']}x "
        f"{oos['substitute']['item_name']} (₹{oos['substitute']['suggested_subtotal_inr']})"
    )

    # 3. sync_cart_preview with flat items_csv
    preview = sync_cart_preview("SKU-101:3, SKU-202:5")
    assert preview["item_count"] == 2 and preview["total_inr"] == 2160.0
    print(f"[PASS] sync_cart_preview('SKU-101:3, SKU-202:5') -> ₹{preview['total_inr']}")

    # 4. get_last_order
    last = get_last_order("RET-001")
    assert last["has_previous_order"] is True
    print(f"[PASS] get_last_order('RET-001') -> {last['last_order']['order_id']}")

    # 5. create_order guardrail when confirmed=False
    blocked = create_order(
        retailer_id="RET-001",
        items_csv="SKU-101:3, SKU-202:5",
        confirmed=False,
    )
    assert blocked["created"] is False and blocked["status"] == "CONFIRMATION_REQUIRED"
    print("[PASS] create_order(confirmed=False) blocked by code-level guardrail")

    # 6. create_order when confirmed=True -> deducts stock + appends order
    before_milk = check_stock("SKU-101", 1)["available_stock"]
    created = create_order(
        retailer_id="RET-001",
        items_csv="SKU-101:3, SKU-202:5",
        confirmed=True,
        used_substitute=True,
        language_tag="Te+En",
        transcript="Anna rendu—kaadu moodu crate toned milk inka 5x 1kg chakkera confirm.",
    )
    assert created["created"] is True and created["total_inr"] == 2160.0
    after_milk = check_stock("SKU-101", 1)["available_stock"]
    assert after_milk == before_milk - 3
    print(
        f"[PASS] create_order(confirmed=True) -> {created['order_id']} ₹{created['total_inr']} "
        f"(SKU-101 stock {before_milk} -> {after_milk})"
    )

    # 7. send_email_receipt
    mail_res = send_email_receipt(created["order_id"])
    assert mail_res["sent"] is True
    print(f"[PASS] send_email_receipt('{created['order_id']}') -> mode={mail_res['delivery_mode']}")

    # 8. handoff_to_human
    ho_res = handoff_to_human(
        retailer_id="RET-003",
        reason="Heavy traffic noise, unable to confirm SKU quantity after 2 retries",
        transcript="[Te+En] Unclear audio with horn background",
    )
    assert ho_res["escalated"] is True
    print(f"[PASS] handoff_to_human -> {ho_res['handoff_id']}")

    store.reset_from_seed()
    print("=== ALL TOOLS VERIFIED SUCCESSFULLY ===")


if __name__ == "__main__":
    run_verification()
