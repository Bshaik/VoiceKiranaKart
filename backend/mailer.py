from __future__ import annotations

import html
import logging
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any

from backend.config import RECEIPT_PREVIEW_DIR, get_settings

logger = logging.getLogger("kiranakart.mailer")


def render_receipt_html(
    order_id: str,
    shop_name: str,
    owner_name: str,
    timestamp: str,
    line_items: list[dict[str, Any]] | None,
    items_summary: str,
    total_inr: float,
) -> str:
    rows_html = ""
    if line_items:
        for item in line_items:
            name = html.escape(str(item.get("item_name", item.get("sku_id", ""))))
            qty = int(item.get("qty", 1))
            unit = html.escape(str(item.get("unit", "")))
            unit_price = float(item.get("price_inr", 0))
            subtotal = float(item.get("subtotal_inr", qty * unit_price))
            rows_html += (
                f"<tr>"
                f"<td style='padding:8px 12px;border-bottom:1px solid #e5e7eb;'>{name}</td>"
                f"<td style='padding:8px 12px;border-bottom:1px solid #e5e7eb;text-align:center;'>{qty} {unit}</td>"
                f"<td style='padding:8px 12px;border-bottom:1px solid #e5e7eb;text-align:right;'>&#8377;{unit_price:,.0f}</td>"
                f"<td style='padding:8px 12px;border-bottom:1px solid #e5e7eb;text-align:right;font-weight:600;'>&#8377;{subtotal:,.0f}</td>"
                f"</tr>"
            )
    else:
        rows_html = (
            f"<tr>"
            f"<td colspan='4' style='padding:10px 12px;border-bottom:1px solid #e5e7eb;'>"
            f"{html.escape(items_summary)}"
            f"</td></tr>"
        )

    return f"""<!DOCTYPE html>
<html>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#f8fafc;padding:24px;color:#0f172a;">
  <div style="max-width:560px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:10px;overflow:hidden;">
    <div style="background:#0f766e;color:#ffffff;padding:18px 22px;">
      <div style="font-size:12px;letter-spacing:0.08em;text-transform:uppercase;opacity:0.9;">KiranaKart Voice · Wholesale Order Receipt</div>
      <div style="font-size:20px;font-weight:700;margin-top:4px;">Order {html.escape(order_id)} Confirmed</div>
    </div>
    <div style="padding:20px 22px;">
      <p style="margin:0 0 12px 0;font-size:14px;">Namaste <strong>{html.escape(owner_name or shop_name)}</strong> ({html.escape(shop_name)}),</p>
      <p style="margin:0 0 16px 0;font-size:14px;color:#475569;">Your restock voice order placed at <strong>{html.escape(timestamp)}</strong> has been confirmed and queued for dispatch.</p>
      <table style="width:100%;border-collapse:collapse;font-size:13px;margin-bottom:16px;">
        <thead>
          <tr style="background:#f1f5f9;color:#334155;">
            <th style="padding:8px 12px;text-align:left;">Item</th>
            <th style="padding:8px 12px;text-align:center;">Qty</th>
            <th style="padding:8px 12px;text-align:right;">Rate</th>
            <th style="padding:8px 12px;text-align:right;">Amount</th>
          </tr>
        </thead>
        <tbody>
          {rows_html}
        </tbody>
      </table>
      <div style="display:flex;justify-content:space-between;align-items:center;background:#f0fdf4;border:1px solid #bbf7d0;border-radius:8px;padding:12px 16px;">
        <span style="font-size:14px;font-weight:600;color:#166534;">Total Payable on Delivery</span>
        <span style="font-size:18px;font-weight:700;color:#15803d;">&#8377;{total_inr:,.0f}</span>
      </div>
      <p style="margin:16px 0 0 0;font-size:12px;color:#64748b;">Generated automatically by KiranaKart Voice Agent (Google Gemini Live + ADK).</p>
    </div>
  </div>
</body>
</html>"""


def dispatch_order_email(
    to_email: str,
    subject: str,
    html_body: str,
    order_id: str,
) -> dict[str, Any]:
    settings = get_settings()
    RECEIPT_PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    preview_file = RECEIPT_PREVIEW_DIR / f"{order_id}.html"
    preview_file.write_text(html_body, encoding="utf-8")

    if not settings.has_live_gmail:
        return {
            "sent": True,
            "delivery_mode": "local_html_preview",
            "recipient": to_email,
            "preview_path": str(preview_file),
            "note": "Set GMAIL_USER and GMAIL_APP_PASSWORD in .env to send live Gmail SMTP emails.",
        }

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"{settings.gmail_from_name} <{settings.gmail_user}>"
    msg["To"] = to_email
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    try:
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=15) as server:
                server.login(settings.gmail_user, settings.gmail_app_password)
                server.sendmail(settings.gmail_user, [to_email], msg.as_string())
        except (OSError, smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected):
            with smtplib.SMTP("smtp.gmail.com", 587, timeout=15) as server:
                server.ehlo()
                server.starttls()
                server.ehlo()
                server.login(settings.gmail_user, settings.gmail_app_password)
                server.sendmail(settings.gmail_user, [to_email], msg.as_string())
    except Exception as exc:
        logger.warning("Gmail SMTP dispatch failed for %s -> %s: %s", order_id, to_email, exc)
        return {
            "sent": False,
            "delivery_mode": "smtp_error",
            "recipient": to_email,
            "preview_path": str(preview_file),
            "error": str(exc),
        }

    logger.info("Sent Gmail receipt for %s to %s", order_id, to_email)
    return {
        "sent": True,
        "delivery_mode": "gmail_smtp",
        "recipient": to_email,
        "preview_path": str(preview_file),
    }
