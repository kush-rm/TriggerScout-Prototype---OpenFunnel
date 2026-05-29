"""TriggerScout — Streamlit dashboard.

Browse scored signals, filter by bucket/trigger, and view full reasoning
and outreach drafts.

Run with:
    streamlit run dashboard/app.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import streamlit as st

# Make sure src/ is on the path when running from project root
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from triggerscout.models import ScoreBucket, ScoredSignal
from triggerscout.store import SignalStore

# ── Page config ───────────────────────────────────────────────────────────────

st.set_page_config(
    page_title="TriggerScout",
    page_icon="🎯",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Load results ──────────────────────────────────────────────────────────────

RESULTS_DB = Path("results/triggerscout.db")
RESULTS_JSONL = Path("results/scored_signals.jsonl")


@st.cache_data(ttl=30)
def load_results() -> list[dict]:
    """Load CRM-ready records from the JSONL file."""
    if not RESULTS_JSONL.exists():
        return []
    records = []
    with RESULTS_JSONL.open() as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return sorted(records, key=lambda r: r.get("score") or 0, reverse=True)


@st.cache_data(ttl=30)
def load_scored_signals() -> list[ScoredSignal]:
    """Load full ScoredSignal objects from SQLite for detailed view."""
    if not RESULTS_DB.exists():
        return []
    with SignalStore(db_path=RESULTS_DB, results_jsonl=RESULTS_JSONL) as store:
        return store.load_all_results()


# ── Sidebar ───────────────────────────────────────────────────────────────────

with st.sidebar:
    st.image("https://em-content.zobj.net/source/twitter/376/direct-hit_1f3af.png", width=48)
    st.title("TriggerScout")
    st.caption("GTM Intelligence Engine")
    st.divider()

    records = load_results()

    if records:
        # Bucket filter
        all_buckets = ["hot", "warm", "cold"]
        selected_buckets = st.multiselect(
            "Filter by bucket",
            options=all_buckets,
            default=all_buckets,
        )

        # Trigger filter
        all_triggers: set[str] = set()
        for r in records:
            for t in r.get("matched_triggers") or []:
                all_triggers.add(t)
        selected_triggers = st.multiselect(
            "Filter by matched trigger",
            options=sorted(all_triggers),
            default=[],
            placeholder="All triggers",
        )

        # Score range
        min_score, max_score = st.slider("Score range", 0, 100, (0, 100))

        st.divider()
        st.caption(f"Total signals: **{len(records)}**")
        hot = sum(1 for r in records if r.get("bucket") == "hot")
        warm = sum(1 for r in records if r.get("bucket") == "warm")
        cold = sum(1 for r in records if r.get("bucket") == "cold")
        st.caption(f"🔴 Hot: {hot}  🟡 Warm: {warm}  ⚪ Cold: {cold}")
    else:
        selected_buckets = []
        selected_triggers = []
        min_score, max_score = 0, 100

# ── Main content ──────────────────────────────────────────────────────────────

st.markdown("## 🎯 Ranked Signals")

if not records:
    st.info(
        "No results yet. Run `make demo` or `triggerscout run` to process signals, "
        "then refresh this page.",
        icon="ℹ️",
    )
    st.stop()

# Apply filters
filtered = [
    r for r in records
    if (r.get("bucket") in selected_buckets)
    and (min_score <= (r.get("score") or 0) <= max_score)
    and (
        not selected_triggers
        or any(t in (r.get("matched_triggers") or []) for t in selected_triggers)
    )
]

if not filtered:
    st.warning("No signals match the current filters.")
    st.stop()

# ── KPI row ───────────────────────────────────────────────────────────────────

col1, col2, col3, col4 = st.columns(4)
col1.metric("Showing", f"{len(filtered)} signals")
col2.metric("Hot 🔴", sum(1 for r in filtered if r.get("bucket") == "hot"))
col3.metric("Warm 🟡", sum(1 for r in filtered if r.get("bucket") == "warm"))
col4.metric("Avg Score", f"{sum(r.get('score') or 0 for r in filtered) / len(filtered):.0f}")

st.divider()

# ── Signal cards ──────────────────────────────────────────────────────────────

BUCKET_COLORS = {"hot": "🔴", "warm": "🟡", "cold": "⚪"}

for record in filtered:
    bucket = record.get("bucket", "cold")
    score = record.get("score") or 0
    company = record.get("company") or "Unknown"
    event = record.get("event_type") or "?"
    role = record.get("role") or ""
    techs = record.get("technologies") or []
    triggers = record.get("matched_triggers") or []
    rationale = record.get("rationale") or "—"
    outreach = record.get("outreach_angle") or "—"
    action = record.get("recommended_action") or "—"
    url = record.get("url")
    recency = record.get("recency_days")
    tokens = record.get("tokens")
    latency = record.get("latency_ms")

    icon = BUCKET_COLORS.get(bucket, "⚪")
    with st.expander(
        f"{icon} **{company}** — {event}  |  Score: **{score}**  |  {bucket.upper()}",
        expanded=(bucket == "hot"),
    ):
        left, right = st.columns([3, 2])

        with left:
            st.markdown("**Signal summary**")
            if role:
                st.markdown(f"- **Role:** {role}")
            if techs:
                st.markdown(f"- **Technologies:** {', '.join(techs)}")
            if recency is not None:
                st.markdown(f"- **Recency:** {recency} days ago")
            if url:
                st.markdown(f"- **Source:** [{url}]({url})")

            st.markdown("---")
            st.markdown("**Rationale**")
            st.markdown(rationale)

        with right:
            st.markdown("**Matched triggers**")
            if triggers:
                for t in triggers:
                    st.markdown(f"- `{t}`")
            else:
                st.markdown("_None_")

            st.markdown("---")
            st.markdown("**Recommended action**")
            st.info(action)

            st.markdown("**Outreach angle**")
            st.success(outreach)

            if tokens or latency:
                st.caption(
                    f"Tokens: {tokens or '?'} | Latency: {f'{latency:.0f}ms' if latency else '?'}"
                )

st.divider()
st.caption("TriggerScout — portfolio prototype of OpenFunnel's GTM intelligence engine")
