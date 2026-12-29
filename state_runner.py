"""JSON-backed cloud state engine for GitHub Actions and local execution."""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import discovery
import notifier
import scraper

DEFAULT_STATE_PATH = Path(__file__).resolve().parent / "data" / "state.json"
MAX_HISTORY_ENTRIES = 180
MAX_ALERTS_ENTRIES = 50
COOLDOWN_WINDOW = timedelta(hours=24)
COOLDOWN_BYPASS_FACTOR = 0.98


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_iso_utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_utc(val: str) -> datetime:
    cleaned = str(val).strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def load_state(state_path: Path = DEFAULT_STATE_PATH) -> dict[str, Any]:
    if not state_path.exists():
        return {"version": 2, "last_run_at": None, "products": []}
    with state_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        return {"version": 2, "last_run_at": None, "products": []}
    data.setdefault("version", 2)
    data.setdefault("last_run_at", None)
    data.setdefault("products", [])
    return data


def save_state(state: dict[str, Any], state_path: Path = DEFAULT_STATE_PATH) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    with state_path.open("w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
        f.write("\n")


def compute_reference_price_14d(
    price_history: list[dict[str, Any]],
    now_dt: datetime,
) -> Optional[float]:
    """14-day rolling median when >= 3 entries exist; else most recent prior price."""
    since_dt = now_dt - timedelta(days=14)
    in_window: list[tuple[datetime, float]] = []
    all_prior: list[tuple[datetime, float]] = []

    for entry in price_history:
        price = entry.get("best_price")
        if price is None or float(price) <= 0:
            continue
        ts_raw = entry.get("checked_at")
        if not ts_raw:
            continue
        try:
            dt = parse_iso_utc(ts_raw)
        except Exception:
            continue
        if dt > now_dt:
            continue
        val = float(price)
        all_prior.append((dt, val))
        if dt >= since_dt:
            in_window.append((dt, val))

    if len(in_window) >= 3:
        return round(float(statistics.median([p for _, p in in_window])), 2)
    if in_window:
        in_window.sort(key=lambda item: item[0], reverse=True)
        return round(in_window[0][1], 2)
    if all_prior:
        all_prior.sort(key=lambda item: item[0], reverse=True)
        return round(all_prior[0][1], 2)
    return None


def is_in_cooldown(
    alerts_sent: list[dict[str, Any]],
    current_price: float,
    now_dt: datetime,
) -> bool:
    if not alerts_sent:
        return False
    latest = max(alerts_sent, key=lambda a: parse_iso_utc(a["sent_at"]))
    elapsed = now_dt - parse_iso_utc(latest["sent_at"])
    if elapsed >= COOLDOWN_WINDOW:
        return False
    ceiling = round(float(latest["price"]) * COOLDOWN_BYPASS_FACTOR, 6)
    if float(current_price) <= ceiling:
        return False
    return True


def evaluate_product_alert(
    product: dict[str, Any],
    best_price: float,
    now_dt: datetime,
) -> Optional[dict[str, Any]]:
    if best_price is None or float(best_price) <= 0:
        return None

    price = float(best_price)
    history = product.get("price_history") or []
    alerts_sent = product.get("alerts_sent") or []
    ref_14d = compute_reference_price_14d(history, now_dt)

    target_raw = product.get("target_price")
    drop_pct = float(product.get("drop_threshold_pct", 15.0))

    target_hit = target_raw is not None and price <= round(float(target_raw), 6)
    pct_drop_hit = (
        ref_14d is not None
        and ref_14d > 0
        and price <= round(ref_14d * (1.0 - drop_pct / 100.0), 6)
    )

    if not target_hit and not pct_drop_hit:
        return None

    if is_in_cooldown(alerts_sent, price, now_dt):
        return None

    if target_hit:
        trigger_type = "target_price"
        reference_price = round(float(target_raw), 2)
    else:
        trigger_type = "pct_drop"
        reference_price = round(float(ref_14d), 2)  # type: ignore[arg-type]

    pct_drop_val: Optional[float] = None
    if ref_14d is not None and ref_14d > 0:
        pct_drop_val = round(((ref_14d - price) / ref_14d) * 100.0, 2)

    return {
        "trigger_type": trigger_type,
        "price": round(price, 2),
        "reference_price": reference_price,
        "pct_drop": pct_drop_val,
        "sent_at": to_iso_utc(now_dt),
    }


def _scrape_extra_urls(extra_urls: list[str]) -> list[discovery.DiscoveredOffer]:
    extra_offers: list[discovery.DiscoveredOffer] = []
    for raw_url in extra_urls:
        url = str(raw_url).strip()
        if not url:
            continue
        outcome = scraper.scrape_url(url, timeout=12)
        if outcome.status == "ok" and outcome.price is not None and outcome.price > 0 and outcome.in_stock:
            store_label = discovery._extract_store_label_from_url(url) or url.split("/")[2]
            extra_offers.append(
                discovery.DiscoveredOffer(
                    store_name=store_label,
                    title=url,
                    url=url,
                    price=outcome.price,
                    currency=outcome.currency or "EUR",
                    in_stock=True,
                )
            )
    return extra_offers


def check_all_products(
    state_path: Path = DEFAULT_STATE_PATH,
    now: Optional[datetime] = None,
    send_notifications: bool = True,
) -> dict[str, Any]:
    """Check every active product, return a compact results payload safe for concurrent merges."""
    now_dt = now or utc_now()
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    now_iso = to_iso_utc(now_dt)

    state = load_state(state_path)
    results_by_id: dict[str, dict[str, Any]] = {}

    for product in state.get("products", []):
        if not product.get("active", True):
            continue
        pid = str(product["id"])
        query = str(product.get("query") or product.get("name") or "").strip()
        if not query:
            continue

        found = discovery.search_product_everywhere(query)
        extra_urls = product.get("extra_urls") or []
        if extra_urls:
            extra_offers = _scrape_extra_urls(extra_urls)
            if extra_offers:
                found = discovery.dedupe_and_filter_outliers(found + extra_offers)

        offer_dicts = [o.to_dict() for o in found]

        if found:
            best = found[0]
            alert_obj = evaluate_product_alert(product, best.price, now_dt)
            if alert_obj is not None:
                alert_obj["store_name"] = best.store_name
                alert_obj["url"] = best.url
                if send_notifications:
                    notifier.notify_price_alert(
                        product_name=str(product.get("name") or query),
                        best_store=best.store_name,
                        buy_url=best.url,
                        new_price=best.price,
                        currency=best.currency,
                        trigger_type=alert_obj["trigger_type"],
                        reference_price=alert_obj["reference_price"],
                        pct_drop=alert_obj.get("pct_drop"),
                        all_offers=offer_dicts,
                    )

            history_entry = {
                "checked_at": now_iso,
                "best_price": round(best.price, 2),
                "best_store": best.store_name,
                "offers": [
                    {"store_name": o.store_name, "price": round(o.price, 2)}
                    for o in found
                ],
            }
            preview_history = (product.get("price_history") or []) + [history_entry]
            median_14d = compute_reference_price_14d(preview_history, now_dt)
            pct_delta = None
            if median_14d and median_14d > 0:
                pct_delta = round(((best.price - median_14d) / median_14d) * 100.0, 2)

            results_by_id[pid] = {
                "status": "ok",
                "last_checked_at": now_iso,
                "best_price": round(best.price, 2),
                "best_currency": best.currency,
                "best_store": best.store_name,
                "best_url": best.url,
                "offers": offer_dicts,
                "median_14d": median_14d,
                "pct_delta": pct_delta,
                "history_entry": history_entry,
                "new_alert": alert_obj,
            }
        else:
            results_by_id[pid] = {
                "status": "no_offers",
                "last_checked_at": now_iso,
                "history_entry": None,
                "new_alert": None,
            }

    return {
        "last_run_at": now_iso,
        "results": results_by_id,
    }


def apply_results_to_state(
    results_payload: dict[str, Any],
    state_path: Path = DEFAULT_STATE_PATH,
) -> dict[str, Any]:
    """Merge scrape results onto the latest state.json without clobbering concurrent UI edits."""
    state = load_state(state_path)
    state["last_run_at"] = results_payload.get("last_run_at") or to_iso_utc(utc_now())
    results_by_id = results_payload.get("results") or {}

    for product in state.get("products", []):
        pid = str(product.get("id"))
        update = results_by_id.get(pid)
        if not update:
            continue

        product["status"] = update["status"]
        product["last_checked_at"] = update["last_checked_at"]

        if update["status"] == "ok":
            product["best_price"] = update["best_price"]
            product["best_currency"] = update["best_currency"]
            product["best_store"] = update["best_store"]
            product["best_url"] = update["best_url"]
            product["offers"] = update["offers"]
            product["median_14d"] = update["median_14d"]
            product["pct_delta"] = update["pct_delta"]

            if update.get("history_entry"):
                hist = list(product.get("price_history") or [])
                hist.append(update["history_entry"])
                product["price_history"] = hist[-MAX_HISTORY_ENTRIES:]

            if update.get("new_alert"):
                alerts = list(product.get("alerts_sent") or [])
                alerts.insert(0, update["new_alert"])
                product["alerts_sent"] = alerts[:MAX_ALERTS_ENTRIES]

    save_state(state, state_path)
    return state


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="PriceDropTracker cloud runner")
    sub = parser.add_subparsers(dest="command", required=True)

    check_p = sub.add_parser("check", help="Check all active products across Spanish stores")
    check_p.add_argument("--state", type=Path, default=DEFAULT_STATE_PATH)
    check_p.add_argument("--results-out", type=Path, default=None)

    apply_p = sub.add_parser("apply-results", help="Merge saved scrape results onto latest state.json")
    apply_p.add_argument("results_file", type=Path)
    apply_p.add_argument("--state", type=Path, default=DEFAULT_STATE_PATH)

    sub.add_parser("test-email", help="Send a test email via Resend")

    args = parser.parse_args(argv)

    if args.command == "check":
        payload = check_all_products(state_path=args.state, send_notifications=True)
        if args.results_out is not None:
            args.results_out.parent.mkdir(parents=True, exist_ok=True)
            args.results_out.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        else:
            apply_results_to_state(payload, state_path=args.state)
        print(f"Checked {len(payload['results'])} active product(s) at {payload['last_run_at']}.")
        return 0

    if args.command == "apply-results":
        payload = json.loads(args.results_file.read_text(encoding="utf-8"))
        apply_results_to_state(payload, state_path=args.state)
        print(f"Applied results for {len(payload.get('results') or {})} product(s).")
        return 0

    if args.command == "test-email":
        res = notifier.send_test_notification()
        print(res.get("message", ""))
        return 0 if res.get("ok") else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
