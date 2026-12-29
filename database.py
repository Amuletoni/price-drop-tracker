"""SQLite data layer for the Personal Price-Drop Tracker."""

from __future__ import annotations

import os
import sqlite3
import statistics
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Optional
from urllib.parse import urlparse


def get_default_db_path() -> str:
    return os.getenv("DATABASE_PATH", "price_tracker.db")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_iso_utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_utc(val: str) -> datetime:
    cleaned = val.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def infer_store_name(url: str) -> str:
    try:
        parsed = urlparse(url.strip())
        host = (parsed.hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        return host or "unknown"
    except Exception:
        return "unknown"


@contextmanager
def get_connection(db_path: Optional[str] = None) -> Iterator[sqlite3.Connection]:
    path = db_path or get_default_db_path()
    conn = sqlite3.connect(path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Optional[str] = None) -> None:
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                target_price REAL NULL,
                drop_threshold_pct REAL NOT NULL DEFAULT 15.0,
                check_interval_min INTEGER NOT NULL DEFAULT 30,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tracked_urls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
                store_name TEXT NOT NULL,
                url TEXT NOT NULL,
                custom_css_selector TEXT NULL,
                last_price REAL NULL,
                last_currency TEXT NULL,
                in_stock INTEGER NOT NULL DEFAULT 0,
                last_status TEXT NULL CHECK (last_status IS NULL OR last_status IN ('ok', 'blocked', 'parse_error')),
                last_error TEXT NULL,
                last_checked_at TEXT NULL
            );

            CREATE TABLE IF NOT EXISTS price_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tracked_url_id INTEGER NOT NULL REFERENCES tracked_urls(id) ON DELETE CASCADE,
                price REAL NOT NULL,
                in_stock INTEGER NOT NULL,
                checked_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS alerts_sent (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tracked_url_id INTEGER NOT NULL REFERENCES tracked_urls(id) ON DELETE CASCADE,
                trigger_type TEXT NOT NULL CHECK (trigger_type IN ('target_price', 'pct_drop')),
                price REAL NOT NULL,
                reference_price REAL NOT NULL,
                sent_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_tracked_urls_product_id
                ON tracked_urls(product_id);
            CREATE INDEX IF NOT EXISTS idx_price_history_url_checked
                ON price_history(tracked_url_id, checked_at);
            CREATE INDEX IF NOT EXISTS idx_alerts_sent_url_sent
                ON alerts_sent(tracked_url_id, sent_at);
            """
        )


def _row_to_url_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "product_id": row["product_id"],
        "store_name": row["store_name"],
        "url": row["url"],
        "custom_css_selector": row["custom_css_selector"],
        "last_price": row["last_price"],
        "last_currency": row["last_currency"],
        "in_stock": bool(row["in_stock"]),
        "last_status": row["last_status"],
        "last_error": row["last_error"],
        "last_checked_at": row["last_checked_at"],
    }


def _row_to_product_dict(row: sqlite3.Row, urls: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "target_price": row["target_price"],
        "drop_threshold_pct": float(row["drop_threshold_pct"]),
        "check_interval_min": int(row["check_interval_min"]),
        "active": bool(row["active"]),
        "created_at": row["created_at"],
        "urls": urls,
    }


def _normalize_url_entry(item: dict[str, Any]) -> dict[str, Any]:
    raw_url = str(item["url"]).strip()
    store_name = (item.get("store_name") or "").strip() or infer_store_name(raw_url)
    selector = (item.get("custom_css_selector") or "").strip() or None
    entry_id = item.get("id")
    return {
        "id": int(entry_id) if entry_id is not None else None,
        "url": raw_url,
        "store_name": store_name,
        "custom_css_selector": selector,
    }


def create_product(
    name: str,
    urls: list[dict[str, Any]],
    target_price: Optional[float] = None,
    drop_threshold_pct: float = 15.0,
    check_interval_min: int = 30,
    active: bool = True,
    db_path: Optional[str] = None,
    created_at: Optional[datetime] = None,
) -> dict[str, Any]:
    timestamp = to_iso_utc(created_at or utc_now())
    with get_connection(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO products (name, target_price, drop_threshold_pct, check_interval_min, active, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                name.strip(),
                float(target_price) if target_price is not None else None,
                float(drop_threshold_pct),
                max(1, int(check_interval_min)),
                1 if active else 0,
                timestamp,
            ),
        )
        product_id = int(cur.lastrowid)
        for item in urls:
            norm = _normalize_url_entry(item)
            conn.execute(
                """
                INSERT INTO tracked_urls (product_id, store_name, url, custom_css_selector, in_stock)
                VALUES (?, ?, ?, ?, 0)
                """,
                (product_id, norm["store_name"], norm["url"], norm["custom_css_selector"]),
            )
    product = get_product(product_id, db_path=db_path)
    assert product is not None
    return product


def update_product(
    product_id: int,
    name: str,
    urls: list[dict[str, Any]],
    target_price: Optional[float] = None,
    drop_threshold_pct: float = 15.0,
    check_interval_min: int = 30,
    active: Optional[bool] = None,
    db_path: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    with get_connection(db_path) as conn:
        existing_product = conn.execute(
            "SELECT * FROM products WHERE id = ?",
            (product_id,),
        ).fetchone()
        if existing_product is None:
            return None

        new_active = existing_product["active"] if active is None else (1 if active else 0)
        conn.execute(
            """
            UPDATE products
            SET name = ?, target_price = ?, drop_threshold_pct = ?, check_interval_min = ?, active = ?
            WHERE id = ?
            """,
            (
                name.strip(),
                float(target_price) if target_price is not None else None,
                float(drop_threshold_pct),
                max(1, int(check_interval_min)),
                new_active,
                product_id,
            ),
        )

        # Preserve existing tracked_urls rows (by id or matching url) so history and alerts remain intact.
        existing_rows = conn.execute(
            "SELECT * FROM tracked_urls WHERE product_id = ?",
            (product_id,),
        ).fetchall()
        existing_by_id = {int(r["id"]): r for r in existing_rows}
        existing_by_url: dict[str, list[sqlite3.Row]] = {}
        for r in existing_rows:
            existing_by_url.setdefault(r["url"], []).append(r)

        kept_ids: set[int] = set()
        for item in urls:
            norm = _normalize_url_entry(item)
            matched_id: Optional[int] = None

            if norm["id"] is not None and norm["id"] in existing_by_id and norm["id"] not in kept_ids:
                matched_id = norm["id"]
            else:
                for candidate in existing_by_url.get(norm["url"], []):
                    cand_id = int(candidate["id"])
                    if cand_id not in kept_ids:
                        matched_id = cand_id
                        break

            if matched_id is not None:
                kept_ids.add(matched_id)
                conn.execute(
                    """
                    UPDATE tracked_urls
                    SET store_name = ?, url = ?, custom_css_selector = ?
                    WHERE id = ? AND product_id = ?
                    """,
                    (
                        norm["store_name"],
                        norm["url"],
                        norm["custom_css_selector"],
                        matched_id,
                        product_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO tracked_urls (product_id, store_name, url, custom_css_selector, in_stock)
                    VALUES (?, ?, ?, ?, 0)
                    """,
                    (product_id, norm["store_name"], norm["url"], norm["custom_css_selector"]),
                )

        for old_id in existing_by_id:
            if old_id not in kept_ids:
                conn.execute("DELETE FROM tracked_urls WHERE id = ? AND product_id = ?", (old_id, product_id))

    return get_product(product_id, db_path=db_path)


def toggle_product_active(product_id: int, db_path: Optional[str] = None) -> Optional[dict[str, Any]]:
    with get_connection(db_path) as conn:
        row = conn.execute("SELECT active FROM products WHERE id = ?", (product_id,)).fetchone()
        if row is None:
            return None
        new_active = 0 if row["active"] else 1
        conn.execute("UPDATE products SET active = ? WHERE id = ?", (new_active, product_id))
    return get_product(product_id, db_path=db_path)


def delete_product(product_id: int, db_path: Optional[str] = None) -> bool:
    with get_connection(db_path) as conn:
        cur = conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
        return cur.rowcount > 0


def get_product(product_id: int, db_path: Optional[str] = None) -> Optional[dict[str, Any]]:
    with get_connection(db_path) as conn:
        p_row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        if p_row is None:
            return None
        u_rows = conn.execute(
            "SELECT * FROM tracked_urls WHERE product_id = ? ORDER BY id ASC",
            (product_id,),
        ).fetchall()
        return _row_to_product_dict(p_row, [_row_to_url_dict(r) for r in u_rows])


def list_all_products(db_path: Optional[str] = None) -> list[dict[str, Any]]:
    with get_connection(db_path) as conn:
        p_rows = conn.execute("SELECT * FROM products ORDER BY id DESC").fetchall()
        u_rows = conn.execute("SELECT * FROM tracked_urls ORDER BY id ASC").fetchall()
        urls_by_product: dict[int, list[dict[str, Any]]] = {}
        for r in u_rows:
            urls_by_product.setdefault(int(r["product_id"]), []).append(_row_to_url_dict(r))
        return [
            _row_to_product_dict(p, urls_by_product.get(int(p["id"]), []))
            for p in p_rows
        ]


def update_url_scrape_result(
    tracked_url_id: int,
    status: str,
    checked_at: Optional[datetime] = None,
    price: Optional[float] = None,
    currency: Optional[str] = None,
    in_stock: Optional[bool] = None,
    error: Optional[str] = None,
    db_path: Optional[str] = None,
) -> None:
    ts = to_iso_utc(checked_at or utc_now())
    with get_connection(db_path) as conn:
        if status == "ok" and price is not None:
            conn.execute(
                """
                UPDATE tracked_urls
                SET last_price = ?, last_currency = ?, in_stock = ?, last_status = ?, last_error = NULL, last_checked_at = ?
                WHERE id = ?
                """,
                (
                    float(price),
                    currency or "EUR",
                    1 if in_stock else 0,
                    status,
                    ts,
                    tracked_url_id,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE tracked_urls
                SET last_status = ?, last_error = ?, last_checked_at = ?
                WHERE id = ?
                """,
                (status, error, ts, tracked_url_id),
            )


def insert_price_history(
    tracked_url_id: int,
    price: float,
    in_stock: bool,
    checked_at: Optional[datetime] = None,
    db_path: Optional[str] = None,
) -> int:
    ts = to_iso_utc(checked_at or utc_now())
    with get_connection(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO price_history (tracked_url_id, price, in_stock, checked_at)
            VALUES (?, ?, ?, ?)
            """,
            (tracked_url_id, float(price), 1 if in_stock else 0, ts),
        )
        return int(cur.lastrowid)


def get_price_history_for_url(
    tracked_url_id: int,
    since_dt: Optional[datetime] = None,
    until_dt: Optional[datetime] = None,
    exclude_history_id: Optional[int] = None,
    positive_only: bool = False,
    db_path: Optional[str] = None,
) -> list[dict[str, Any]]:
    clauses = ["tracked_url_id = ?"]
    params: list[Any] = [tracked_url_id]
    if positive_only:
        clauses.append("price > 0")
    if exclude_history_id is not None:
        clauses.append("id != ?")
        params.append(exclude_history_id)

    where_sql = " AND ".join(clauses)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT * FROM price_history
            WHERE {where_sql}
            ORDER BY checked_at DESC, id DESC
            """,
            params,
        ).fetchall()

    results: list[dict[str, Any]] = []
    for row in rows:
        dt = parse_iso_utc(row["checked_at"])
        if since_dt is not None and dt < since_dt:
            continue
        if until_dt is not None and dt > until_dt:
            continue
        results.append(
            {
                "id": row["id"],
                "tracked_url_id": row["tracked_url_id"],
                "price": float(row["price"]),
                "in_stock": bool(row["in_stock"]),
                "checked_at": row["checked_at"],
            }
        )
    return results


def get_last_alert_for_url(tracked_url_id: int, db_path: Optional[str] = None) -> Optional[dict[str, Any]]:
    with get_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT * FROM alerts_sent
            WHERE tracked_url_id = ?
            ORDER BY sent_at DESC, id DESC
            LIMIT 1
            """,
            (tracked_url_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "tracked_url_id": row["tracked_url_id"],
            "trigger_type": row["trigger_type"],
            "price": float(row["price"]),
            "reference_price": float(row["reference_price"]),
            "sent_at": row["sent_at"],
        }


def insert_alert_sent(
    tracked_url_id: int,
    trigger_type: str,
    price: float,
    reference_price: float,
    sent_at: Optional[datetime] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    ts = to_iso_utc(sent_at or utc_now())
    with get_connection(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO alerts_sent (tracked_url_id, trigger_type, price, reference_price, sent_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (tracked_url_id, trigger_type, float(price), float(reference_price), ts),
        )
        alert_id = int(cur.lastrowid)
    return {
        "id": alert_id,
        "tracked_url_id": tracked_url_id,
        "trigger_type": trigger_type,
        "price": float(price),
        "reference_price": float(reference_price),
        "sent_at": ts,
    }


def _compute_median_14d_from_rows(
    rows: list[sqlite3.Row],
    since_dt: datetime,
    now_dt: datetime,
) -> Optional[float]:
    prices_14d: list[float] = []
    for row in rows:
        price = float(row["price"])
        if price <= 0:
            continue
        dt = parse_iso_utc(row["checked_at"])
        if since_dt <= dt <= now_dt:
            prices_14d.append(price)
    if not prices_14d:
        return None
    return round(float(statistics.median(prices_14d)), 2)


def list_products_with_metrics(
    db_path: Optional[str] = None,
    now: Optional[datetime] = None,
) -> list[dict[str, Any]]:
    now_dt = now or utc_now()
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    since_dt = now_dt - timedelta(days=14)

    with get_connection(db_path) as conn:
        p_rows = conn.execute("SELECT * FROM products ORDER BY id DESC").fetchall()
        u_rows = conn.execute("SELECT * FROM tracked_urls ORDER BY id ASC").fetchall()
        h_rows = conn.execute(
            "SELECT tracked_url_id, price, checked_at FROM price_history WHERE price > 0 ORDER BY checked_at DESC, id DESC"
        ).fetchall()
        alert_counts_rows = conn.execute(
            """
            SELECT tu.product_id, COUNT(a.id) AS cnt
            FROM alerts_sent a
            JOIN tracked_urls tu ON tu.id = a.tracked_url_id
            GROUP BY tu.product_id
            """
        ).fetchall()

    history_by_url: dict[int, list[sqlite3.Row]] = {}
    for row in h_rows:
        history_by_url.setdefault(int(row["tracked_url_id"]), []).append(row)

    alert_counts = {int(r["product_id"]): int(r["cnt"]) for r in alert_counts_rows}

    urls_by_product: dict[int, list[dict[str, Any]]] = {}
    for row in u_rows:
        url_dict = _row_to_url_dict(row)
        median_14d = _compute_median_14d_from_rows(
            history_by_url.get(url_dict["id"], []),
            since_dt,
            now_dt,
        )
        pct_delta: Optional[float] = None
        if url_dict["last_price"] is not None and median_14d and median_14d > 0:
            pct_delta = round(((url_dict["last_price"] - median_14d) / median_14d) * 100.0, 2)
        url_dict["median_14d"] = median_14d
        url_dict["pct_delta"] = pct_delta
        urls_by_product.setdefault(url_dict["product_id"], []).append(url_dict)

    products: list[dict[str, Any]] = []
    for p_row in p_rows:
        product = _row_to_product_dict(p_row, urls_by_product.get(int(p_row["id"]), []))
        urls = product["urls"]

        in_stock_priced = [
            u for u in urls
            if u["in_stock"] and u["last_price"] is not None and u["last_price"] > 0
        ]
        all_priced = [
            u for u in urls
            if u["last_price"] is not None and u["last_price"] > 0
        ]

        best_url: Optional[dict[str, Any]] = None
        if in_stock_priced:
            best_url = min(in_stock_priced, key=lambda u: u["last_price"])
        ref_url = best_url or (min(all_priced, key=lambda u: u["last_price"]) if all_priced else None)

        checked_urls = [u for u in urls if u["last_checked_at"] is not None]
        if in_stock_priced:
            stock_state = "in_stock"
        elif any(u["last_status"] == "ok" for u in urls):
            stock_state = "out_of_stock"
        else:
            stock_state = "unchecked"

        statuses = {u["last_status"] for u in urls if u["last_status"] is not None}
        if not statuses:
            rollup_status = "pending"
            rollup_error = None
        elif "ok" in statuses:
            rollup_status = "ok"
            # Preserve an error summary tooltip if another URL on this product is failing.
            failing = [u for u in urls if u["last_status"] in ("blocked", "parse_error") and u["last_error"]]
            rollup_error = f"{failing[0]['store_name']}: {failing[0]['last_error']}" if failing else None
        elif "parse_error" in statuses:
            rollup_status = "parse_error"
            failing = [u for u in urls if u["last_status"] == "parse_error" and u["last_error"]]
            rollup_error = failing[0]["last_error"] if failing else None
        else:
            rollup_status = "blocked"
            failing = [u for u in urls if u["last_status"] == "blocked" and u["last_error"]]
            rollup_error = failing[0]["last_error"] if failing else None

        last_checked_at = None
        if checked_urls:
            last_checked_at = max(checked_urls, key=lambda u: parse_iso_utc(u["last_checked_at"]))["last_checked_at"]

        product["best_in_stock_price"] = best_url["last_price"] if best_url else None
        product["best_currency"] = (
            best_url["last_currency"] if best_url else (ref_url["last_currency"] if ref_url else "EUR")
        ) or "EUR"
        product["best_store_name"] = best_url["store_name"] if best_url else None
        product["median_14d"] = ref_url["median_14d"] if ref_url else None
        product["pct_delta"] = ref_url["pct_delta"] if ref_url else None
        product["in_stock"] = bool(in_stock_priced)
        product["stock_state"] = stock_state
        product["status"] = rollup_status
        product["last_error"] = rollup_error
        product["last_checked_at"] = last_checked_at
        product["alert_count"] = alert_counts.get(product["id"], 0)
        products.append(product)

    return products


def get_product_history_and_alerts(product_id: int, db_path: Optional[str] = None) -> Optional[dict[str, Any]]:
    product = get_product(product_id, db_path=db_path)
    if product is None:
        return None

    with get_connection(db_path) as conn:
        url_ids = [u["id"] for u in product["urls"]]
        series: list[dict[str, Any]] = []
        for u in product["urls"]:
            h_rows = conn.execute(
                """
                SELECT id, price, in_stock, checked_at
                FROM price_history
                WHERE tracked_url_id = ?
                ORDER BY checked_at ASC, id ASC
                """,
                (u["id"],),
            ).fetchall()
            series.append(
                {
                    "tracked_url_id": u["id"],
                    "store_name": u["store_name"],
                    "url": u["url"],
                    "last_price": u["last_price"],
                    "last_currency": u["last_currency"] or "EUR",
                    "in_stock": u["in_stock"],
                    "last_status": u["last_status"],
                    "last_error": u["last_error"],
                    "points": [
                        {
                            "id": r["id"],
                            "price": float(r["price"]),
                            "in_stock": bool(r["in_stock"]),
                            "checked_at": r["checked_at"],
                        }
                        for r in h_rows
                    ],
                }
            )

        alerts: list[dict[str, Any]] = []
        if url_ids:
            placeholders = ",".join("?" for _ in url_ids)
            a_rows = conn.execute(
                f"""
                SELECT a.id, a.tracked_url_id, a.trigger_type, a.price, a.reference_price, a.sent_at,
                       tu.store_name, tu.url, tu.last_currency
                FROM alerts_sent a
                JOIN tracked_urls tu ON tu.id = a.tracked_url_id
                WHERE a.tracked_url_id IN ({placeholders})
                ORDER BY a.sent_at DESC, a.id DESC
                LIMIT 50
                """,
                url_ids,
            ).fetchall()
            alerts = [
                {
                    "id": r["id"],
                    "tracked_url_id": r["tracked_url_id"],
                    "store_name": r["store_name"],
                    "url": r["url"],
                    "currency": r["last_currency"] or "EUR",
                    "trigger_type": r["trigger_type"],
                    "price": float(r["price"]),
                    "reference_price": float(r["reference_price"]),
                    "sent_at": r["sent_at"],
                }
                for r in a_rows
            ]

    return {
        "product": product,
        "series": series,
        "alerts": alerts,
    }


def get_dashboard_counts(db_path: Optional[str] = None) -> dict[str, int]:
    with get_connection(db_path) as conn:
        active_products = conn.execute("SELECT COUNT(*) FROM products WHERE active = 1").fetchone()[0]
        total_products = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        total_urls = conn.execute("SELECT COUNT(*) FROM tracked_urls").fetchone()[0]
        total_alerts = conn.execute("SELECT COUNT(*) FROM alerts_sent").fetchone()[0]
        attention_urls = conn.execute(
            "SELECT COUNT(*) FROM tracked_urls WHERE last_status IN ('blocked', 'parse_error')"
        ).fetchone()[0]
    return {
        "active_products": int(active_products),
        "total_products": int(total_products),
        "total_urls": int(total_urls),
        "total_alerts": int(total_alerts),
        "attention_urls": int(attention_urls),
    }
