"""
dry_run.py — Preview all audiences that would be created, without calling any Google APIs.

Usage:
    python scripts/dry_run.py <url> <customer_id>
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from scraper import scrape
from ga4_audiences import lookup_ga4_property, lookup_account_name, get_anthropic_api_key, FUNNEL_STAGES, DURATIONS, _resolve_event_name
from google_ads_audiences import analyze_with_ai, print_interest_recommendations

import anthropic


def dry_run(url: str, customer_id: str):
    customer_id = customer_id.replace("-", "").strip()
    account_name = lookup_account_name(customer_id)
    ga4_property_id = lookup_ga4_property(customer_id)

    if not ga4_property_id:
        ga4_property_id = input(
            f"Account {customer_id} not found in accounts.yaml. "
            f"Enter GA4 property ID (e.g. properties/123456789): "
        ).strip()

    print(f"[DRY RUN] Account: {customer_id} ({account_name})")
    print(f"[DRY RUN] GA4 Property: {ga4_property_id}")
    print(f"[DRY RUN] No data will be sent to any API.\n")

    # -------------------------------------------------------------------------
    # Step 1: Scrape
    # -------------------------------------------------------------------------
    result = scrape(url)

    events_info = "standard"
    if result.dataLayer_events:
        events_info = f"custom: {', '.join(result.dataLayer_events)}"

    print(f"\n  Brand:      {result.brand}")
    print(f"  Market:     {result.language.upper()}")
    print(f"  Platform:   {result.platform.capitalize()}")
    print(f"  Products:   {len(result.products)}")
    print(f"  GA4 events: {events_info}")

    brand = result.brand or "Brand"

    # -------------------------------------------------------------------------
    # Step 2: GA4 audiences preview
    # -------------------------------------------------------------------------
    print(f"\n[DRY RUN] GA4 Funnel Audiences -> would be created in {ga4_property_id}:\n")
    for stage_label, standard_event, _ in FUNNEL_STAGES:
        event_name = _resolve_event_name(standard_event, result.dataLayer_events)
        for days in DURATIONS:
            display_name = f"{brand} - {stage_label} - {days}d"
            print(f"  • {display_name}  (event: {event_name}, duration: {days}d)")

    print(f"\n  Total: 12 funnel audiences")

    # -------------------------------------------------------------------------
    # Step 3: AI analysis
    # -------------------------------------------------------------------------
    analysis = analyze_with_ai(result)

    # -------------------------------------------------------------------------
    # Step 4: Google Ads audiences preview
    # -------------------------------------------------------------------------
    product_categories = analysis.get("product_categories", [])
    print(f"\n[DRY RUN] Google Ads Custom Intent Audiences -> would be created in account {customer_id}:\n")

    for cat in product_categories:
        cat_name = cat.get("name", "General")
        keywords = cat.get("keywords", [])
        urls = cat.get("urls", [])
        audience_name = f"{brand} - Custom Intent - {cat_name}"

        print(f"  • {audience_name}")
        print(f"    Keywords ({len(keywords)}):")
        for kw in keywords:
            print(f"      - {kw}")
        print(f"    URLs ({len(urls)}):")
        for u in urls:
            print(f"      - {u}")
        print()

    print(f"  Total: {len(product_categories)} custom intent audiences")

    # -------------------------------------------------------------------------
    # Step 5: Interest & Affinity
    # -------------------------------------------------------------------------
    print_interest_recommendations(analysis, customer_id)

    # -------------------------------------------------------------------------
    # Summary
    # -------------------------------------------------------------------------
    print("\nDRY RUN SUMMARY")
    print(f"  Account:                  {customer_id} ({account_name})")
    print(f"  GA4 property:             {ga4_property_id}")
    print(f"  Funnel audiences:         12 (would go to GA4)")
    print(f"  Custom intent audiences:  {len(product_categories)} (would go to Google Ads)")
    ia = analysis.get("interest_affinity", {})
    interest_total = len(ia.get("high", [])) + len(ia.get("medium", [])) + len(ia.get("low", []))
    print(f"  Interest recommendations: {interest_total} (printed above)")
    print(f"  Nothing was sent. Run google_ads_audiences.py to push for real.")


if __name__ == "__main__":
    if len(sys.argv) >= 3:
        target_url = sys.argv[1]
        target_account = sys.argv[2]
    else:
        target_url = input("Website URL: ").strip()
        target_account = input("Google Ads client account ID: ").strip()

    dry_run(target_url, target_account)
