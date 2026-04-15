"""
google_ads_audiences.py — AI analysis + Custom Intent audience push to Google Ads.

Layer 2: Uses Claude to analyze scrape data, group products into categories,
generate symptom-first keywords and competitor URLs, then pushes Custom Intent
audiences to Google Ads via API.

Also prints Interest & Affinity recommendations and a final summary.
"""

import os
import sys
import time
from typing import Optional

import anthropic
from google.ads.googleads.client import GoogleAdsClient
from google.ads.googleads.errors import GoogleAdsException

sys.path.insert(0, os.path.dirname(__file__))
from scraper import ScrapeResult, scrape
from ga4_audiences import push_funnel_audiences, lookup_ga4_property, lookup_account_name, get_anthropic_api_key


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

ADS_YAML_PATH = "config/google_ads.yaml"


# ---------------------------------------------------------------------------
# AI Analysis via Claude
# ---------------------------------------------------------------------------

def analyze_with_ai(scrape_result: ScrapeResult, log=print) -> dict:
    """
    Use Claude to:
    - Determine store industry/niche
    - Group products into logical categories
    - Generate symptom-first keywords per category (in market language)
    - Identify competitor/related URLs per category
    - Generate customer profile
    - Map to Google interest/affinity audiences

    Returns a structured dict.
    """
    api_key = get_anthropic_api_key()
    client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()

    brand = scrape_result.brand
    language = scrape_result.language
    currency = scrape_result.currency
    platform = scrape_result.platform
    products_summary = "\n".join(
        f"- {p.name} | category: {p.category or 'unknown'} | desc: {p.description[:200]}"
        for p in scrape_result.products[:20]
    )
    nav_categories = ", ".join(scrape_result.categories[:15]) if scrape_result.categories else "none detected"

    prompt = f"""You are an expert Google Ads audience strategist. Analyze this ecommerce store and return a JSON response.

STORE DATA:
- Brand: {brand}
- Site language: {language}
- Currency: {currency}
- Platform: {platform}
- Navigation categories: {nav_categories}
- Products found:
{products_summary or "No individual products scraped."}

TASK: Return ONLY valid JSON (no markdown, no explanation) with this exact structure:

{{
  "industry": "short industry/niche description",
  "customer_profile": "2-3 sentence description of the target customer",
  "market_language": "{language}",
  "product_categories": [
    {{
      "name": "Category Name",
      "rationale": "why these products are grouped",
      "keywords": [
        "symptom or problem search 1",
        "symptom or problem search 2",
        "category search 1",
        "comparison search 1",
        "competitor brand + product type"
      ],
      "urls": [
        "https://competitor.com/relevant-page",
        "https://review-site.com/category-review"
      ]
    }}
  ],
  "interest_affinity": {{
    "high": [
      {{"name": "Audience Name", "type": "Affinity|In-Market|Life Events|Demographics", "reason": "one line why"}}
    ],
    "medium": [
      {{"name": "Audience Name", "type": "Affinity|In-Market|Life Events|Demographics", "reason": "one line why"}}
    ],
    "low": [
      {{"name": "Audience Name", "type": "Affinity|In-Market|Life Events|Demographics", "reason": "one line why"}}
    ]
  }}
}}

RULES:
1. Only create product_categories that have real products. Skip empty categories.
2. Each category must have 10-25 keywords and 5-10 URLs.
3. Keywords MUST be in the store's market language ({language}).
4. Audience names in interest_affinity stay in English regardless of market language.
5. Keywords lead with symptom/problem searches (how people describe the problem before knowing the product).
6. NEVER include the store's own brand name ({brand}) in any keywords.
7. No single generic words — minimum 2 words per keyword.
8. Competitor URLs should be real, plausible competitor product or category pages and review articles.
9. Recommend 10-20 interest/affinity audiences total across all relevance levels.
10. Be specific — tailor everything to this exact store, not a generic template."""

    log("\nAnalyzing brand and products with AI...")

    response = client.messages.create(
        model="claude-opus-4-6",
        max_tokens=4096,
        messages=[{"role": "user", "content": prompt}],
    )

    raw = response.content[0].text.strip()

    # Strip markdown code fences if present
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    raw = raw.strip()

    import json
    analysis = json.loads(raw)

    log(f"  Industry: {analysis.get('industry', 'unknown')}")
    log(f"  Product categories identified: {len(analysis.get('product_categories', []))}")

    return analysis


# ---------------------------------------------------------------------------
# Google Ads Auth
# ---------------------------------------------------------------------------

def _build_ads_client() -> GoogleAdsClient:
    return GoogleAdsClient.load_from_storage(ADS_YAML_PATH)


# ---------------------------------------------------------------------------
# Duplicate check
# ---------------------------------------------------------------------------

def _existing_custom_audience_names(ads_client: GoogleAdsClient, customer_id: str) -> set:
    names = set()
    try:
        ga_service = ads_client.get_service("GoogleAdsService")
        query = """
            SELECT custom_audience.name
            FROM custom_audience
            WHERE custom_audience.status != 'REMOVED'
        """
        response = ga_service.search(customer_id=customer_id, query=query)
        for row in response:
            names.add(row.custom_audience.name)
    except Exception as e:
        log(f"  [ads] Warning: could not list existing custom audiences - {e}")
    return names


# ---------------------------------------------------------------------------
# Create one custom intent audience
# ---------------------------------------------------------------------------

def _create_custom_audience(
    ads_client: GoogleAdsClient,
    customer_id: str,
    name: str,
    keywords: list,
    urls: list,
) -> Optional[str]:
    """Create a custom audience with members inline. Returns resource name or raises."""
    custom_audience_service = ads_client.get_service("CustomAudienceService")

    custom_audience_operation = ads_client.get_type("CustomAudienceOperation")
    ca = custom_audience_operation.create
    ca.name = name
    ca.type_ = ads_client.enums.CustomAudienceTypeEnum.AUTO

    for kw in keywords[:25]:
        member = ads_client.get_type("CustomAudienceMember")
        member.member_type = ads_client.enums.CustomAudienceMemberTypeEnum.KEYWORD
        member.keyword = kw
        ca.members.append(member)

    for url in urls[:10]:
        member = ads_client.get_type("CustomAudienceMember")
        member.member_type = ads_client.enums.CustomAudienceMemberTypeEnum.URL
        member.url = url
        ca.members.append(member)

    response = custom_audience_service.mutate_custom_audiences(
        customer_id=customer_id,
        operations=[custom_audience_operation],
    )
    return response.results[0].resource_name


# ---------------------------------------------------------------------------
# Interest & Affinity print
# ---------------------------------------------------------------------------

def print_interest_recommendations(analysis: dict, customer_id: str) -> int:
    ia = analysis.get("interest_affinity", {})
    high = ia.get("high", [])
    medium = ia.get("medium", [])
    low = ia.get("low", [])
    total = len(high) + len(medium) + len(low)

    print(f"\nINTEREST & AFFINITY RECOMMENDATIONS")
    print(f"Attach these manually in Google Ads UI (account {customer_id}) -> Audiences -> Browse\n")

    if high:
        print("  HIGH RELEVANCE:")
        for a in high:
            print(f"    - {a['name']} ({a['type']}) — {a['reason']}")

    if medium:
        print("\n  MEDIUM RELEVANCE:")
        for a in medium:
            print(f"    - {a['name']} ({a['type']}) — {a['reason']}")

    if low:
        print("\n  LOW RELEVANCE:")
        for a in low:
            print(f"    - {a['name']} ({a['type']}) — {a['reason']}")

    return total


# ---------------------------------------------------------------------------
# Google Ads audience push
# ---------------------------------------------------------------------------

def push_custom_audiences(scrape_result: ScrapeResult, customer_id: str, analysis: dict, log=print) -> dict:
    """Push custom intent audiences to Google Ads. Returns summary dict."""
    brand = scrape_result.brand or "Brand"
    ads_client = _build_ads_client()
    existing_names = _existing_custom_audience_names(ads_client, customer_id)
    product_categories = analysis.get("product_categories", [])

    log(f"\nCreating custom intent audiences in Google Ads (account {customer_id})...")

    created = []
    skipped = []
    failed = []

    for cat in product_categories:
        cat_name = cat.get("name", "General")
        keywords = cat.get("keywords", [])
        urls = cat.get("urls", [])
        audience_name = f"{brand} - Custom Intent - {cat_name}"

        if audience_name in existing_names:
            log(f"  [SKIP] {audience_name} (already exists, skipped)")
            skipped.append(audience_name)
            continue

        try:
            _create_custom_audience(
                ads_client=ads_client,
                customer_id=customer_id,
                name=audience_name,
                keywords=keywords,
                urls=urls,
            )
            kw_count = min(len(keywords), 25)
            url_count = min(len(urls), 10)
            log(f"  [OK]   {audience_name} ({kw_count} keywords, {url_count} URLs)")
            created.append(audience_name)
        except GoogleAdsException as ex:
            err_msg = "; ".join(
                f"{e.error_code}: {e.message}"
                for e in ex.failure.errors
            )
            log(f"  [FAIL] {audience_name} - ERROR: {err_msg}")
            failed.append((audience_name, err_msg))
        except Exception as e:
            log(f"  [FAIL] {audience_name} - ERROR: {e}")
            failed.append((audience_name, str(e)))

        time.sleep(0.5)

    return {
        "created": created,
        "skipped": skipped,
        "failed": failed,
    }


# ---------------------------------------------------------------------------
# Full agent entry point
# ---------------------------------------------------------------------------

def run_full_pipeline(url: str, customer_id: str, ga4_property_id: str = None, log=print) -> dict:
    """
    Scrape -> GA4 audiences -> Google Ads audiences -> recommendations.
    Returns full results dict for use by CLI or Streamlit UI.
    ga4_property_id is looked up from accounts.yaml if not provided.
    """
    customer_id = customer_id.replace("-", "").strip()
    account_name = lookup_account_name(customer_id)

    if not ga4_property_id:
        ga4_property_id = lookup_ga4_property(customer_id)
    if not ga4_property_id:
        raise ValueError(
            f"Account {customer_id} not found in accounts.yaml and no GA4 property ID provided."
        )

    log(f"Account: {customer_id} ({account_name})")
    log(f"GA4 Property: {ga4_property_id}")

    # Step 1: Scrape
    result = scrape(url)

    events_info = "standard"
    if result.dataLayer_events:
        events_info = f"custom: {', '.join(result.dataLayer_events)}"

    log(f"\n  Brand:      {result.brand}")
    log(f"  Market:     {result.language.upper()}")
    log(f"  Platform:   {result.platform.capitalize()}")
    log(f"  Products:   {len(result.products)}")
    log(f"  GA4 events: {events_info}")

    # Step 2: GA4 funnel audiences
    ga4_summary = push_funnel_audiences(result, customer_id, ga4_property_id, log=log)

    # Step 3: AI analysis
    analysis = analyze_with_ai(result, log=log)

    # Step 4: Google Ads custom intent audiences
    ads_summary = push_custom_audiences(result, customer_id, analysis, log=log)

    # Step 5: Build interest/affinity data
    ia = analysis.get("interest_affinity", {})
    interest_rows = []
    for level in ("high", "medium", "low"):
        for a in ia.get(level, []):
            interest_rows.append({
                "relevance": level.upper(),
                "name": a.get("name", ""),
                "type": a.get("type", ""),
                "reason": a.get("reason", ""),
            })

    # Summary log
    total_failures = ga4_summary["failed"] + ads_summary["failed"]
    log("\nSUMMARY")
    log(f"  Account: {customer_id} ({account_name})")
    log(f"  Funnel audiences created: {len(ga4_summary['created'])} (GA4 -> auto-syncing to Google Ads)")
    if ga4_summary["skipped"]:
        log(f"  Funnel audiences skipped: {len(ga4_summary['skipped'])}")
    log(f"  Custom intent audiences created: {len(ads_summary['created'])} (Google Ads)")
    if ads_summary["skipped"]:
        log(f"  Custom intent audiences skipped: {len(ads_summary['skipped'])}")
    log(f"  Interest recommendations: {len(interest_rows)} (see table)")
    log(f"  Failures: {len(total_failures)}")
    if total_failures:
        log("\nFailed audiences:")
        for item in total_failures:
            name, err = item if isinstance(item, tuple) else (item, "unknown error")
            log(f"  [FAIL] {name}: {err}")
    log("  Done.")

    return {
        "account_name": account_name,
        "customer_id": customer_id,
        "ga4_property_id": ga4_property_id,
        "scrape": result,
        "ga4_summary": ga4_summary,
        "ads_summary": ads_summary,
        "analysis": analysis,
        "interest_rows": interest_rows,
    }


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    if len(sys.argv) >= 3:
        target_url = sys.argv[1]
        target_account = sys.argv[2]
    else:
        target_url = input("Website URL: ").strip()
        target_account = input("Google Ads client account ID: ").strip()

    _ga4_prop = lookup_ga4_property(target_account.replace("-", "").strip())
    if not _ga4_prop:
        _ga4_prop = input(
            f"Account {target_account} not found in accounts.yaml. "
            f"Enter GA4 property ID (e.g. properties/123456789): "
        ).strip()

    run_full_pipeline(target_url, target_account, ga4_property_id=_ga4_prop)
