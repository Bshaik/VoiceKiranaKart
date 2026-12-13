from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
SEED_DATA_DIR = ROOT_DIR / "seed_data"
LOCAL_RUNTIME_DB_DIR = ROOT_DIR / "backend" / "local_runtime_db"
RECEIPT_PREVIEW_DIR = ROOT_DIR / "backend" / "receipt_previews"

load_dotenv(ROOT_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    gcp_project_id: str
    gcp_location: str
    use_vertex_ai: bool
    credentials_path: Path
    gemini_api_key: str
    gemini_live_model: str
    sheet_id: str
    gmail_user: str
    gmail_app_password: str
    gmail_from_name: str
    gmail_webhook_url: str
    port: int
    frontend_origin: str

    @property
    def has_live_sheets(self) -> bool:
        return bool(self.sheet_id.strip()) and (
            self.credentials_path.exists() or bool(os.getenv("K_SERVICE"))
        )

    @property
    def has_live_gmail(self) -> bool:
        return bool(self.gmail_webhook_url.strip()) or (
            bool(self.gmail_user.strip()) and bool(self.gmail_app_password.strip())
        )


def get_settings() -> Settings:
    raw_creds = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "./credentials.json").strip()
    creds_path = Path(raw_creds)
    if not creds_path.is_absolute():
        creds_path = (ROOT_DIR / creds_path).resolve()

    creds_json = os.getenv("GOOGLE_APPLICATION_CREDENTIALS_JSON", "").strip()
    if creds_json and not creds_path.exists():
        tmp_creds = Path("/tmp/kiranakart-sa.json")
        if not tmp_creds.exists():
            tmp_creds.write_text(creds_json, encoding="utf-8")
            tmp_creds.chmod(0o600)
        creds_path = tmp_creds
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = str(tmp_creds)

    return Settings(
        gcp_project_id=os.getenv("GCP_PROJECT_ID", "kiranakart-voice-proto").strip(),
        gcp_location=os.getenv("GCP_LOCATION", "us-central1").strip(),
        use_vertex_ai=os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "TRUE").strip().upper() == "TRUE",
        credentials_path=creds_path,
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_live_model=os.getenv(
            "GEMINI_LIVE_MODEL", "gemini-live-2.5-flash-native-audio"
        ).strip(),
        sheet_id=os.getenv("SHEET_ID", "").strip(),
        gmail_user=os.getenv("GMAIL_USER", "").strip().strip("\"'"),
        gmail_app_password=os.getenv("GMAIL_APP_PASSWORD", "").strip().strip("\"'").replace(" ", ""),
        gmail_from_name=os.getenv("GMAIL_FROM_NAME", "KiranaKart Wholesale Desk").strip(),
        gmail_webhook_url=os.getenv("GMAIL_WEBHOOK_URL", "").strip().strip("\"'"),
        port=int(os.getenv("PORT", "8000")),
        frontend_origin=os.getenv("FRONTEND_ORIGIN", "http://localhost:5173").strip(),
    )
