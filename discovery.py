"""Automatic multi-store product discovery for Spanish online retailers (EUR)."""

from __future__ import annotations

import json
import re
import statistics
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, quote_plus, urljoin, urlparse

from bs4 import BeautifulSoup

import scraper

try:
    from curl_cffi import requests as cffi_requests
except ImportError:  # pragma: no cover
    cffi_requests = None


ES_DESKTOP_HEADERS: dict[str, str] = {
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,image/apng,*/*;q=0.8"
    ),
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.7",
    "Accept-Encoding": "gzip, deflate, br",
    "Upgrade-Insecure-Requests": "1",
    "Cache-Control": "max-age=0",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
}

_ACCESSORY_TERMS: tuple[str, ...] = (
    "funda",
    "carcasa",
    "protector",
    "cable",
    "adaptador",
    "soporte",
    "caja externa",
    "enclosure",
    "disipador para",
    "heatsink for",
    "case for",
    "cover for",
    "tornillos",
    "pegatina",
    "bolsa",
    "maletin",
    "estuche",
)

_FILLER_WORDS: set[str] = {
    "con",
    "para",
    "por",
    "los",
    "las",
    "del",
    "the",
    "for",
    "with",
    "and",
    "disco",
    "duro",
    "interno",
    "solid",
    "state",
    "drive",
}

_CAPACITY_RE = re.compile(r"\b(\d+(?:tb|gb))\b")
_UNIT_SPACE_RE = re.compile(r"(\d+)\s*(tb|gb|mb|mhz|ghz|hz)\b")
_UP_TO_CAPACITY_RE = re.compile(r"\b(?:hasta|up to)\s+(\d+(?:tb|gb))\b")
_ACCESSORY_FOR_RE = re.compile(r"\b(?:disipador|heatsink|cooler|ventilador|kit|base|dock|docking)\b.{0,24}\b(?:para|for)\b")
_WORD_TOKEN_RE = re.compile(r"[a-z0-9]+")

TARGET_RETAIL_DOMAINS: dict[str, str] = {
    "amazon.es": "Amazon.es",
    "pccomponentes.com": "PcComponentes",
    "mediamarkt.es": "MediaMarkt ES",
    "coolmod.com": "Coolmod",
    "alternate.es": "Alternate.es",
    "neobyte.es": "Neobyte.es",
    "ldlc.com": "LDLC",
    "fnac.es": "Fnac.es",
    "elcorteingles.es": "El Corte Ingles",
    "idealo.es": "Idealo.es",
}


@dataclass(frozen=True)
class DiscoveredOffer:
    store_name: str
    title: str
    url: str
    price: float
    currency: str = "EUR"
    in_stock: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "store_name": self.store_name,
            "title": self.title,
            "url": self.url,
            "price": round(float(self.price), 2),
            "currency": self.currency,
            "in_stock": bool(self.in_stock),
        }


def normalize_for_match(text: str) -> str:
    """Lowercase, strip accents, and normalize unit spacing for robust matching."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    ascii_text = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    lowered = ascii_text.lower()
    lowered = _UNIT_SPACE_RE.sub(r"\1\2", lowered)
    lowered = re.sub(r"\s+", " ", lowered).strip()
    return lowered


def is_relevant_product_match(query: str, candidate_title: str) -> bool:
    """Return True if candidate_title matches the requested product and capacity."""
    norm_query = normalize_for_match(query)
    norm_title = normalize_for_match(candidate_title)
    if not norm_query or not norm_title:
        return False

    # Reject accessories unless the user explicitly searched for them.
    for term in _ACCESSORY_TERMS:
        if term in norm_title and term not in norm_query:
            return False
    if _ACCESSORY_FOR_RE.search(norm_title) and not _ACCESSORY_FOR_RE.search(norm_query):
        if "disipador" not in norm_query and "heatsink" not in norm_query:
            return False

    query_tokens = _WORD_TOKEN_RE.findall(norm_query)
    title_tokens = set(_WORD_TOKEN_RE.findall(norm_title))

    # Every model/capacity token containing a digit (len >= 2) must appear in title.
    digit_tokens = [tok for tok in query_tokens if len(tok) >= 2 and any(ch.isdigit() for ch in tok)]
    for tok in digit_tokens:
        if tok not in title_tokens:
            return False

    # Conflicting storage capacity guard (e.g. reject 1TB when searching 2TB).
    query_caps = set(_CAPACITY_RE.findall(norm_query))
    if query_caps:
        title_caps = set(_CAPACITY_RE.findall(norm_title))
        # Reject if the requested capacity only appears after "hasta" / "up to".
        up_to_caps = set(_UP_TO_CAPACITY_RE.findall(norm_title))
        for q_cap in query_caps:
            if q_cap in up_to_caps:
                # Only allow if q_cap also appears standalone outside the "hasta X" phrase.
                stripped = _UP_TO_CAPACITY_RE.sub(" ", norm_title)
                if q_cap not in set(_CAPACITY_RE.findall(stripped)):
                    return False
        if title_caps and not query_caps.issubset(title_caps):
            return False

    # Non-digit keyword overlap check (>= 60%).
    words = [tok for tok in query_tokens if len(tok) >= 3 and not any(ch.isdigit() for ch in tok) and tok not in _FILLER_WORDS]
    if words:
        matches = sum(1 for w in words if w in title_tokens or w in norm_title)
        if matches / len(words) < 0.6:
            return False

    return True


def dedupe_and_filter_outliers(offers: list[DiscoveredOffer]) -> list[DiscoveredOffer]:
    """Keep valid in-stock offers, deduplicate by store (lowest price), drop outliers, sort asc."""
    valid = [o for o in offers if o.in_stock and o.price is not None and o.price > 0]
    if not valid:
        return []

    best_by_store: dict[str, DiscoveredOffer] = {}
    for offer in valid:
        key = offer.store_name.strip().lower()
        existing = best_by_store.get(key)
        if existing is None or offer.price < existing.price:
            best_by_store[key] = offer

    deduped = list(best_by_store.values())
    if len(deduped) >= 3:
        med = statistics.median([o.price for o in deduped])
        low_bound = med * 0.35
        high_bound = med * 3.0
        filtered = [o for o in deduped if low_bound <= o.price <= high_bound]
        if filtered:
            deduped = filtered

    deduped.sort(key=lambda o: o.price)
    return deduped


def _fetch_html(url: str, timeout: int = 12) -> Optional[str]:
    if cffi_requests is None:
        return None
    try:
        resp = cffi_requests.get(
            url,
            impersonate="chrome",
            headers=ES_DESKTOP_HEADERS,
            timeout=timeout,
            allow_redirects=True,
        )
        status = int(getattr(resp, "status_code", 0) or 0)
        headers = dict(getattr(resp, "headers", {}) or {})
        html = getattr(resp, "text", "") or ""
        if status >= 400 or status == 0:
            return None
        if scraper.is_blocked_response(status, headers, html) is not None:
            return None
        return html
    except Exception:
        return None


def _make_soup(html: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(html, "lxml")
    except Exception:
        return BeautifulSoup(html, "html.parser")


def _clean_amazon_url(raw_href: str) -> str:
    full = urljoin("https://www.amazon.es", raw_href)
    m = re.search(r"(/dp/[A-Z0-9]{10})", full)
    if m:
        return f"https://www.amazon.es{m.group(1)}"
    parsed = urlparse(full)
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"


def _extract_store_label_from_url(url: str) -> Optional[str]:
    host = (urlparse(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    for domain, label in TARGET_RETAIL_DOMAINS.items():
        if host == domain or host.endswith("." + domain):
            return label
    return None


def search_amazon_es(query: str, timeout: int = 12) -> list[DiscoveredOffer]:
    search_url = f"https://www.amazon.es/s?k={quote_plus(query)}"
    html = _fetch_html(search_url, timeout=timeout)
    if not html:
        return []
    return parse_amazon_es_results(html, query)


def parse_amazon_es_results(html: str, query: str) -> list[DiscoveredOffer]:
    soup = _make_soup(html)
    offers: list[DiscoveredOffer] = []
    cards = soup.select('div[data-component-type="s-search-result"]')
    for card in cards:
        title_el = card.select_one("h2 span") or card.select_one("h2")
        if not title_el:
            continue
        title = title_el.get_text(" ", strip=True)
        if not is_relevant_product_match(query, title):
            continue

        link_el = card.select_one("h2 a[href]") or card.select_one('a.a-link-normal[href*="/dp/"]')
        if not link_el or not link_el.get("href"):
            continue
        url = _clean_amazon_url(link_el["href"])

        price_val: Optional[float] = None
        offscreen = card.select_one(".a-price .a-offscreen")
        if offscreen:
            price_val = scraper.parse_price(offscreen.get_text(" ", strip=True))
        if price_val is None:
            whole = card.select_one(".a-price-whole")
            frac = card.select_one(".a-price-fraction")
            if whole:
                w = re.sub(r"[^\d]", "", whole.get_text(strip=True))
                f = re.sub(r"[^\d]", "", frac.get_text(strip=True)) if frac else "00"
                if w:
                    price_val = scraper.parse_price(f"{w},{f}")
        if price_val is None or price_val <= 0:
            continue

        offers.append(
            DiscoveredOffer(
                store_name="Amazon.es",
                title=title,
                url=url,
                price=price_val,
                currency="EUR",
                in_stock=True,
            )
        )
    return offers


def search_neobyte_es(query: str, timeout: int = 12) -> list[DiscoveredOffer]:
    search_url = f"https://www.neobyte.es/buscar?controller=search&s={quote_plus(query)}"
    html = _fetch_html(search_url, timeout=timeout)
    if not html:
        return []
    return parse_neobyte_es_results(html, query)


def parse_neobyte_es_results(html: str, query: str) -> list[DiscoveredOffer]:
    soup = _make_soup(html)
    offers: list[DiscoveredOffer] = []
    for card in soup.select("article.product-miniature"):
        link_el = card.select_one(".product-title a[href]") or card.select_one("h2 a[href]") or card.select_one("h3 a[href]")
        if not link_el:
            continue
        title = link_el.get_text(" ", strip=True)
        if not is_relevant_product_match(query, title):
            continue
        url = urljoin("https://www.neobyte.es", link_el.get("href", ""))

        price_el = card.select_one('[itemprop="price"]') or card.select_one(".price")
        if not price_el:
            continue
        raw_price = price_el.get("content") or price_el.get_text(" ", strip=True)
        price_val = scraper.parse_price(raw_price)
        if price_val is None or price_val <= 0:
            continue

        offers.append(
            DiscoveredOffer(
                store_name="Neobyte.es",
                title=title,
                url=url,
                price=price_val,
                currency="EUR",
                in_stock=True,
            )
        )
    return offers


def search_coolmod_es(query: str, timeout: int = 12) -> list[DiscoveredOffer]:
    search_url = f"https://www.coolmod.com/?s={quote_plus(query)}"
    html = _fetch_html(search_url, timeout=timeout)
    if not html:
        return []
    return parse_coolmod_es_results(html, query)


def parse_coolmod_es_results(html: str, query: str) -> list[DiscoveredOffer]:
    soup = _make_soup(html)
    offers: list[DiscoveredOffer] = []
    cards = soup.select("article.product, .product-card, .product-item, .df-card, li.product")
    for card in cards:
        link_el = card.select_one("a[href]")
        title_el = card.select_one("h2, h3, .product-title, .card-title, .df-card__title") or link_el
        if not link_el or not title_el:
            continue
        title = title_el.get_text(" ", strip=True)
        if not is_relevant_product_match(query, title):
            continue
        url = urljoin("https://www.coolmod.com", link_el.get("href", ""))

        price_el = card.select_one(".price, .product-price, .df-card__price, [itemprop='price']")
        if not price_el:
            continue
        raw_price = price_el.get("content") or price_el.get_text(" ", strip=True)
        price_val = scraper.parse_price(raw_price)
        if price_val is None or price_val <= 0:
            continue

        offers.append(
            DiscoveredOffer(
                store_name="Coolmod",
                title=title,
                url=url,
                price=price_val,
                currency="EUR",
                in_stock=True,
            )
        )
    return offers


def search_alternate_es(query: str, timeout: int = 12) -> list[DiscoveredOffer]:
    search_url = f"https://www.alternate.es/listing.xhtml?q={quote_plus(query)}"
    html = _fetch_html(search_url, timeout=timeout)
    if not html:
        return []
    return parse_alternate_es_results(html, query)


def parse_alternate_es_results(html: str, query: str) -> list[DiscoveredOffer]:
    soup = _make_soup(html)
    offers: list[DiscoveredOffer] = []
    for card in soup.select("a.productBox[href], .productBox"):
        href = card.get("href") if card.name == "a" else (card.select_one("a[href]") or {}).get("href")
        if not href:
            continue
        title_el = card.select_one(".product-name, .name, h2, h3")
        title = title_el.get_text(" ", strip=True) if title_el else card.get_text(" ", strip=True)[:120]
        if not is_relevant_product_match(query, title):
            continue
        url = urljoin("https://www.alternate.es", href)

        price_el = card.select_one(".price, [itemprop='price']")
        if not price_el:
            continue
        raw_price = price_el.get("content") or price_el.get_text(" ", strip=True)
        price_val = scraper.parse_price(raw_price)
        if price_val is None or price_val <= 0:
            continue

        offers.append(
            DiscoveredOffer(
                store_name="Alternate.es",
                title=title,
                url=url,
                price=price_val,
                currency="EUR",
                in_stock=True,
            )
        )
    return offers


def _parse_json_ld_item_list(html: str, query: str, store_name: str, base_url: str) -> list[DiscoveredOffer]:
    soup = _make_soup(html)
    offers: list[DiscoveredOffer] = []
    scripts = soup.find_all("script", attrs={"type": re.compile(r"application/ld\+json", re.I)})
    for script in scripts:
        raw = (script.string or script.get_text() or "").strip()
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except Exception:
            continue
        nodes = scraper._flatten_json_ld(payload)
        for node in nodes:
            types = scraper._normalize_schema_types(node.get("@type"))
            if "itemlist" in types:
                for el in node.get("itemListElement") or []:
                    item = el.get("item") if isinstance(el, dict) else None
                    if not isinstance(item, dict):
                        continue
                    title = str(item.get("name") or "")
                    if not is_relevant_product_match(query, title):
                        continue
                    item_url = urljoin(base_url, str(item.get("url") or ""))
                    if not item_url:
                        continue
                    raw_offers = item.get("offers")
                    candidates = scraper._collect_offers_from_obj(raw_offers) if raw_offers else []
                    avail = [c for c in candidates if c[2] is not False and c[0] > 0]
                    if avail:
                        best_p, best_c, _ = min(avail, key=lambda c: c[0])
                        offers.append(
                            DiscoveredOffer(
                                store_name=store_name,
                                title=title,
                                url=item_url,
                                price=best_p,
                                currency=best_c or "EUR",
                                in_stock=True,
                            )
                        )
    return offers


def search_mediamarkt_and_pccomponentes(query: str, timeout: int = 12) -> list[DiscoveredOffer]:
    offers: list[DiscoveredOffer] = []
    targets = [
        ("MediaMarkt ES", "https://www.mediamarkt.es", f"https://www.mediamarkt.es/es/search.html?query={quote_plus(query)}"),
        ("PcComponentes", "https://www.pccomponentes.com", f"https://www.pccomponentes.com/buscar/?query={quote_plus(query)}"),
        ("Idealo.es", "https://www.idealo.es", f"https://www.idealo.es/resultados.html?q={quote_plus(query)}"),
    ]
    for store_name, base_url, url in targets:
        html = _fetch_html(url, timeout=timeout)
        if not html:
            continue
        found = _parse_json_ld_item_list(html, query, store_name, base_url)
        if found:
            offers.extend(found)
            continue

        soup = _make_soup(html)
        for card in soup.select("article, [data-test='mms-product-card'], [data-testid='product-card'], .sr-resultItemTile"):
            link_el = card.select_one("a[href]")
            title_el = card.select_one("h2, h3, [data-test='product-title'], .sr-productSummary__title") or link_el
            if not link_el or not title_el:
                continue
            title = title_el.get_text(" ", strip=True)
            if not is_relevant_product_match(query, title):
                continue
            item_url = urljoin(base_url, link_el.get("href", ""))
            price_el = card.select_one("[data-test='branded-price-whole-value'], .sr-detailedPriceInfo__price, [itemprop='price'], .price")
            if not price_el:
                continue
            price_val = scraper.parse_price(price_el.get("content") or price_el.get_text(" ", strip=True))
            if price_val is None or price_val <= 0:
                continue
            offers.append(
                DiscoveredOffer(
                    store_name=store_name,
                    title=title,
                    url=item_url,
                    price=price_val,
                    currency="EUR",
                    in_stock=True,
                )
            )
    return offers


def _unwrap_ddg_url(href: str) -> str:
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    if "duckduckgo.com" in (parsed.hostname or "") and parsed.path.startswith("/l/"):
        qs = parse_qs(parsed.query)
        if qs.get("uddg"):
            return qs["uddg"][0]
    return href


def search_spanish_web_fallback(
    query: str,
    existing_stores: set[str],
    timeout: int = 10,
    max_candidates: int = 5,
) -> list[DiscoveredOffer]:
    """Use DuckDuckGo HTML ES to discover additional Spanish retail product pages and scrape them."""
    site_filter = (
        "(site:amazon.es OR site:pccomponentes.com OR site:mediamarkt.es OR "
        "site:coolmod.com OR site:alternate.es OR site:neobyte.es OR "
        "site:ldlc.com OR site:fnac.es)"
    )
    ddg_url = f"https://html.duckduckgo.com/html/?q={quote_plus(f'{query} precio € {site_filter}')}&kl=es-es"
    html = _fetch_html(ddg_url, timeout=timeout)
    if not html:
        return []

    soup = _make_soup(html)
    candidates: list[tuple[str, str, str]] = []
    seen_stores = {s.lower() for s in existing_stores}

    for result in soup.select(".result"):
        link_el = result.select_one(".result__a[href]") or result.select_one("a[href]")
        if not link_el:
            continue
        target_url = _unwrap_ddg_url(link_el.get("href", ""))
        store_label = _extract_store_label_from_url(target_url)
        if not store_label or store_label.lower() in seen_stores:
            continue
        title = link_el.get_text(" ", strip=True)
        if not is_relevant_product_match(query, title):
            continue
        candidates.append((store_label, title, target_url))
        seen_stores.add(store_label.lower())
        if len(candidates) >= max_candidates:
            break

    offers: list[DiscoveredOffer] = []
    for store_label, title, target_url in candidates:
        try:
            outcome = scraper.scrape_url(target_url, timeout=timeout)
            if outcome.status == "ok" and outcome.price is not None and outcome.price > 0 and outcome.in_stock:
                offers.append(
                    DiscoveredOffer(
                        store_name=store_label,
                        title=title,
                        url=target_url,
                        price=outcome.price,
                        currency=outcome.currency or "EUR",
                        in_stock=True,
                    )
                )
        except Exception:
            continue
    return offers


def search_product_everywhere(query: str, timeout: int = 12) -> list[DiscoveredOffer]:
    """Search Spanish online stores and return deduped, outlier-filtered EUR offers sorted cheapest-first."""
    all_offers: list[DiscoveredOffer] = []
    providers: list[Callable[[], list[DiscoveredOffer]]] = [
        lambda: search_amazon_es(query, timeout=timeout),
        lambda: search_neobyte_es(query, timeout=timeout),
        lambda: search_coolmod_es(query, timeout=timeout),
        lambda: search_alternate_es(query, timeout=timeout),
        lambda: search_mediamarkt_and_pccomponentes(query, timeout=timeout),
    ]

    for provider in providers:
        try:
            found = provider()
            if found:
                all_offers.extend(found)
        except Exception:
            continue

    existing_stores = {o.store_name for o in all_offers}
    try:
        fallback_offers = search_spanish_web_fallback(query, existing_stores=existing_stores, timeout=10)
        if fallback_offers:
            all_offers.extend(fallback_offers)
    except Exception:
        pass

    return dedupe_and_filter_outliers(all_offers)
