"""Automated pytest suite for PriceDropTracker ES (v2 Cloud Edition)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import alerts
import database as db
import discovery
import notifier
import scraper
import state_runner


# ---------------------------------------------------------------------------
# 1. EU / US Price Parsing
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1.299,99 €", 1299.99),
        ("89,90", 89.9),
        ("€ 1.234.567,89", 1234567.89),
        ("1 299,99 €", 1299.99),
        ("1\u00a0299,99 €", 1299.99),
        ("49,- €", 49.0),
        ("49,-- €", 49.0),
        ("1.299 €", 1299.0),
        ("1,299.99", 1299.99),
        ("$89.90", 89.9),
        ("USD 1,234,567.89", 1234567.89),
        ("$1,299", 1299.0),
        ("£45.50", 45.5),
        ("CHF 1'299.95", 1299.95),
        ("Only 2 left in stock - €89,90", 89.9),
        ("Save 20% today! Now $149.99", 149.99),
        (199.95, 199.95),
        (250, 250.0),
        ("0.50", 0.5),
        ("Call for price", None),
        ("", None),
        (None, None),
        (True, None),
    ],
)
def test_parse_price_formats(raw, expected):
    result = scraper.parse_price(raw)
    if expected is None:
        assert result is None
    else:
        assert result == pytest.approx(expected, abs=1e-4)


# ---------------------------------------------------------------------------
# 2. JSON-LD, Meta, CSS Selector, Store Adapters & Block Detection
# ---------------------------------------------------------------------------

def test_json_ld_standard_product_offer():
    html = """
    <html><head>
    <script type="application/ld+json">
    {
      "@context": "https://schema.org/",
      "@type": "Product",
      "name": "Test Headphones",
      "offers": {
        "@type": "Offer",
        "price": "199,90",
        "priceCurrency": "EUR",
        "availability": "https://schema.org/InStock"
      }
    }
    </script>
    </head><body></body></html>
    """
    res = scraper.extract_price_from_html(html)
    assert res is not None
    assert res.source == "json-ld"
    assert res.price == pytest.approx(199.90)
    assert res.currency == "EUR"
    assert res.in_stock is True


def test_json_ld_graph_aggregate_offer():
    html = """
    <html><head>
    <script type="application/ld+json">
    {
      "@context": "https://schema.org",
      "@graph": [
        {"@type": "WebSite", "name": "Example Store"},
        {
          "@type": "Product",
          "name": "Mechanical Keyboard",
          "offers": {
            "@type": "AggregateOffer",
            "lowPrice": "129.99",
            "highPrice": "179.99",
            "priceCurrency": "USD",
            "availability": "https://schema.org/InStock"
          }
        }
      ]
    }
    </script>
    </head><body></body></html>
    """
    res = scraper.extract_price_from_html(html)
    assert res is not None
    assert res.source == "json-ld"
    assert res.price == pytest.approx(129.99)
    assert res.currency == "USD"
    assert res.in_stock is True


def test_json_ld_out_of_stock_filtering_picks_lowest_in_stock():
    html = """
    <html><head>
    <script type="application/ld+json">
    {
      "@context": "https://schema.org",
      "@type": "Product",
      "name": "Monitor",
      "offers": [
        {"@type": "Offer", "price": "299.00", "priceCurrency": "EUR", "availability": "https://schema.org/OutOfStock"},
        {"@type": "Offer", "price": "349.00", "priceCurrency": "EUR", "availability": "https://schema.org/InStock"},
        {"@type": "Offer", "price": "329.50", "priceCurrency": "EUR", "availability": "https://schema.org/InStock"}
      ]
    }
    </script>
    </head><body></body></html>
    """
    res = scraper.extract_price_from_html(html)
    assert res is not None
    assert res.price == pytest.approx(329.50)
    assert res.in_stock is True


def test_json_ld_all_offers_out_of_stock():
    html = """
    <html><head>
    <script type="application/ld+json">
    {
      "@context": "https://schema.org",
      "@type": "Product",
      "name": "Rare GPU",
      "offers": [
        {"@type": "Offer", "price": "799.00", "priceCurrency": "EUR", "availability": "https://schema.org/OutOfStock"},
        {"@type": "Offer", "price": "750.00", "priceCurrency": "EUR", "availability": "https://schema.org/SoldOut"}
      ]
    }
    </script>
    </head><body></body></html>
    """
    res = scraper.extract_price_from_html(html)
    assert res is not None
    assert res.price == pytest.approx(750.00)
    assert res.in_stock is False


# ---------------------------------------------------------------------------
# 3. SQLite Legacy Alert Rules (14d median, target price, 24h cooldown)
# ---------------------------------------------------------------------------

def _seed_sqlite_product(tmp_path: Path, target_price=None, drop_threshold_pct=15.0):
    db_file = str(tmp_path / "test.db")
    db.init_db(db_file)
    product = db.create_product(
        name="Test SSD",
        target_price=target_price,
        drop_threshold_pct=drop_threshold_pct,
        check_interval_min=30,
        urls=[{"url": "https://store.example/ssd", "store_name": "store.example"}],
        db_path=db_file,
    )
    return db_file, product, product["urls"][0]


def test_sqlite_14d_median_and_cooldown(tmp_path):
    db_file, product, tracked_url = _seed_sqlite_product(tmp_path, target_price=None, drop_threshold_pct=15.0)
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone.utc)
    db.insert_price_history(tracked_url["id"], 500.0, True, now - timedelta(days=20), db_path=db_file)
    db.insert_price_history(tracked_url["id"], 95.0, True, now - timedelta(days=10), db_path=db_file)
    db.insert_price_history(tracked_url["id"], 100.0, True, now - timedelta(days=5), db_path=db_file)
    db.insert_price_history(tracked_url["id"], 120.0, True, now - timedelta(days=2), db_path=db_file)

    assert alerts.compute_14d_reference_price(db_file, tracked_url["id"], now=now) == pytest.approx(100.0)
    assert alerts.evaluate_alert_for_scrape(db_file, product, tracked_url, 86.0, True, now=now) is None
    assert alerts.evaluate_alert_for_scrape(db_file, product, tracked_url, 70.0, False, now=now) is None

    first = alerts.evaluate_alert_for_scrape(db_file, product, tracked_url, 85.0, True, now=now)
    assert first is not None
    assert first["trigger_type"] == "pct_drop"

    # Suppressed inside 24h when < 2% lower
    assert alerts.evaluate_alert_for_scrape(db_file, product, tracked_url, 84.0, True, now=now + timedelta(hours=2)) is None
    # Bypassed inside 24h when >= 2% lower (85 * 0.98 = 83.3)
    bypass = alerts.evaluate_alert_for_scrape(db_file, product, tracked_url, 83.0, True, now=now + timedelta(hours=4))
    assert bypass is not None
    assert bypass["price"] == pytest.approx(83.0)


# ---------------------------------------------------------------------------
# 4. v2 Spanish Multi-Store Discovery & Relevance Filtering
# ---------------------------------------------------------------------------

def test_is_relevant_product_match():
    q = "Samsung 990 PRO 2TB"
    assert discovery.is_relevant_product_match(q, "Disco Duro SSD Samsung 990 PRO 2TB NVMe PCIe 4.0 M.2") is True
    assert discovery.is_relevant_product_match(q, "Samsung 990 PRO 2 TB Interno SSD") is True
    assert discovery.is_relevant_product_match(q, "Samsung 990 PRO 1TB NVMe M.2 SSD") is False
    assert discovery.is_relevant_product_match(q, "Disipador Heatsink para Samsung 990 PRO 2TB") is False
    assert discovery.is_relevant_product_match(q, "Caja externa M.2 NVMe para SSD hasta 2TB") is False


def test_dedupe_and_filter_outliers():
    offers = [
        discovery.DiscoveredOffer("Amazon.es", "SSD 2TB", "https://amazon.es/a", 159.99),
        discovery.DiscoveredOffer("Amazon.es", "SSD 2TB cheaper", "https://amazon.es/b", 149.99),
        discovery.DiscoveredOffer("Coolmod", "SSD 2TB", "https://coolmod.com/a", 154.90),
        discovery.DiscoveredOffer("Neobyte.es", "SSD 2TB", "https://neobyte.es/a", 152.00),
        discovery.DiscoveredOffer("FakeStore", "Heatsink €9.99", "https://fake.es/a", 9.99),
        discovery.DiscoveredOffer("OutStore", "SSD OOS", "https://oos.es/a", 110.00, in_stock=False),
    ]
    cleaned = discovery.dedupe_and_filter_outliers(offers)
    assert [o.store_name for o in cleaned] == ["Amazon.es", "Neobyte.es", "Coolmod"]
    assert cleaned[0].price == pytest.approx(149.99)


def test_parse_amazon_es_results():
    html = """
    <html><body>
      <div data-component-type="s-search-result">
        <h2><a href="/dp/B0B9C4DKKG?tag=abc"><span>Samsung 990 PRO 2TB SSD NVMe M.2 PCIe 4.0</span></a></h2>
        <span class="a-price"><span class="a-offscreen">149,99 €</span></span>
      </div>
      <div data-component-type="s-search-result">
        <h2><a href="/dp/B0OTHER1TB"><span>Samsung 990 PRO 1TB SSD NVMe M.2</span></a></h2>
        <span class="a-price"><span class="a-offscreen">99,99 €</span></span>
      </div>
      <div data-component-type="s-search-result">
        <h2><a href="/dp/B0HEATSINK"><span>Disipador para Samsung 990 PRO 2TB</span></a></h2>
        <span class="a-price"><span class="a-offscreen">12,99 €</span></span>
      </div>
    </body></html>
    """
    offers = discovery.parse_amazon_es_results(html, "Samsung 990 PRO 2TB")
    assert len(offers) == 1
    assert offers[0].store_name == "Amazon.es"
    assert offers[0].price == pytest.approx(149.99)
    assert offers[0].url == "https://www.amazon.es/dp/B0B9C4DKKG"


def test_search_product_everywhere_aggregates_and_filters(monkeypatch):
    monkeypatch.setattr(
        discovery,
        "search_amazon_es",
        lambda q, timeout=12: [discovery.DiscoveredOffer("Amazon.es", f"{q} SSD", "https://amazon.es/dp/1", 155.0)],
    )
    monkeypatch.setattr(
        discovery,
        "search_neobyte_es",
        lambda q, timeout=12: [discovery.DiscoveredOffer("Neobyte.es", f"{q} SSD", "https://neobyte.es/1", 145.0)],
    )
    monkeypatch.setattr(discovery, "search_coolmod_es", lambda q, timeout=12: (_ for _ in ()).throw(RuntimeError("blocked")))
    monkeypatch.setattr(discovery, "search_alternate_es", lambda q, timeout=12: [])
    monkeypatch.setattr(discovery, "search_mediamarkt_and_pccomponentes", lambda q, timeout=12: [])
    monkeypatch.setattr(
        discovery,
        "search_spanish_web_fallback",
        lambda q, existing_stores, timeout=10: [
            discovery.DiscoveredOffer("Coolmod", f"{q} SSD", "https://coolmod.com/1", 152.0)
        ],
    )

    found = discovery.search_product_everywhere("Samsung 990 PRO 2TB")
    assert [o.store_name for o in found] == ["Neobyte.es", "Coolmod", "Amazon.es"]
    assert found[0].price == pytest.approx(145.0)


# ---------------------------------------------------------------------------
# 5. Zero-SMTP Resend Email Notifier
# ---------------------------------------------------------------------------

def test_resend_notifier_sends_expected_payload(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "re_test_123")
    monkeypatch.setenv("ALERT_EMAIL_TO", "user@example.com")
    captured = {}

    def _fake_post(url, headers=None, json=None, timeout=15.0):
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        resp = MagicMock()
        resp.status_code = 200
        resp.text = '{"id": "email_1"}'
        return resp

    monkeypatch.setattr(notifier.httpx, "post", _fake_post)

    res = notifier.notify_price_alert(
        product_name="Samsung 990 PRO 2TB",
        best_store="Amazon.es",
        buy_url="https://www.amazon.es/dp/B0B9C4DKKG",
        new_price=134.99,
        currency="EUR",
        trigger_type="target_price",
        reference_price=140.0,
        all_offers=[
            {"store_name": "Amazon.es", "url": "https://www.amazon.es/dp/B0B9C4DKKG", "price": 134.99, "currency": "EUR"},
            {"store_name": "Neobyte.es", "url": "https://www.neobyte.es/1", "price": 145.00, "currency": "EUR"},
        ],
    )
    assert res["email"]["sent"] is True
    assert captured["url"] == "https://api.resend.com/emails"
    assert captured["headers"]["Authorization"] == "Bearer re_test_123"
    assert captured["json"]["to"] == ["user@example.com"]
    assert "Amazon.es" in captured["json"]["subject"]
    assert "€134.99" in captured["json"]["html"]


def test_resend_notifier_unconfigured(monkeypatch):
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    monkeypatch.delenv("ALERT_EMAIL_TO", raising=False)
    res = notifier.send_test_notification()
    assert res["ok"] is False
    assert res["configured"] is False


# ---------------------------------------------------------------------------
# 6. Cloud JSON State Runner & Concurrent-Edit Safe Merge
# ---------------------------------------------------------------------------

def test_state_runner_check_alert_cooldown_and_merge(tmp_path, monkeypatch):
    state_file = tmp_path / "state.json"
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone.utc)
    initial_state = {
        "version": 2,
        "last_run_at": None,
        "products": [
            {
                "id": "p_1",
                "name": "Samsung 990 PRO 2TB",
                "query": "Samsung 990 PRO 2TB",
                "target_price": 140.0,
                "drop_threshold_pct": 15.0,
                "active": True,
                "status": "searching",
                "price_history": [
                    {"checked_at": state_runner.to_iso_utc(now - timedelta(days=10)), "best_price": 180.0, "offers": []},
                    {"checked_at": state_runner.to_iso_utc(now - timedelta(days=6)), "best_price": 175.0, "offers": []},
                    {"checked_at": state_runner.to_iso_utc(now - timedelta(days=2)), "best_price": 170.0, "offers": []},
                ],
                "alerts_sent": [],
            }
        ],
    }
    state_runner.save_state(initial_state, state_file)

    monkeypatch.setattr(
        state_runner.discovery,
        "search_product_everywhere",
        lambda q: [
            discovery.DiscoveredOffer("Amazon.es", q, "https://amazon.es/dp/1", 135.0),
            discovery.DiscoveredOffer("Coolmod", q, "https://coolmod.com/1", 142.0),
        ],
    )
    notified = []
    monkeypatch.setattr(
        state_runner.notifier,
        "notify_price_alert",
        lambda **kwargs: (notified.append(kwargs), {"email": {"sent": True}})[1],
    )

    payload = state_runner.check_all_products(state_file, now=now, send_notifications=True)
    assert len(notified) == 1
    assert notified[0]["best_store"] == "Amazon.es"
    assert payload["results"]["p_1"]["new_alert"]["trigger_type"] == "target_price"

    # Simulate user adding a second product from the UI while GitHub Actions was scraping!
    concurrent_state = state_runner.load_state(state_file)
    concurrent_state["products"].append(
        {"id": "p_2", "name": "RTX 4070 Super", "query": "RTX 4070 Super", "active": True, "status": "searching"}
    )
    state_runner.save_state(concurrent_state, state_file)

    merged = state_runner.apply_results_to_state(payload, state_file)
    ids = [p["id"] for p in merged["products"]]
    assert ids == ["p_1", "p_2"]
    p1 = merged["products"][0]
    assert p1["best_price"] == pytest.approx(135.0)
    assert len(p1["price_history"]) == 4
    assert len(p1["alerts_sent"]) == 1

    # Run again 2 hours later at 134.0 (< 2% lower) -> cooldown suppresses alert
    second = state_runner.check_all_products(state_file, now=now + timedelta(hours=2), send_notifications=True)
    assert second["results"]["p_1"]["new_alert"] is None
    assert len(notified) == 1
