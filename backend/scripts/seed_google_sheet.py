from __future__ import annotations

import csv
import sys
from backend.config import SEED_DATA_DIR, get_settings
from backend.sheets_db import TAB_SCHEMAS


def main() -> int:
    settings = get_settings()
    if not settings.sheet_id:
        print("ERROR: SHEET_ID is empty in .env. Set SHEET_ID=<your Google Sheet ID> first.")
        return 1
    if not settings.credentials_path.exists():
        print(f"ERROR: Service account key not found at {settings.credentials_path}")
        return 1

    import gspread

    print(f"Connecting to Google Sheet {settings.sheet_id} using {settings.credentials_path.name}...")
    client = gspread.service_account(filename=str(settings.credentials_path))
    sh = client.open_by_key(settings.sheet_id)
    existing_titles = {ws.title for ws in sh.worksheets()}

    for tab_name in TAB_SCHEMAS:
        csv_path = SEED_DATA_DIR / f"{tab_name}.csv"
        with csv_path.open("r", encoding="utf-8", newline="") as f:
            rows = list(csv.reader(f))

        if tab_name in existing_titles:
            ws = sh.worksheet(tab_name)
            ws.clear()
        else:
            ws = sh.add_worksheet(title=tab_name, rows=max(200, len(rows) + 50), cols=12)

        ws.update(rows, value_input_option="USER_ENTERED")
        print(f"  Seeded tab '{tab_name}' ({len(rows) - 1} data rows)")

    # Clean up default 'Sheet1' if all 4 required tabs exist
    if "Sheet1" in existing_titles and len(sh.worksheets()) > 1:
        try:
            sh.del_worksheet(sh.worksheet("Sheet1"))
            print("  Removed unused default 'Sheet1' tab")
        except Exception:
            pass

    print("SUCCESS: KiranaKart_Master_DB is seeded and ready!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
