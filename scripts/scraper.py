"""
scraper.py — Layer 1: Code-based website scraper for Audience Builder Agent.

Extracts brand, products, categories, platform, language, currency, and GA4/GTM setup.
Returns a structured dict consumed by ga4_audiences.py and google_ads_audiences.py.
"""

import re
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Optional

import requests
from bs4 import BeautifulSoup


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class Product:
    name: str
    url: str
    description: str = ""
    price: Optional[float] = None
    currency: str = ""
    category: str = ""


@dataclass
class ScrapeResult:
    url: str
    brand: str = ""
    language: str = "en"
    currency: str = ""
    platform: str = "custom"
    categories: list = field(default_factory=list)
    products: list = field(default_factory=list)          # list[Product]
    product_urls: list = field(default_factory=list)
    ga4_measurement_id: str = ""
    gtm_container_id: str = ""
    dataLayer_events: list = field(default_factory=list)
    raw_text: str = ""                                     # combined text for AI analysis


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}

SESSION = requests.Session()
SESSION.headers.update(HEADERS)


def _get(url: str, timeout: int = 10) -> Optional[BeautifulSoup]:
    """Fetch URL and return BeautifulSoup, or None on failure."""
    try:
        resp = SESSION.get(url, timeout=timeout)
        resp.raise_for_status()
        return BeautifulSoup(resp.text, "html.parser"), resp.text
    except Exception as e:
        print(f"  [scraper] GET failed: {url} — {e}")
        return None, ""


def _absolute(base: str, href: str) -> str:
    return urllib.parse.urljoin(base, href)


def _normalize_url(url: str) -> str:
    """Ensure URL has a scheme."""
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url.rstrip("/")


# ---------------------------------------------------------------------------
# Platform detection
# ---------------------------------------------------------------------------

def detect_platform(soup: BeautifulSoup, raw: str) -> str:
    if "cdn.shopify.com" in raw or "/collections/" in raw or "/products/" in raw:
        return "shopify"
    if "woocommerce" in raw.lower() or "wp-content" in raw:
        return "woocommerce"
    if "Magento" in raw or "mage/" in raw:
        return "magento"
    return "custom"


# ---------------------------------------------------------------------------
# Brand detection
# ---------------------------------------------------------------------------

def detect_brand(soup: BeautifulSoup, base_url: str) -> str:
    # 1. og:site_name
    og = soup.find("meta", property="og:site_name")
    if og and og.get("content"):
        return og["content"].strip()

    # 2. schema.org Organization
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            import json
            data = json.loads(script.string or "")
            if isinstance(data, dict):
                items = [data]
            elif isinstance(data, list):
                items = data
            else:
                items = []
            for item in items:
                if item.get("@type") in ("Organization", "Store", "WebSite"):
                    name = item.get("name") or item.get("alternateName")
                    if name:
                        return name.strip()
        except Exception:
            pass

    # 3. <title>
    title = soup.find("title")
    if title and title.string:
        # Strip common suffixes like " – Shopify", " | Home"
        t = re.split(r"[|–—\-]", title.string)[0].strip()
        if t:
            return t

    # 4. logo alt text
    logo = soup.find("img", alt=True, src=re.compile(r"logo", re.I))
    if logo and logo.get("alt"):
        return logo["alt"].strip()

    # 5. domain name as fallback
    parsed = urllib.parse.urlparse(base_url)
    return parsed.netloc.replace("www.", "").split(".")[0].capitalize()


# ---------------------------------------------------------------------------
# Language & currency detection
# ---------------------------------------------------------------------------

def detect_language(soup: BeautifulSoup) -> str:
    html_tag = soup.find("html")
    if html_tag and html_tag.get("lang"):
        return html_tag["lang"].split("-")[0].lower()
    # meta http-equiv
    ct = soup.find("meta", attrs={"http-equiv": "Content-Language"})
    if ct and ct.get("content"):
        return ct["content"].split("-")[0].lower()
    return "en"


def detect_currency(soup: BeautifulSoup, raw: str) -> str:
    # schema.org priceCurrency
    m = re.search(r'"priceCurrency"\s*:\s*"([A-Z]{3})"', raw)
    if m:
        return m.group(1)
    # currency symbols in text
    if "€" in raw:
        return "EUR"
    if "£" in raw:
        return "GBP"
    if "CHF" in raw:
        return "CHF"
    return "USD"


# ---------------------------------------------------------------------------
# GA4 / GTM detection
# ---------------------------------------------------------------------------

def detect_tracking(soup: BeautifulSoup, raw: str) -> tuple:
    ga4_id = ""
    gtm_id = ""
    events = []

    # GA4 measurement ID  (G-XXXXXXXXXX)
    m = re.search(r"G-[A-Z0-9]{6,12}", raw)
    if m:
        ga4_id = m.group(0)

    # GTM container ID (GTM-XXXXXXX)
    m = re.search(r"GTM-[A-Z0-9]{5,8}", raw)
    if m:
        gtm_id = m.group(0)

    # dataLayer event names
    for match in re.finditer(r"dataLayer\.push\s*\(\s*\{[^}]*['\"]event['\"]\s*:\s*['\"]([^'\"]+)['\"]", raw):
        evt = match.group(1)
        if evt not in events:
            events.append(evt)

    return ga4_id, gtm_id, events


# ---------------------------------------------------------------------------
# Navigation / product URL discovery
# ---------------------------------------------------------------------------

def collect_product_urls(soup: BeautifulSoup, base_url: str, platform: str) -> tuple:
    """Return (product_urls, category_names)."""
    nav_links = []
    categories = []
    product_urls = []

    # Collect all <a> hrefs
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "javascript", "mailto", "tel")):
            continue
        abs_url = _absolute(base_url, href)
        # Only same-domain links
        base_netloc = urllib.parse.urlparse(base_url).netloc
        link_netloc = urllib.parse.urlparse(abs_url).netloc
        if base_netloc not in link_netloc and link_netloc not in base_netloc:
            continue
        nav_links.append((abs_url, a.get_text(strip=True)))

    if platform == "shopify":
        for url, text in nav_links:
            if "/collections/" in url and "/products/" not in url:
                if text and text not in categories:
                    categories.append(text)
            if "/products/" in url:
                if url not in product_urls:
                    product_urls.append(url)

        # If no product URLs yet, scrape collection pages
        if not product_urls:
            collection_urls = [u for u, _ in nav_links if "/collections/" in u and "/products/" not in u][:5]
            for col_url in collection_urls:
                col_soup, _ = _get(col_url)
                if col_soup:
                    for a in col_soup.find_all("a", href=re.compile(r"/products/")):
                        abs_p = _absolute(base_url, a["href"])
                        if abs_p not in product_urls:
                            product_urls.append(abs_p)
                time.sleep(0.3)

    elif platform == "woocommerce":
        for url, text in nav_links:
            if "/product-category/" in url:
                if text and text not in categories:
                    categories.append(text)
            if "/product/" in url:
                if url not in product_urls:
                    product_urls.append(url)

    else:
        # Generic: look for URL patterns suggesting product pages
        for url, text in nav_links:
            path = urllib.parse.urlparse(url).path.lower()
            if any(seg in path for seg in ["/product", "/item", "/shop/", "/p/", "/detail"]):
                if url not in product_urls:
                    product_urls.append(url)
            # Try to detect category pages
            if any(seg in path for seg in ["/category/", "/collection", "/catalog", "/shop"]):
                if text and text not in categories:
                    categories.append(text)

    return product_urls[:50], categories  # cap at 50 to scrape up to 20


# ---------------------------------------------------------------------------
# Product page scraping
# ---------------------------------------------------------------------------

def scrape_product(url: str, base_url: str) -> Optional[Product]:
    soup, raw = _get(url)
    if not soup:
        return None

    name = ""
    description = ""
    price = None
    currency = ""
    category = ""

    # schema.org Product
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            import json
            data = json.loads(script.string or "")
            if isinstance(data, list):
                for item in data:
                    if item.get("@type") == "Product":
                        data = item
                        break
            if isinstance(data, dict) and data.get("@type") == "Product":
                name = data.get("name", "")
                description = data.get("description", "")
                offers = data.get("offers", {})
                if isinstance(offers, list):
                    offers = offers[0] if offers else {}
                price_str = offers.get("price") or offers.get("lowPrice", "")
                try:
                    price = float(str(price_str).replace(",", ""))
                except (ValueError, TypeError):
                    price = None
                currency = offers.get("priceCurrency", "")
                break
        except Exception:
            pass

    # Fallback: <h1>
    if not name:
        h1 = soup.find("h1")
        if h1:
            name = h1.get_text(strip=True)

    # Fallback: meta description
    if not description:
        meta_desc = soup.find("meta", attrs={"name": "description"})
        if meta_desc:
            description = meta_desc.get("content", "").strip()

    # On-page product text (ingredients, features, benefits)
    body_texts = []
    for tag in soup.find_all(["p", "li", "div"], class_=re.compile(
        r"description|detail|feature|ingredient|benefit|spec|content|product-info",
        re.I
    )):
        t = tag.get_text(separator=" ", strip=True)
        if len(t) > 40:
            body_texts.append(t)
    full_description = description + " " + " ".join(body_texts[:10])

    # Category from breadcrumbs
    breadcrumb = soup.find(["nav", "ol", "ul"], attrs={
        "aria-label": re.compile(r"breadcrumb", re.I),
        "class": re.compile(r"breadcrumb", re.I)
    })
    if breadcrumb is None:
        breadcrumb = soup.find(class_=re.compile(r"breadcrumb", re.I))
    if breadcrumb:
        crumbs = [a.get_text(strip=True) for a in breadcrumb.find_all("a")]
        if len(crumbs) >= 2:
            category = crumbs[-1]

    if not name:
        return None

    return Product(
        name=name,
        url=url,
        description=full_description[:2000],
        price=price,
        currency=currency,
        category=category,
    )


# ---------------------------------------------------------------------------
# Main scrape function
# ---------------------------------------------------------------------------

def scrape(url: str) -> ScrapeResult:
    url = _normalize_url(url)
    result = ScrapeResult(url=url)

    print(f"Scraping {url}...")

    # --- Homepage ---
    soup, raw = _get(url)
    if not soup:
        print("  [scraper] Could not fetch homepage. Aborting scrape.")
        return result

    result.brand = detect_brand(soup, url)
    result.language = detect_language(soup)
    result.currency = detect_currency(soup, raw)
    result.platform = detect_platform(soup, raw)
    result.ga4_measurement_id, result.gtm_container_id, result.dataLayer_events = detect_tracking(soup, raw)

    print(f"  Brand:    {result.brand}")
    print(f"  Language: {result.language}")
    print(f"  Currency: {result.currency}")
    print(f"  Platform: {result.platform}")
    if result.ga4_measurement_id:
        print(f"  GA4 ID:   {result.ga4_measurement_id}")
    if result.gtm_container_id:
        print(f"  GTM ID:   {result.gtm_container_id}")

    # --- Product URL discovery ---
    product_urls, categories = collect_product_urls(soup, url, result.platform)
    result.product_urls = product_urls
    result.categories = categories

    print(f"  Product URLs found: {len(product_urls)}")
    print(f"  Nav categories: {categories[:10]}")

    # --- Scrape up to 20 product pages ---
    products = []
    for i, p_url in enumerate(product_urls[:20]):
        product = scrape_product(p_url, url)
        if product:
            products.append(product)
            print(f"  [{i+1}] {product.name} ({product.category or 'no category'})")
        time.sleep(0.25)

    result.products = products
    print(f"  Products scraped: {len(products)}")

    # --- Build combined raw text for AI analysis ---
    texts = [result.brand, result.language, result.platform]
    for p in products:
        texts.append(p.name)
        texts.append(p.description)
        texts.append(p.category)
    result.raw_text = " | ".join(filter(None, texts))

    return result


# ---------------------------------------------------------------------------
# CLI entry point (for standalone testing)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys
    target = sys.argv[1] if len(sys.argv) > 1 else "https://example.com"
    data = scrape(target)
    print("\n=== SCRAPE RESULT ===")
    print(f"Brand:    {data.brand}")
    print(f"Language: {data.language}")
    print(f"Currency: {data.currency}")
    print(f"Platform: {data.platform}")
    print(f"Products: {len(data.products)}")
    for p in data.products[:5]:
        print(f"  - {p.name} | {p.category} | {p.price} {p.currency}")
