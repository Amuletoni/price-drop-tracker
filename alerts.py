"""Alert evaluation engine with 14-day rolling median and 24-hour anti-spam cooldown."""

from __future__ import annotations

import statistics
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import database as db

COOLDOWN_WINDOW = timedelta(hours=24)
COOLDOWN_BYPASS_FACTOR = 0.98  # Require >= 2% lower than last alerted price within 24h.


def _ensure_utc(dt: Optional[datetime]) -> datetime:
    if dt is None:
        return db.utc_now()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_14d_reference_price(
    db_path: Optional[str],
    tracked_url_id: int,
    now: Optional[datetime] = None,
    exclude_history_id: Optional[int] = None,
) -> Optional[float]:
    """Compute the 14-day rolling median from price_history.

    Falls back to the most recent prior recorded price when fewer than 3
    history entries exist within the 14-day window.
    """
    now_dt = _ensure_utc(now)
    since_dt = now_dt - timedelta(days=14)

    entries_14d = db.get_price_history_for_url(
        tracked_url_id=tracked_url_id,
        since_dt=since_dt,
        until_dt=now_dt,
        exclude_history_id=exclude_history_id,
        positive_only=True,
        db_path=db_path,
    )

    if len(entries_14d) >= 3:
        return round(float(statistics.median([e["price"] for e in entries_14d])), 4)
    if entries_14d:
        # Ordered newest-first by database.get_price_history_for_url.
        return float(entries_14d[0]["price"])

    older_entries = db.get_price_history_for_url(
        tracked_url_id=tracked_url_id,
        until_dt=now_dt,
        exclude_history_id=exclude_history_id,
        positive_only=True,
        db_path=db_path,
    )
    if older_entries:
        return float(older_entries[0]["price"])
    return None


def is_in_cooldown(
    db_path: Optional[str],
    tracked_url_id: int,
    current_price: float,
    now: Optional[datetime] = None,
) -> bool:
    """Return True if an alert for tracked_url_id should be suppressed by the 24h cooldown."""
    last_alert = db.get_last_alert_for_url(tracked_url_id, db_path=db_path)
    if last_alert is None:
        return False

    now_dt = _ensure_utc(now)
    last_sent_dt = db.parse_iso_utc(last_alert["sent_at"])
    elapsed = now_dt - last_sent_dt
    if elapsed >= COOLDOWN_WINDOW:
        return False

    bypass_ceiling = round(float(last_alert["price"]) * COOLDOWN_BYPASS_FACTOR, 6)
    if float(current_price) <= bypass_ceiling:
        return False
    return True


def evaluate_alert_for_scrape(
    db_path: Optional[str],
    product: dict[str, Any],
    tracked_url: dict[str, Any],
    current_price: float,
    in_stock: bool,
    now: Optional[datetime] = None,
    exclude_history_id: Optional[int] = None,
) -> Optional[dict[str, Any]]:
    """Evaluate alert conditions after a successful scrape and record the alert if triggered."""
    if not in_stock or current_price is None or float(current_price) <= 0:
        return None

    price = float(current_price)
    now_dt = _ensure_utc(now)
    url_id = int(tracked_url["id"])

    ref_14d = compute_14d_reference_price(
        db_path=db_path,
        tracked_url_id=url_id,
        now=now_dt,
        exclude_history_id=exclude_history_id,
    )

    target_price_raw = product.get("target_price")
    drop_threshold_pct = float(product.get("drop_threshold_pct", 15.0))

    target_hit = (
        target_price_raw is not None
        and price <= round(float(target_price_raw), 6)
    )
    pct_drop_hit = (
        ref_14d is not None
        and ref_14d > 0
        and price <= round(ref_14d * (1.0 - drop_threshold_pct / 100.0), 6)
    )

    if not target_hit and not pct_drop_hit:
        return None

    if is_in_cooldown(db_path, url_id, price, now=now_dt):
        return None

    if target_hit:
        trigger_type = "target_price"
        reference_price = float(target_price_raw)
    else:
        trigger_type = "pct_drop"
        reference_price = float(ref_14d)  # type: ignore[arg-type]

    pct_drop_val: Optional[float] = None
    if ref_14d is not None and ref_14d > 0:
        pct_drop_val = round(((ref_14d - price) / ref_14d) * 100.0, 2)

    alert = db.insert_alert_sent(
        tracked_url_id=url_id,
        trigger_type=trigger_type,
        price=price,
        reference_price=reference_price,
        sent_at=now_dt,
        db_path=db_path,
    )
    alert["median_14d"] = ref_14d
    alert["pct_drop"] = pct_drop_val
    return alert
