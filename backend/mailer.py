from __future__ import annotations

import html
import json
import logging
import smtplib
import socket
import ssl
import urllib.request
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any

from backend.config import RECEIPT_PREVIEW_DIR, get_settings

logger = logging.getLogger("kiranakart.mailer")

_SMTP_EHLO_HOSTNAME = "kiranakart-voice.run.app"


def _connect_ipv4_socket(host: str, port: int, timeout: float | None) -> socket.socket:
    """Connect strictly over IPv4 (AF_INET) to avoid Cloud Run container IPv6 EOF drops."""
    infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    if not infos:
        raise OSError(f"No IPv4 address resolved for {host}:{port}")
    last_err: OSError | None = None
    for family, socktype, proto, _, sockaddr in infos:
        sock: socket.socket | None = None
        try:
            sock = socket.socket(family, socktype, proto)
            if timeout is not None:
                sock.settimeout(timeout)
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            last_err = exc
            if sock is not None:
                sock.close()
    raise last_err or OSError(f"IPv4 connect failed for {host}:{port}")


class _IPv4SMTP(smtplib.SMTP):
    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        return _connect_ipv4_socket(host, port, timeout)


class _IPv4SMTP_SSL(smtplib.SMTP_SSL):
    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        raw_sock = _connect_ipv4_socket(host, port, timeout)
        return self.context.wrap_socket(raw_sock, server_hostname=host)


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

    if settings.gmail_webhook_url:
        try:
            payload = json.dumps(
                {
                    "to": to_email,
                    "subject": subject,
                    "html_body": html_body,
                    "from_name": settings.gmail_from_name,
                    "order_id": order_id,
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                settings.gmail_webhook_url,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                resp.read()
            logger.info("Sent HTTPS webhook receipt for %s to %s", order_id, to_email)
            return {
                "sent": True,
                "delivery_mode": "https_webhook",
                "recipient": to_email,
                "preview_path": str(preview_file),
            }
        except Exception as exc:
            logger.warning("HTTPS webhook email failed, falling back to SMTP: %s", exc)
            if not (settings.gmail_user and settings.gmail_app_password):
                return {
                    "sent": False,
                    "delivery_mode": "webhook_error",
                    "recipient": to_email,
                    "preview_path": str(preview_file),
                    "error": str(exc),
                }

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"{settings.gmail_from_name} <{settings.gmail_user}>"
    msg["To"] = to_email
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    tls_ctx = ssl.create_default_context()
    err_587: Exception | None = None
    try:
        with _IPv4SMTP(
            "smtp.gmail.com",
            587,
            local_hostname=_SMTP_EHLO_HOSTNAME,
            timeout=15,
        ) as server:
            server.ehlo(_SMTP_EHLO_HOSTNAME)
            server.starttls(context=tls_ctx)
            server.ehlo(_SMTP_EHLO_HOSTNAME)
            server.login(settings.gmail_user, settings.gmail_app_password)
            server.sendmail(settings.gmail_user, [to_email], msg.as_string())
    except Exception as exc_587:
        err_587 = exc_587
        try:
            with _IPv4SMTP_SSL(
                "smtp.gmail.com",
                465,
                local_hostname=_SMTP_EHLO_HOSTNAME,
                timeout=15,
                context=tls_ctx,
            ) as server:
                server.ehlo(_SMTP_EHLO_HOSTNAME)
                server.login(settings.gmail_user, settings.gmail_app_password)
                server.sendmail(settings.gmail_user, [to_email], msg.as_string())
        except Exception as exc_465:
            detail = f"587: {err_587} | 465: {exc_465}"
            logger.warning("Gmail SMTP dispatch failed for %s -> %s: %s", order_id, to_email, detail)
            return {
                "sent": False,
                "delivery_mode": "smtp_error",
                "recipient": to_email,
                "preview_path": str(preview_file),
                "error": detail,
            }

    logger.info("Sent Gmail receipt for %s to %s", order_id, to_email)
    return {
        "sent": True,
        "delivery_mode": "gmail_smtp",
        "recipient": to_email,
        "preview_path": str(preview_file),
    }
