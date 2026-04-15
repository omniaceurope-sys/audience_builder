"""
app.py — Streamlit UI for the Audience Builder Agent.

Run locally:
    streamlit run scripts/app.py

On Streamlit Cloud:
    Credentials are loaded from st.secrets (set in app Settings → Secrets).
    See .streamlit/secrets.toml.template for the required structure.
"""

import io
import json
import os
import sys

import pandas as pd
import streamlit as st
import yaml

# ---------------------------------------------------------------------------
# Bootstrap config files from st.secrets when running on Streamlit Cloud.
# Falls back to local config/ files when running locally.
# ---------------------------------------------------------------------------

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CONFIG = os.path.join(_ROOT, "config")


def _bootstrap_from_secrets():
    """Write config files from st.secrets if they are present."""
    secrets = st.secrets

    # google_ads.yaml
    if "google_ads" in secrets:
        ads = dict(secrets["google_ads"])
        ads["use_proto_plus"] = True
        with open(os.path.join(_CONFIG, "google_ads.yaml"), "w") as f:
            yaml.dump(ads, f)

    # service_account.json
    if "service_account" in secrets:
        with open(os.path.join(_CONFIG, "service_account.json"), "w") as f:
            json.dump(dict(secrets["service_account"]), f, indent=2)

    # accounts.yaml
    if "accounts" in secrets:
        accounts_data = {}
        for account_id, vals in secrets["accounts"].items():
            accounts_data[str(account_id)] = dict(vals)
        payload = {"accounts": accounts_data}
        if "anthropic_api_key" in secrets:
            payload["anthropic_api_key"] = secrets["anthropic_api_key"]
        with open(os.path.join(_CONFIG, "accounts.yaml"), "w") as f:
            yaml.dump(payload, f)
    elif "anthropic_api_key" in secrets:
        # Merge key into existing accounts.yaml if it exists
        accounts_path = os.path.join(_CONFIG, "accounts.yaml")
        if os.path.exists(accounts_path):
            with open(accounts_path, "r") as f:
                existing = yaml.safe_load(f) or {}
            existing["anthropic_api_key"] = secrets["anthropic_api_key"]
            with open(accounts_path, "w") as f:
                yaml.dump(existing, f)


try:
    _bootstrap_from_secrets()
except Exception:
    pass  # Running locally without secrets — config files loaded directly

sys.path.insert(0, os.path.dirname(__file__))
from ga4_audiences import lookup_ga4_property, lookup_account_name, _load_accounts
from google_ads_audiences import run_full_pipeline


# ---------------------------------------------------------------------------
# Page config
# ---------------------------------------------------------------------------

st.set_page_config(
    page_title="Audience Builder",
    page_icon="🎯",
    layout="wide",
)

st.title("🎯 Audience Builder")
st.caption("Scrape a website, generate audiences, push to GA4 & Google Ads.")

# ---------------------------------------------------------------------------
# Sidebar — account picker
# ---------------------------------------------------------------------------

with st.sidebar:
    st.header("Account")

    accounts = _load_accounts()
    account_options = {
        f"{v['name']} ({k})": k
        for k, v in accounts.items()
    }
    account_options["+ Enter manually"] = "__manual__"

    selected_label = st.selectbox("Google Ads account", list(account_options.keys()))
    selected_id = account_options[selected_label]

    if selected_id == "__manual__":
        customer_id = st.text_input("Account ID (10 digits, no dashes)")
        ga4_property_id = st.text_input("GA4 Property ID (e.g. properties/123456789)")
    else:
        customer_id = selected_id
        ga4_property_id = lookup_ga4_property(customer_id)
        st.caption(f"GA4: {ga4_property_id}")

    st.divider()
    st.header("Website")
    url = st.text_input("URL", placeholder="https://example.com")

    run_button = st.button("Run", type="primary", use_container_width=True)

# ---------------------------------------------------------------------------
# Main area — tabs
# ---------------------------------------------------------------------------

tab_log, tab_ga4, tab_ads, tab_interest = st.tabs([
    "📋 Log", "📊 GA4 Audiences", "🎯 Custom Intent", "💡 Interest & Affinity"
])

# ---------------------------------------------------------------------------
# Session state
# ---------------------------------------------------------------------------

if "results" not in st.session_state:
    st.session_state.results = None
if "log_lines" not in st.session_state:
    st.session_state.log_lines = []

# ---------------------------------------------------------------------------
# Run pipeline
# ---------------------------------------------------------------------------

if run_button:
    if not url:
        st.error("Please enter a website URL.")
        st.stop()
    if not customer_id:
        st.error("Please select or enter a Google Ads account ID.")
        st.stop()
    if not ga4_property_id:
        st.error("Please enter a GA4 Property ID.")
        st.stop()

    st.session_state.log_lines = []
    st.session_state.results = None

    log_placeholder = tab_log.empty()

    def log(msg: str):
        st.session_state.log_lines.append(str(msg))
        log_placeholder.code("\n".join(st.session_state.log_lines), language=None)

    with st.spinner("Running pipeline..."):
        try:
            results = run_full_pipeline(
                url=url,
                customer_id=customer_id,
                ga4_property_id=ga4_property_id,
                log=log,
            )
            st.session_state.results = results
            st.success("Done!")
        except Exception as e:
            st.error(f"Pipeline error: {e}")
            st.stop()

# ---------------------------------------------------------------------------
# Display results
# ---------------------------------------------------------------------------

results = st.session_state.results

# Log tab — show persisted log even after rerun
if st.session_state.log_lines:
    with tab_log:
        st.code("\n".join(st.session_state.log_lines), language=None)

if results is None:
    with tab_ga4:
        st.info("Run the pipeline to see results.")
    with tab_ads:
        st.info("Run the pipeline to see results.")
    with tab_interest:
        st.info("Run the pipeline to see results.")
    st.stop()

# --- GA4 tab ---
with tab_ga4:
    ga4 = results["ga4_summary"]
    col1, col2, col3 = st.columns(3)
    col1.metric("Created", len(ga4["created"]))
    col2.metric("Skipped", len(ga4["skipped"]))
    col3.metric("Failed", len(ga4["failed"]))

    if ga4["created"]:
        st.subheader("Created")
        df_created = pd.DataFrame({"Audience Name": ga4["created"]})
        st.dataframe(df_created, use_container_width=True, hide_index=True)

    if ga4["skipped"]:
        st.subheader("Skipped (already exist)")
        st.dataframe(
            pd.DataFrame({"Audience Name": ga4["skipped"]}),
            use_container_width=True, hide_index=True,
        )

    if ga4["failed"]:
        st.subheader("Failed")
        df_failed = pd.DataFrame(ga4["failed"], columns=["Audience Name", "Error"])
        st.dataframe(df_failed, use_container_width=True, hide_index=True)

# --- Custom Intent tab ---
with tab_ads:
    ads = results["ads_summary"]
    col1, col2, col3 = st.columns(3)
    col1.metric("Created", len(ads["created"]))
    col2.metric("Skipped", len(ads["skipped"]))
    col3.metric("Failed", len(ads["failed"]))

    analysis = results["analysis"]
    categories = analysis.get("product_categories", [])
    brand = results["scrape"].brand or "Brand"

    if categories:
        st.subheader("Audience Details")
        for cat in categories:
            audience_name = f"{brand} - Custom Intent - {cat['name']}"
            with st.expander(audience_name):
                col_kw, col_url = st.columns(2)
                with col_kw:
                    st.markdown("**Keywords**")
                    for kw in cat.get("keywords", []):
                        st.markdown(f"- {kw}")
                with col_url:
                    st.markdown("**URLs**")
                    for u in cat.get("urls", []):
                        st.markdown(f"- {u}")

    if ads["failed"]:
        st.subheader("Failed")
        df_failed = pd.DataFrame(ads["failed"], columns=["Audience Name", "Error"])
        st.dataframe(df_failed, use_container_width=True, hide_index=True)

# --- Interest & Affinity tab ---
with tab_interest:
    rows = results["interest_rows"]

    if rows:
        df_interest = pd.DataFrame(rows)
        df_interest.columns = ["Relevance", "Audience Name", "Type", "Reason"]

        # Colour-coded relevance badge via styling
        def highlight_relevance(val):
            colours = {"HIGH": "#1a7f37", "MEDIUM": "#9a6700", "LOW": "#6e6e6e"}
            colour = colours.get(val, "#6e6e6e")
            return f"color: {colour}; font-weight: bold"

        st.dataframe(
            df_interest.style.applymap(highlight_relevance, subset=["Relevance"]),
            use_container_width=True,
            hide_index=True,
            height=600,
        )

        # Download as CSV
        csv_buffer = io.StringIO()
        df_interest.to_csv(csv_buffer, index=False)
        st.download_button(
            label="Download as CSV",
            data=csv_buffer.getvalue().encode("utf-8"),
            file_name=f"{brand}_interest_affinity.csv",
            mime="text/csv",
        )

        # Download as Excel
        excel_buffer = io.BytesIO()
        with pd.ExcelWriter(excel_buffer, engine="openpyxl") as writer:
            df_interest.to_excel(writer, index=False, sheet_name="Interest & Affinity")
        st.download_button(
            label="Download as Excel",
            data=excel_buffer.getvalue(),
            file_name=f"{brand}_interest_affinity.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    else:
        st.info("No interest/affinity recommendations available.")
