"""Zero-SMTP email notification dispatcher powered by the Resend HTTP API."""

from __future__ import annotations

import html
import os
from typing import Any, Optional

import httpx

RESEND_API_URL = "https://api.resend.com/emails"
DEFAULT_FROM_EMAIL = "PriceDropTracker <onboarding@resend.dev>"


def _currency_symbol(currency: Optional[str]) -> str:
    code = (currency or "EUR").upper()
    mapping = {
        "EUR": "€",
        "USD": "$",
        "GBP": "£",
        "JPY": "¥",
    }
    return mapping.get(code, f"{code} ")


def format_money(amount: float, currency: Optional[str] = "EUR") -> str:
    code = (currency or "EUR").upper()
    if code == "EUR":
        return f"€{amount:,.2f}"
    sym = _currency_symbol(code)
    if sym.endswith(" "):
        return f"{amount:,.2f} {code}"
    return f"{sym}{amount:,.2f}"


def is_email_configured() -> dict[str, bool]:
    has_api_key = bool((os.getenv("RESEND_API_KEY") or "").strip())
    has_recipient = bool((os.getenv("ALERT_EMAIL_TO") or "").strip())
    return {
        "has_api_key": has_api_key,
        "has_recipient": has_recipient,
        "configured": has_api_key and has_recipient,
    }


def get_configured_channels() -> dict[str, bool]:
    email_state = is_email_configured()
    return {
        "email": email_state["configured"],
        "resend_key_set": email_state["has_api_key"],
    }


def send_resend_email(
    subject: str,
    html_body: str,
    text_body: str,
    to_email: Optional[str] = None,
) -> dict[str, Any]:
    api_key = (os.getenv("RESEND_API_KEY") or "").strip()
    recipient = (to_email or os.getenv("ALERT_EMAIL_TO") or "").strip()
    from_email = (os.getenv("RESEND_FROM_EMAIL") or DEFAULT_FROM_EMAIL).strip()

    if not api_key or not recipient:
        missing = []
        if not api_key:
            missing.append("RESEND_API_KEY")
        if not recipient:
            missing.append("ALERT_EMAIL_TO")
        return {
            "sent": False,
            "configured": False,
            "error": f"Missing email configuration: {', '.join(missing)}",
        }

    try:
        resp = httpx.post(
            RESEND_API_URL,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "from": from_email,
                "to": [recipient],
                "subject": subject,
                "html": html_body,
                "text": text_body,
            },
            timeout=15.0,
        )
        if resp.status_code >= 400:
            return {
                "sent": False,
                "configured": True,
                "error": f"Resend API HTTP {resp.status_code}: {resp.text[:250]}",
            }
        return {"sent": True, "configured": True, "error": None}
    except Exception as exc:
        return {"sent": False, "configured": True, "error": str(exc)}


def notify_price_alert(
    product_name: str,
    best_store: str,
    buy_url: str,
    new_price: float,
    currency: str = "EUR",
    trigger_type: str = "target_price",
    reference_price: float = 0.0,
    pct_drop: Optional[float] = None,
    all_offers: Optional[list[dict[str, Any]]] = None,
    store_name: Optional[str] = None,
) -> dict[str, Any]:
    winning_store = store_name or best_store
    price_str = format_money(new_price, currency)
    ref_str = format_money(reference_price, currency)

    if trigger_type == "target_price":
        reason_label = f"Target price reached (target: {ref_str})"
    else:
        drop_txt = f"{pct_drop:.1f}% drop" if pct_drop is not None else "Price drop"
        reason_label = f"{drop_txt} vs 14-day reference {ref_str}"

    if pct_drop is not None and trigger_type == "target_price" and pct_drop > 0:
        reason_label += f" ({pct_drop:.1f}% below 14d ref)"

    offers_html = ""
    offers_text = ""
    if all_offers:
        rows_html = []
        rows_text = []
        for offer in all_offers[:6]:
            s_name = str(offer.get("store_name") or "Store")
            s_url = str(offer.get("url") or buy_url)
            s_price = format_money(float(offer.get("price") or 0), str(offer.get("currency") or currency))
            rows_html.append(
                f'<tr><td style="padding:6px 8px;border-bottom:1px solid #1e293b;">'
                f'<a href="{html.escape(s_url)}" style="color:#38bdf8;text-decoration:none;">{html.escape(s_name)}</a>'
                f'</td><td style="padding:6px 8px;border-bottom:1px solid #1e293b;text-align:right;font-weight:600;color:#f8fafc;">'
                f'{html.escape(s_price)}</td></tr>'
            )
            rows_text.append(f"- {s_name}: {s_price} ({s_url})")
        offers_html = (
            '<div style="margin-top:18px;">'
            '<div style="font-size:12px;text-transform:uppercase;letter-spacing:0.06em;color:#94a3b8;margin-bottom:6px;">Stores Compared</div>'
            '<table style="width:100%;border-collapse:collapse;font-size:14px;">'
            + "".join(rows_html)
            + "</table></div>"
        )
        offers_text = "\nStores compared:\n" + "\n".join(rows_text) + "\n"

    subject = f"Price Drop: {product_name} is now {price_str} at {winning_store}"
    html_body = (
        '<div style="font-family:system-ui,-apple-system,sans-serif;max-width:560px;margin:0 auto;'
        'background:#0f172a;color:#f1f5f9;padding:24px;border-radius:12px;border:1px solid #1e293b;">'
        '<div style="font-size:12px;text-transform:uppercase;letter-spacing:0.08em;color:#34d399;font-weight:700;">PriceDropTracker Alert</div>'
        f'<h2 style="margin:8px 0 4px;font-size:20px;color:#ffffff;">{html.escape(product_name)}</h2>'
        f'<p style="margin:0 0 16px;font-size:14px;color:#94a3b8;">{html.escape(reason_label)}</p>'
        '<div style="background:#020617;border:1px solid #1e293b;border-radius:10px;padding:16px;margin-bottom:18px;">'
        f'<div style="font-size:28px;font-weight:700;color:#34d399;">{html.escape(price_str)}</div>'
        f'<div style="font-size:14px;color:#cbd5e1;margin-top:4px;">Best price at <strong>{html.escape(winning_store)}</strong></div>'
        "</div>"
        f'<a href="{html.escape(buy_url)}" style="display:inline-block;background:#10b981;color:#020617;'
        'font-weight:700;text-decoration:none;padding:12px 20px;border-radius:8px;font-size:14px;">Buy Now</a>'
        f"{offers_html}"
        "</div>"
    )
    text_body = (
        f"Price Drop Alert: {product_name}\n"
        f"Best store: {winning_store}\n"
        f"New price: {price_str}\n"
        f"Trigger: {reason_label}\n"
        f"Buy now: {buy_url}\n"
        f"{offers_text}"
    )

    result = send_resend_email(subject=subject, html_body=html_body, text_body=text_body)
    return {"email": result}


def send_test_notification(to_email: Optional[str] = None) -> dict[str, Any]:
    recipient = (to_email or os.getenv("ALERT_EMAIL_TO") or "").strip()
    api_key = (os.getenv("RESEND_API_KEY") or "").strip()
    if not api_key or not recipient:
        return {
            "ok": False,
            "configured": False,
            "channels": {},
            "message": "Set your email address in the top bar and add RESEND_API_KEY in GitHub Secrets.",
        }

    subject = "PriceDropTracker Test Alert"
    html_body = (
        '<div style="font-family:system-ui,-apple-system,sans-serif;max-width:520px;margin:0 auto;'
        'background:#0f172a;color:#f1f5f9;padding:24px;border-radius:12px;border:1px solid #1e293b;">'
        '<div style="font-size:12px;text-transform:uppercase;letter-spacing:0.08em;color:#34d399;font-weight:700;">PriceDropTracker ES</div>'
        '<h2 style="margin:8px 0 8px;color:#ffffff;">Email alerts are working!</h2>'
        '<p style="margin:0;color:#cbd5e1;font-size:14px;">You will automatically receive an email here whenever a tracked product hits your target price or drops sharply in Spain.</p>'
        "</div>"
    )
    text_body = (
        "PriceDropTracker ES test alert: Email alerts are connected and working. "
        "You will automatically receive an email here whenever a tracked product hits your target price or drops sharply."
    )

    email_res = send_resend_email(subject=subject, html_body=html_body, text_body=text_body, to_email=recipient)
    ok = bool(email_res.get("sent"))
    msg = (
        f"Test email sent to {recipient}."
        if ok
        else f"Test email failed: {email_res.get('error')}"
    )
    return {
        "ok": ok,
        "configured": True,
        "channels": {"email": email_res},
        "message": msg,
    }
