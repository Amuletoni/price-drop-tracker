"""Extensible HTTP-first scraping and price extraction engine."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from bs4 import BeautifulSoup

try:
    from curl_cffi import requests as cffi_requests
except ImportError:  # pragma: no cover
    cffi_requests = None


DESKTOP_HEADERS: dict[str, str] = {
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,image/apng,*/*;q=0.8"
    ),
    "Accept-Language": "en-US,en;q=0.9,de;q=0.8",
    "Accept-Encoding": "gzip, deflate, br",
    "Upgrade-Insecure-Requests": "1",
    "Cache-Control": "max-age=0",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
}

_CURRENCY_MAP: list[tuple[str, str]] = [
    ("€", "EUR"),
    ("eur", "EUR"),
    ("£", "GBP"),
    ("gbp", "GBP"),
    ("chf", "CHF"),
    ("$", "USD"),
    ("usd", "USD"),
    ("¥", "JPY"),
    ("jpy", "JPY"),
    ("zł", "PLN"),
    ("pln", "PLN"),
]

_US_UK_CURRENCY_RE = re.compile(r"(\$|£|\bUSD\b|\bGBP\b)", re.IGNORECASE)
_CURRENCY_NEAR_RE = re.compile(r"(€|\$|£|¥|zł|\bEUR\b|\bUSD\b|\bGBP\b|\bCHF\b|\bJPY\b|\bPLN\b)", re.IGNORECASE)
_NUMBER_CLUSTER_RE = re.compile(r"\d+(?:[.,'\u2019 ]\d+)*")

_OUT_OF_STOCK_TOKENS = (
    "outofstock",
    "out_of_stock",
    "out of stock",
    "soldout",
    "sold_out",
    "sold out",
    "discontinued",
    "currently unavailable",
    "nicht auf lager",
    "ausverkauft",
)

_IN_STOCK_TOKENS = (
    "instock",
    "in_stock",
    "in stock",
    "limitedavailability",
    "onlineonly",
    "instoreonly",
    "preorder",
    "presale",
    "available",
)

_CLOUDFLARE_SIGNATURES = (
    "<title>just a moment...</title>",
    "<title>attention required! | cloudflare</title>",
    "_cf_chl_opt",
    "cf-browser-verification",
    "challenge-platform/h/b/",
    "enable javascript and cookies to continue",
)

_AMAZON_CAPTCHA_SIGNATURES = (
    "api-services-support@amazon.com",
    "enter the characters you see below",
    "type the characters you see in this image",
)


@dataclass(frozen=True)
class ExtractionResult:
    price: float
    currency: str
    in_stock: bool
    source: str


@dataclass(frozen=True)
class ScrapeOutcome:
    status: str  # "ok" | "blocked" | "parse_error"
    price: Optional[float] = None
    currency: Optional[str] = None
    in_stock: bool = False
    error: Optional[str] = None
    source: Optional[str] = None


def detect_currency(raw_text: Optional[str], explicit_currency: Optional[str] = None) -> str:
    if explicit_currency and str(explicit_currency).strip():
        return str(explicit_currency).strip().upper()
    if raw_text:
        lowered = str(raw_text).lower()
        for token, code in _CURRENCY_MAP:
            if token in lowered:
                return code
    return "EUR"


def _normalize_numeric_token(token: str, has_us_uk_currency: bool) -> Optional[float]:
    cleaned = token.strip().replace(" ", "").replace("'", "").replace("\u2019", "")
    if not cleaned:
        return None

    has_dot = "." in cleaned
    has_comma = "," in cleaned

    if has_dot and has_comma:
        if cleaned.rfind(",") > cleaned.rfind("."):
            # EU format: 1.299,99
            normalized = cleaned.replace(".", "").replace(",", ".")
        else:
            # US format: 1,299.99
            normalized = cleaned.replace(",", "")
    elif has_comma:
        if cleaned.count(",") > 1:
            normalized = cleaned.replace(",", "")
        else:
            left, right = cleaned.split(",", 1)
            if len(right) == 3 and left != "0":
                # Likely thousands separator, e.g. $1,299
                normalized = left + right
            else:
                # EU decimal separator, e.g. 89,90
                normalized = f"{left}.{right}"
    elif has_dot:
        if cleaned.count(".") > 1:
            normalized = cleaned.replace(".", "")
        else:
            left, right = cleaned.split(".", 1)
            if len(right) == 3 and left != "0" and not has_us_uk_currency:
                # Likely EU thousands separator, e.g. 1.299 €
                normalized = left + right
            else:
                # Decimal separator, e.g. 89.90
                normalized = cleaned
    else:
        normalized = cleaned

    try:
        value = float(normalized)
    except ValueError:
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return round(value, 4)


def parse_price(raw: Any) -> Optional[float]:
    """Parse EU and US formatted price strings or numbers into clean floats."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        if not math.isfinite(val) or val < 0:
            return None
        return round(val, 4)

    text = str(raw).strip()
    if not text:
        return None

    text = text.replace("\u00a0", " ").replace("\u202f", " ")
    # Normalize EU whole-unit shorthand such as "49,-" or "49,--" or "49,–".
    text = re.sub(r",[-–]+", ",00", text)
    has_us_uk_currency = bool(_US_UK_CURRENCY_RE.search(text))

    matches = list(_NUMBER_CLUSTER_RE.finditer(text))
    if not matches:
        return None

    if len(matches) == 1:
        chosen = matches[0].group(0)
    else:
        def _score_match(match: re.Match[str]) -> tuple[int, int, int]:
            start, end = match.span()
            token = match.group(0).strip()
            before = text[max(0, start - 6):start]
            after = text[end:min(len(text), end + 6)]
            adjacent_currency = 1 if (_CURRENCY_NEAR_RE.search(before) or _CURRENCY_NEAR_RE.search(after)) else 0
            has_decimal = 1 if re.search(r"[.,]\d{2}$", token) else 0
            return (adjacent_currency, has_decimal, len(token))

        chosen = max(matches, key=_score_match).group(0)

    return _normalize_numeric_token(chosen, has_us_uk_currency)


def parse_availability(raw: Optional[str]) -> Optional[bool]:
    if not raw:
        return None
    norm = str(raw).strip().lower()
    norm = re.sub(r"^https?://schema\.org/", "", norm)
    norm = norm.rstrip("/")
    for token in _OUT_OF_STOCK_TOKENS:
        if token in norm:
            return False
    for token in _IN_STOCK_TOKENS:
        if token in norm:
            return True
    return None


def _normalize_schema_types(raw_type: Any) -> set[str]:
    items = raw_type if isinstance(raw_type, list) else ([raw_type] if raw_type else [])
    normalized: set[str] = set()
    for item in items:
        s = str(item).strip().lower()
        s = re.sub(r"^https?://schema\.org/", "", s)
        normalized.add(s)
    return normalized


def _flatten_json_ld(data: Any) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    if isinstance(data, list):
        for item in data:
            nodes.extend(_flatten_json_ld(item))
    elif isinstance(data, dict):
        if "@graph" in data:
            nodes.extend(_flatten_json_ld(data["@graph"]))
        if "@type" in data:
            nodes.append(data)
    return nodes


def _collect_offers_from_obj(
    offer_obj: Any,
    fallback_currency: Optional[str] = None,
) -> list[tuple[float, str, Optional[bool]]]:
    candidates: list[tuple[float, str, Optional[bool]]] = []
    if isinstance(offer_obj, list):
        for entry in offer_obj:
            candidates.extend(_collect_offers_from_obj(entry, fallback_currency=fallback_currency))
        return candidates
    if not isinstance(offer_obj, dict):
        return candidates

    offer_types = _normalize_schema_types(offer_obj.get("@type"))
    currency = offer_obj.get("priceCurrency") or fallback_currency
    availability = parse_availability(offer_obj.get("availability"))

    # AggregateOffer can contain nested offers alongside lowPrice.
    nested_offers = offer_obj.get("offers")
    if nested_offers is not None:
        nested_candidates = _collect_offers_from_obj(nested_offers, fallback_currency=currency)
        if nested_candidates:
            candidates.extend(nested_candidates)

    if not nested_offers or "aggregateoffer" in offer_types:
        price_raw: Any = None
        if offer_obj.get("price") is not None:
            price_raw = offer_obj.get("price")
        elif offer_obj.get("lowPrice") is not None:
            price_raw = offer_obj.get("lowPrice")
        elif isinstance(offer_obj.get("priceSpecification"), dict):
            spec = offer_obj["priceSpecification"]
            price_raw = spec.get("price")
            currency = currency or spec.get("priceCurrency")
        elif isinstance(offer_obj.get("priceSpecification"), list):
            for spec in offer_obj["priceSpecification"]:
                if isinstance(spec, dict) and spec.get("price") is not None:
                    price_raw = spec.get("price")
                    currency = currency or spec.get("priceCurrency")
                    break

        price_val = parse_price(price_raw)
        if price_val is not None and price_val > 0:
            raw_text = str(price_raw) if isinstance(price_raw, str) else None
            candidates.append((price_val, detect_currency(raw_text, currency), availability))

    return candidates


def extract_from_json_ld(soup: BeautifulSoup) -> Optional[ExtractionResult]:
    """Stage 1: Parse schema.org JSON-LD Product, Offer, and AggregateOffer nodes."""
    scripts = soup.find_all("script", attrs={"type": re.compile(r"application/ld\+json", re.I)})
    all_nodes: list[dict[str, Any]] = []

    for script in scripts:
        raw_json = script.string or script.get_text() or ""
        raw_json = raw_json.strip()
        if not raw_json:
            continue
        try:
            payload = json.loads(raw_json)
        except (json.JSONDecodeError, ValueError):
            continue
        all_nodes.extend(_flatten_json_ld(payload))

    product_offers: list[tuple[float, str, Optional[bool]]] = []
    standalone_offers: list[tuple[float, str, Optional[bool]]] = []

    for node in all_nodes:
        types = _normalize_schema_types(node.get("@type"))
        if "product" in types or "productgroup" in types:
            offers = node.get("offers")
            if offers is not None:
                product_offers.extend(_collect_offers_from_obj(offers))
            elif node.get("hasVariant"):
                variants = node["hasVariant"]
                variant_list = variants if isinstance(variants, list) else [variants]
                for variant in variant_list:
                    if isinstance(variant, dict) and variant.get("offers") is not None:
                        product_offers.extend(_collect_offers_from_obj(variant["offers"]))
        elif "offer" in types or "aggregateoffer" in types:
            standalone_offers.extend(_collect_offers_from_obj(node))

    candidates = product_offers if product_offers else standalone_offers
    if not candidates:
        return None

    # Out-of-stock filtering: prefer the lowest-priced non-OOS offer.
    available = [c for c in candidates if c[2] is not False]
    if available:
        best_price, best_currency, _ = min(available, key=lambda c: c[0])
        return ExtractionResult(
            price=best_price,
            currency=best_currency,
            in_stock=True,
            source="json-ld",
        )

    best_price, best_currency, _ = min(candidates, key=lambda c: c[0])
    return ExtractionResult(
        price=best_price,
        currency=best_currency,
        in_stock=False,
        source="json-ld",
    )


def _extract_meta_content(soup: BeautifulSoup, keys: tuple[str, ...]) -> Optional[str]:
    for key in keys:
        tag = soup.find("meta", attrs={"property": key}) or soup.find("meta", attrs={"name": key})
        if tag and tag.get("content"):
            return str(tag["content"]).strip()
    return None


def extract_from_meta(soup: BeautifulSoup) -> Optional[ExtractionResult]:
    """Stage 2: OpenGraph / product meta tags and microdata itemprop fallbacks."""
    raw_price: Optional[str] = None
    source_name = "meta"

    meta_price = _extract_meta_content(soup, ("product:price:amount", "og:price:amount"))
    if meta_price:
        raw_price = meta_price
        source_name = "meta"
    else:
        itemprop_tag = soup.find(attrs={"itemprop": "price"})
        if itemprop_tag is not None:
            raw_price = (itemprop_tag.get("content") or itemprop_tag.get_text(" ", strip=True) or "").strip()
            source_name = "microdata"

    if not raw_price:
        return None

    price_val = parse_price(raw_price)
    if price_val is None or price_val <= 0:
        return None

    explicit_currency = _extract_meta_content(soup, ("product:price:currency", "og:price:currency"))
    if not explicit_currency:
        curr_tag = soup.find(attrs={"itemprop": "priceCurrency"})
        if curr_tag is not None:
            explicit_currency = (curr_tag.get("content") or curr_tag.get_text(" ", strip=True) or "").strip() or None
    currency = detect_currency(raw_price, explicit_currency)

    raw_avail = _extract_meta_content(soup, ("product:availability", "og:availability"))
    if not raw_avail:
        avail_tag = soup.find(attrs={"itemprop": "availability"})
        if avail_tag is not None:
            raw_avail = (
                avail_tag.get("href")
                or avail_tag.get("content")
                or avail_tag.get_text(" ", strip=True)
                or ""
            ).strip() or None
    avail = parse_availability(raw_avail)
    in_stock = True if avail is None else avail

    return ExtractionResult(
        price=price_val,
        currency=currency,
        in_stock=in_stock,
        source=source_name,
    )


@dataclass(frozen=True)
class StoreAdapter:
    name: str
    host_contains: str
    price_selectors: tuple[str, ...]
    out_of_stock_selectors: tuple[str, ...] = ()
    currency_hint: Optional[str] = None


STORE_ADAPTERS: list[StoreAdapter] = [
    StoreAdapter(
        name="amazon",
        host_contains="amazon.",
        price_selectors=(
            "#corePrice_feature_div .a-price .a-offscreen",
            "#corePriceDisplay_desktop_feature_div .a-price .a-offscreen",
            "#priceblock_dealprice",
            "#priceblock_ourprice",
            ".a-price .a-offscreen",
        ),
        out_of_stock_selectors=("#outOfStock", "#availability .a-color-price"),
    ),
    StoreAdapter(
        name="ebay",
        host_contains="ebay.",
        price_selectors=(
            ".x-price-primary span.ux-textspans",
            "#prcIsum",
            "#mm-saleDscPrc",
        ),
        out_of_stock_selectors=(".d-quantity__availability",),
    ),
    StoreAdapter(
        name="bestbuy",
        host_contains="bestbuy.",
        price_selectors=(
            ".priceView-customer-price span",
            ".priceView-hero-price span",
        ),
        currency_hint="USD",
    ),
    StoreAdapter(
        name="mediamarkt",
        host_contains="mediamarkt.",
        price_selectors=(
            "[data-test='branded-price-whole-value']",
            "[data-test='product-price']",
        ),
        currency_hint="EUR",
    ),
    StoreAdapter(
        name="saturn",
        host_contains="saturn.",
        price_selectors=(
            "[data-test='branded-price-whole-value']",
            "[data-test='product-price']",
        ),
        currency_hint="EUR",
    ),
    StoreAdapter(
        name="thomann",
        host_contains="thomann.",
        price_selectors=(
            ".price-wrapper .price",
            ".rs-prod-price",
        ),
        currency_hint="EUR",
    ),
]


def _extract_by_css_selectors(
    soup: BeautifulSoup,
    selectors: tuple[str, ...] | list[str],
    source: str,
    out_of_stock_selectors: tuple[str, ...] = (),
    currency_hint: Optional[str] = None,
) -> Optional[ExtractionResult]:
    for selector in selectors:
        try:
            elements = soup.select(selector)
        except Exception:
            continue
        for elem in elements:
            raw_text = (elem.get("content") or elem.get_text(" ", strip=True) or "").strip()
            price_val = parse_price(raw_text)
            if price_val is None or price_val <= 0:
                continue

            in_stock = True
            for oos_sel in out_of_stock_selectors:
                oos_el = soup.select_one(oos_sel)
                if oos_el is not None:
                    avail = parse_availability(oos_el.get_text(" ", strip=True))
                    if avail is False:
                        in_stock = False
                        break

            return ExtractionResult(
                price=price_val,
                currency=detect_currency(raw_text, currency_hint),
                in_stock=in_stock,
                source=source,
            )
    return None


def extract_from_adapter_or_css(
    soup: BeautifulSoup,
    url: str = "",
    custom_css_selector: Optional[str] = None,
) -> Optional[ExtractionResult]:
    """Stage 3: Per-URL CSS selector override, then built-in store adapters."""
    if custom_css_selector and custom_css_selector.strip():
        custom_res = _extract_by_css_selectors(
            soup,
            [custom_css_selector.strip()],
            source="custom-css",
        )
        if custom_res is not None:
            return custom_res

    host = (urlparse(url).hostname or "").lower()
    if host:
        for adapter in STORE_ADAPTERS:
            if adapter.host_contains in host:
                res = _extract_by_css_selectors(
                    soup,
                    adapter.price_selectors,
                    source=f"adapter:{adapter.name}",
                    out_of_stock_selectors=adapter.out_of_stock_selectors,
                    currency_hint=adapter.currency_hint,
                )
                if res is not None:
                    return res
    return None


def extract_price_from_html(
    html: str,
    url: str = "",
    custom_css_selector: Optional[str] = None,
) -> Optional[ExtractionResult]:
    """Run the full extraction pipeline in order: JSON-LD, Meta/OG, Custom CSS / Store Adapter."""
    if not html or not html.strip():
        return None

    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        soup = BeautifulSoup(html, "html.parser")

    extractors: list[Callable[[], Optional[ExtractionResult]]] = [
        lambda: extract_from_json_ld(soup),
        lambda: extract_from_meta(soup),
        lambda: extract_from_adapter_or_css(soup, url=url, custom_css_selector=custom_css_selector),
    ]
    for extractor in extractors:
        result = extractor()
        if result is not None and result.price > 0:
            return result
    return None


def is_blocked_response(status_code: int, headers: dict[str, Any], html: str) -> Optional[str]:
    if status_code == 403:
        return "HTTP 403 Forbidden (likely anti-bot protection)"
    if status_code == 429:
        return "HTTP 429 Too Many Requests (rate limited)"

    lower_headers = {str(k).lower(): str(v).lower() for k, v in (headers or {}).items()}
    if lower_headers.get("cf-mitigated") == "challenge":
        return "Cloudflare challenge header detected"

    lower_html = (html or "").lower()
    for sig in _CLOUDFLARE_SIGNATURES:
        if sig in lower_html:
            return "Cloudflare anti-bot challenge detected"
    for sig in _AMAZON_CAPTCHA_SIGNATURES:
        if sig in lower_html:
            return "CAPTCHA / robot check detected"
    return None


def scrape_url(
    url: str,
    custom_css_selector: Optional[str] = None,
    timeout: int = 15,
) -> ScrapeOutcome:
    """Fetch a URL using curl_cffi browser TLS impersonation and extract price data."""
    if cffi_requests is None:
        return ScrapeOutcome(
            status="parse_error",
            error="curl_cffi is not installed",
        )

    try:
        response = cffi_requests.get(
            url,
            impersonate="chrome",
            headers=DESKTOP_HEADERS,
            timeout=timeout,
            allow_redirects=True,
        )
    except Exception as exc:
        return ScrapeOutcome(
            status="parse_error",
            error=f"Request failed: {exc}",
        )

    status_code = int(getattr(response, "status_code", 0) or 0)
    headers = dict(getattr(response, "headers", {}) or {})
    html = getattr(response, "text", "") or ""

    block_reason = is_blocked_response(status_code, headers, html)
    if block_reason is not None:
        return ScrapeOutcome(status="blocked", error=block_reason)

    if status_code >= 400 or status_code == 0:
        return ScrapeOutcome(
            status="parse_error",
            error=f"HTTP {status_code} response",
        )

    extraction = extract_price_from_html(html, url=url, custom_css_selector=custom_css_selector)
    if extraction is None:
        return ScrapeOutcome(
            status="parse_error",
            error="Could not extract a valid price from page",
        )

    return ScrapeOutcome(
        status="ok",
        price=extraction.price,
        currency=extraction.currency,
        in_stock=extraction.in_stock,
        error=None,
        source=extraction.source,
    )
