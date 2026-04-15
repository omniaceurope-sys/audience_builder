"""
ga4_audiences.py — Push 12 funnel remarketing audiences to GA4 via Admin API.

Audiences auto-sync to Google Ads once created in GA4.
Skips duplicates. Fails gracefully per audience.
"""

import time
from typing import Optional

import yaml
from google.analytics.admin_v1alpha import AnalyticsAdminServiceClient
from google.analytics.admin_v1alpha.types import (
    Audience,
    AudienceFilterClause,
    AudienceFilterExpression,
    AudienceFilterExpressionList,
    AudienceEventFilter,
    AudienceFilterScope,
    AudienceSimpleFilter,
)
from google.oauth2 import service_account

from scraper import ScrapeResult


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

ACCOUNTS_PATH = "config/accounts.yaml"
SA_PATH = "config/service_account.json"

# Standard GA4 funnel events with common alternatives
EVENT_ALIASES = {
    "page_view":       ["pageview", "page_viewed"],
    "add_to_cart":     ["addToCart", "add-to-cart", "add_to_cart"],
    "begin_checkout":  ["checkout_started", "initiate_checkout", "checkout"],
    "purchase":        ["order_completed", "transaction", "purchase"],
}

FUNNEL_STAGES = [
    ("All Visitors",  "page_view",      "all website visitors"),
    ("Add to Cart",   "add_to_cart",    "visitors who added a product to cart"),
    ("Checkout",      "begin_checkout", "visitors who started checkout"),
    ("Purchase",      "purchase",       "visitors who completed a purchase"),
]

DURATIONS = [60, 30, 10]


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

def _load_config() -> dict:
    with open(ACCOUNTS_PATH, "r") as f:
        return yaml.safe_load(f)


def _load_accounts() -> dict:
    return _load_config().get("accounts", {})


def get_anthropic_api_key() -> Optional[str]:
    """Return Anthropic API key from accounts.yaml, or None if not set."""
    return _load_config().get("anthropic_api_key")


def lookup_ga4_property(customer_id: str) -> Optional[str]:
    """Return GA4 property ID for the given customer_id, or None if not found."""
    accounts = _load_accounts()
    entry = accounts.get(str(customer_id))
    if entry:
        return entry.get("ga4_property_id")
    return None


def lookup_account_name(customer_id: str) -> str:
    """Return friendly account name for display, or the customer_id itself."""
    accounts = _load_accounts()
    entry = accounts.get(str(customer_id))
    if entry:
        return entry.get("name", customer_id)
    return customer_id


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

def _build_client() -> AnalyticsAdminServiceClient:
    creds = service_account.Credentials.from_service_account_file(
        SA_PATH,
        scopes=["https://www.googleapis.com/auth/analytics.edit"],
    )
    return AnalyticsAdminServiceClient(credentials=creds)


# ---------------------------------------------------------------------------
# Event name resolution
# ---------------------------------------------------------------------------

def _resolve_event_name(standard: str, detected_events: list) -> str:
    """Return detected event name if found, else standard."""
    aliases = EVENT_ALIASES.get(standard, [])
    for evt in detected_events:
        if evt.lower() in [a.lower() for a in aliases] or evt.lower() == standard.lower():
            return evt
    return standard


# ---------------------------------------------------------------------------
# Duplicate check
# ---------------------------------------------------------------------------

def _existing_audience_names(client: AnalyticsAdminServiceClient, property_id: str) -> set:
    names = set()
    try:
        pager = client.list_audiences(parent=property_id)
        for aud in pager:
            names.add(aud.display_name)
    except Exception as e:
        print(f"  [ga4] Warning: could not list existing audiences — {e}")
    return names


# ---------------------------------------------------------------------------
# Audience creation
# ---------------------------------------------------------------------------

def _create_audience(
    client: AnalyticsAdminServiceClient,
    property_id: str,
    display_name: str,
    description: str,
    event_name: str,
    duration_days: int,
) -> Optional[object]:
    audience = Audience(
        display_name=display_name,
        description=description,
        membership_duration_days=duration_days,
        filter_clauses=[
            AudienceFilterClause(
                clause_type=AudienceFilterClause.AudienceClauseType.INCLUDE,
                simple_filter=AudienceSimpleFilter(
                    scope=AudienceFilterScope.AUDIENCE_FILTER_SCOPE_ACROSS_ALL_SESSIONS,
                    filter_expression=AudienceFilterExpression(
                        and_group=AudienceFilterExpressionList(
                            filter_expressions=[
                                AudienceFilterExpression(
                                    or_group=AudienceFilterExpressionList(
                                        filter_expressions=[
                                            AudienceFilterExpression(
                                                event_filter=AudienceEventFilter(
                                                    event_name=event_name
                                                )
                                            )
                                        ]
                                    )
                                )
                            ]
                        )
                    ),
                ),
            )
        ],
    )
    return client.create_audience(parent=property_id, audience=audience)


# ---------------------------------------------------------------------------
# Main function
# ---------------------------------------------------------------------------

def push_funnel_audiences(scrape_result: ScrapeResult, customer_id: str, ga4_property_id: str, log=print) -> dict:
    """
    Create 12 funnel audiences in GA4 for the given property.
    Returns summary dict with created, skipped, failed counts and lists.
    """
    brand = scrape_result.brand or "Brand"
    detected_events = scrape_result.dataLayer_events

    client = _build_client()

    log(f"\nCreating funnel audiences in GA4 ({ga4_property_id})...")

    existing = _existing_audience_names(client, ga4_property_id)

    created = []
    skipped = []
    failed = []

    for stage_label, standard_event, stage_desc in FUNNEL_STAGES:
        event_name = _resolve_event_name(standard_event, detected_events)

        for days in DURATIONS:
            display_name = f"{brand} - {stage_label} - {days}d"
            description = f"{brand} - {stage_desc} in the last {days} days"

            if display_name in existing:
                log(f"  [SKIP] {display_name} (already exists, skipped)")
                skipped.append(display_name)
                continue

            try:
                _create_audience(
                    client=client,
                    property_id=ga4_property_id,
                    display_name=display_name,
                    description=description,
                    event_name=event_name,
                    duration_days=days,
                )
                log(f"  [OK]   {display_name}")
                created.append(display_name)
            except Exception as e:
                log(f"  [FAIL] {display_name} - ERROR: {e}")
                failed.append((display_name, str(e)))

            time.sleep(0.3)

    if created:
        log(f"  All {len(created)} audiences syncing to Google Ads account {customer_id} automatically.")

    return {
        "created": created,
        "skipped": skipped,
        "failed": failed,
    }


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys
    sys.path.insert(0, "scripts")
    from scraper import scrape

    url = sys.argv[1] if len(sys.argv) > 1 else input("Website URL: ").strip()
    cid = sys.argv[2] if len(sys.argv) > 2 else input("Google Ads client account ID: ").strip()

    prop_id = lookup_ga4_property(cid)
    if not prop_id:
        prop_id = input(f"Account {cid} not found in accounts.yaml. Enter GA4 property ID (e.g. properties/123456789): ").strip()

    result = scrape(url)
    summary = push_funnel_audiences(result, cid, prop_id)
    print(f"\nGA4 Summary — created: {len(summary['created'])}, "
          f"skipped: {len(summary['skipped'])}, failed: {len(summary['failed'])}")
    if summary["failed"]:
        print("Failed audiences:")
        for name, err in summary["failed"]:
            print(f"  \u2717 {name}: {err}")
