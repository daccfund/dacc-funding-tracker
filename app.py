"""
d/acc Funding Tracker — Admin Data Profiling Utility
Streamlit app for exploring and editing the normalized data model.

Loads from: grantees.json, investments.json (join table), funders.json,
            grant_programs.json, grant_rounds.json
"""

from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
DATA_DIR = Path(__file__).parent / "data"
GRANTEES_PATH = DATA_DIR / "grantees.json"
INVESTMENTS_PATH = DATA_DIR / "investments.json"
FUNDERS_PATH = DATA_DIR / "funders.json"
GRANT_PROGRAMS_PATH = DATA_DIR / "grant_programs.json"
GRANT_ROUNDS_PATH = DATA_DIR / "grant_rounds.json"

REVIEW_STATUS_OPTIONS = [
    "pending_review", "auto_classified", "analyst_reviewed",
    "community_submitted", "rejected",
]
DACC_FLAG_OPTIONS = ["strong", "partial", "adjacent", "borderline", "unclassified"]
STAGE_OPTIONS = ["idea", "prototype", "mvp", "growth", "mature", "unknown"]

st.set_page_config(
    page_title="d/acc Funding Tracker — Data Profiler",
    page_icon="🔬",
    layout="wide",
)


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

def _load_json_list(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path) as f:
        content = f.read().strip()
    if not content:
        return []
    data = json.loads(content)
    if isinstance(data, dict) and "investments" in data:
        return data["investments"]
    return data if isinstance(data, list) else []


def _save_json_list(path: Path, records: list[dict]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2, ensure_ascii=False)


@st.cache_data(ttl=60)
def load_all_data() -> tuple[list[dict], list[dict], list[dict], list[dict], list[dict]]:
    """Returns (grantees, investments, funders, grant_programs, grant_rounds)."""
    grantees = _load_json_list(GRANTEES_PATH)
    investments = [d for d in _load_json_list(INVESTMENTS_PATH) if "grantee_id" in d]
    funders = _load_json_list(FUNDERS_PATH)
    grant_programs = _load_json_list(GRANT_PROGRAMS_PATH)
    grant_rounds = _load_json_list(GRANT_ROUNDS_PATH)
    return grantees, investments, funders, grant_programs, grant_rounds


@st.cache_data(ttl=60)
def build_display_df(
    grantees: tuple[dict, ...],
    investments: tuple[dict, ...],
    funders: tuple[dict, ...],
) -> pd.DataFrame:
    """Flatten grantees + joined investments into a wide DataFrame."""
    funder_by_id = {f["id"]: f["name"] for f in funders}

    inv_by_grantee: dict[str, list[dict]] = {}
    for inv in investments:
        inv_by_grantee.setdefault(inv["grantee_id"], []).append(inv)

    rows = []
    for r in grantees:
        grantee_id = r["id"]
        grantee_invs = inv_by_grantee.get(grantee_id, [])

        dated = sorted([i for i in grantee_invs if i.get("date")], key=lambda x: x["date"], reverse=True)
        latest = dated[0] if dated else (grantee_invs[-1] if grantee_invs else None)

        disclosed = [i["amount_usd"] for i in grantee_invs if i.get("amount_disclosed") and i.get("amount_usd")]
        total_raised = sum(disclosed) if disclosed else None

        lead_funder = ""
        if latest and latest.get("lead_funder_id"):
            lead_funder = funder_by_id.get(latest["lead_funder_id"], latest["lead_funder_id"])

        _four_ds = r.get("four_ds") or {}
        rows.append({
            "_id": grantee_id,
            "name": r.get("name", ""),
            "description": r.get("description", "") or "",
            "dacc_flag": r.get("dacc_flag", "") or "",
            "dacc_score": r.get("dacc_score", 0),
            "quadrant": r.get("quadrant", "") or "",
            "sectors": ", ".join(r.get("sectors") or []),
            "four_ds_defensive":    _four_ds.get("defensive",    0) or 0,
            "four_ds_decentralized": _four_ds.get("decentralized", 0) or 0,
            "four_ds_democratic":   _four_ds.get("democratic",   0) or 0,
            "four_ds_differential": _four_ds.get("differential", 0) or 0,
            "review_status": r.get("review_status", "") or "",
            "stage": r.get("stage", "") or "",
            "ecosystem": ", ".join(r.get("ecosystem") or []),
            "total_raised_usd": total_raised,
            "investment_count": len(grantee_invs),
            "latest_inv_type": latest["investment_type"] if latest else None,
            "latest_inv_date": latest.get("date") if latest else None,
            "latest_inv_source": latest.get("source_url") if latest else None,
            "latest_lead_funder": lead_funder,
            "analyst_notes": r.get("analyst_notes") or "",
            "featured": bool(r.get("featured", False)),
            "open_source": r.get("open_source"),
            "website": r.get("website") or "",
            "github": r.get("github") or "",
            "first_seen": r.get("first_seen", ""),
            "_inv_types": list({i.get("investment_type") for i in grantee_invs if i.get("investment_type")}),
            "_inv_dates": [i["date"] for i in grantee_invs if i.get("date")],
        })
    return pd.DataFrame(rows)



# ---------------------------------------------------------------------------
# Save edits back to JSON
# ---------------------------------------------------------------------------

GRANTEE_EDITABLE = {"review_status", "dacc_flag", "stage", "analyst_notes"}


def save_table_edits(edited_df: pd.DataFrame, original_df: pd.DataFrame) -> int:
    """
    Compare edited_df to original_df. For changed rows, patch grantees.json
    (review_status, dacc_flag, stage) and investments.json (total_raised_usd).
    Returns the number of records updated.
    """
    now = datetime.utcnow().isoformat() + "Z"
    grantees = _load_json_list(GRANTEES_PATH)
    investments = [d for d in _load_json_list(INVESTMENTS_PATH) if "grantee_id" in d]

    grantee_by_id = {r["id"]: r for r in grantees}
    inv_by_grantee: dict[str, list[dict]] = {}
    for inv in investments:
        inv_by_grantee.setdefault(inv["grantee_id"], []).append(inv)

    updated = 0

    for idx in edited_df.index:
        orig_row = original_df.loc[idx]
        edit_row = edited_df.loc[idx]
        grantee_id = orig_row["_id"]
        grantee = grantee_by_id.get(grantee_id)
        if grantee is None:
            continue

        changed = False

        # Grantee-level fields
        for field in GRANTEE_EDITABLE:
            orig_val = orig_row[field] or ""
            new_val = edit_row[field] if edit_row[field] is not None else ""
            # analyst_notes can be cleared to empty; dropdowns require a non-empty value
            if str(orig_val) != str(new_val) and (new_val or field == "analyst_notes"):
                grantee[field] = new_val
                changed = True

        # featured is a bool — handle separately to allow toggling back to False
        if "featured" in orig_row.index and "featured" in edit_row.index:
            orig_featured = bool(orig_row["featured"]) if orig_row["featured"] is not None else False
            new_featured = bool(edit_row["featured"]) if edit_row["featured"] is not None else False
            if orig_featured != new_featured:
                grantee["featured"] = new_featured
                changed = True

        # total_raised_usd → update or create an investment record
        orig_amt = orig_row["total_raised_usd"]
        new_amt = edit_row["total_raised_usd"]
        amt_changed = (
            new_amt is not None
            and not pd.isna(new_amt)
            and str(orig_amt) != str(new_amt)
        )
        if amt_changed:
            grantee_invs = inv_by_grantee.get(grantee_id, [])
            # Find the investment with no disclosed amount to fill in, preferring the latest
            undisclosed = [i for i in grantee_invs if not i.get("amount_disclosed") or not i.get("amount_usd")]
            target = None
            if undisclosed:
                # Pick the latest undisclosed investment
                target = sorted(undisclosed, key=lambda x: x.get("date") or "", reverse=True)[0]
            elif grantee_invs:
                # All have amounts — update the latest one
                target = sorted(grantee_invs, key=lambda x: x.get("date") or "", reverse=True)[0]

            if target is not None:
                target["amount_usd"] = float(new_amt)
                target["amount_disclosed"] = True
                target["last_updated"] = now
                changed = True

        if changed:
            grantee["last_updated"] = now
            updated += 1

    _save_json_list(GRANTEES_PATH, list(grantee_by_id.values()))
    _save_json_list(INVESTMENTS_PATH, investments)
    return updated


# ---------------------------------------------------------------------------
# Load data
# ---------------------------------------------------------------------------

grantees_data, investments_data, funders_data, programs_data, rounds_data = load_all_data()

if not grantees_data:
    st.warning("No grantee data found. Run the pipeline first: `python -m src.pipeline run`")
    st.stop()

display_df = build_display_df(
    tuple(grantees_data),
    tuple(investments_data),
    tuple(funders_data),
)
grantee_by_id = {r["id"]: r for r in grantees_data}

# ---------------------------------------------------------------------------
# Tabs
# ---------------------------------------------------------------------------

tabs = ["Readme", "Website Mockup", "Investment Analysis", "Data Schema"]
tabs.append("Review & Cleanup")

st.warning(
    "**Work in progress:** This data is populated by an automated pipeline and AI-assisted classification. "
    "Investment records are present but full enrichment, including amounts and round details, "
    "is pending manual review. Treat all figures as provisional.",
    icon="⚠️",
)

tab_objects = st.tabs(tabs)
tab_readme = tab_objects[0]
tab_website = tab_objects[1]
tab_investments = tab_objects[2]
tab_schema = tab_objects[3]
tab_rounds = None
tab_table = tab_objects[4]


# ===========================================================================
# TAB 0 — README
# ===========================================================================

with tab_readme:
    st.title("d/acc Funding Tracker")
    st.markdown("""
## Objective

Build a continuously updated, dual-purpose dataset of funding events for d/acc-aligned projects:
a public-facing directory ("What's Getting Funded?") for the community, and a full-fidelity
dataset for analysis, deal flow triage, and AI-assisted inference.

---

## What is powering this?

A config-driven pipeline that discovers, deduplicates, classifies, and exports projects aligned
with the **d/acc** framework — **Defensive · Decentralized · Democratic · Differential**.

- **Discovery** pulls from agent-assisted web search (keyword sweeps, find-similar from known anchors,
investor portfolio sweeps). Community submissions feed a separate intake path.

- **Deduplication** runs fuzzy-match logic against the canonical dataset, auto-merging high-confidence
matches and routing ambiguous candidates to a human review queue.

- **Classification** uses an LLM to score each project on the Four D's rubric (0–3 per dimension,
0–12 total), assign a quadrant (Physical/Digital × Defense/Coordination), tag sectors and technology
primitives, and flag ambiguities for analyst review.

- **Human review** is a lightweight CLI workflow (list, approve, reject, annotate) before any project
surfaces in a consumer output.

- **Export** produces purpose-fit outputs: a public JSON directory for display on the website and a
flat CSV for investment analysis.

---

## Using This App

**Website Mockup** — A public-facing preview of what the community will see. Projects are organised
into four d/acc quadrants (Digital Defense, Physical Defense, Digital Coordination, Physical
Coordination). Click a quadrant card to browse its funded projects, each with funding details,
sector tags, and Four D's scores.

**Investment Analysis** — A research dashboard for analysts. Filter by d/acc flag, quadrant, round
type, or funder to slice the portfolio. Charts cover composition by quadrant and flag, disclosed
capital by quadrant and round type, Four D's alignment scores, sector × quadrant coverage, and a
score-vs-capital scatter plot. A filterable project table and CSV download sit at the bottom.

**Data Schema** — A reference guide to the underlying data model: field definitions, allowed enum
values, and a map of the four export files the pipeline produces.
""")


# ===========================================================================
# TAB 1 — TABLE
# ===========================================================================

with tab_table:
    st.title("Review & Cleanup")
    st.caption(
        "Editable view of `data/grantees.json` joined with investments. "
        "Edit **review_status**, **dacc_flag**, **stage**, **analyst_notes**, **total_raised_usd**, and **featured**, then click Save."
    )

    _edit_cols = {
        "_id":                   st.column_config.TextColumn("ID",              disabled=True, width="small"),
        "name":                  st.column_config.TextColumn("Name",            disabled=True, width="medium"),
        "description":           st.column_config.TextColumn("Description",     disabled=True, width="large"),
        "dacc_flag":             st.column_config.SelectboxColumn("d/acc Flag", options=DACC_FLAG_OPTIONS),
        "dacc_score":            st.column_config.NumberColumn("Score",         disabled=True, format="%d"),
        "quadrant":              st.column_config.TextColumn("Quadrant",        disabled=True),
        "sectors":               st.column_config.TextColumn("Sectors",         disabled=True),
        "four_ds_defensive":     st.column_config.NumberColumn("Defensive",     disabled=True, format="%d", width="small"),
        "four_ds_decentralized": st.column_config.NumberColumn("Decentral.",    disabled=True, format="%d", width="small"),
        "four_ds_democratic":    st.column_config.NumberColumn("Democratic",    disabled=True, format="%d", width="small"),
        "four_ds_differential":  st.column_config.NumberColumn("Differential",  disabled=True, format="%d", width="small"),
        "review_status":         st.column_config.SelectboxColumn("Status",     options=REVIEW_STATUS_OPTIONS),
        "stage":                 st.column_config.SelectboxColumn("Stage",      options=STAGE_OPTIONS),
        "ecosystem":             st.column_config.TextColumn("Ecosystem",       disabled=True),
        "total_raised_usd":      st.column_config.NumberColumn("Raised (USD)",  format="$%.0f"),
        "investment_count":      st.column_config.NumberColumn("# Inv",         disabled=True, width="small"),
        "latest_inv_type":       st.column_config.TextColumn("Latest Type",     disabled=True),
        "latest_inv_date":       st.column_config.TextColumn("Latest Date",     disabled=True),
        "latest_lead_funder":    st.column_config.TextColumn("Lead Funder",     disabled=True),
        "analyst_notes":         st.column_config.TextColumn("Analyst Notes",   width="large"),
        "featured":              st.column_config.CheckboxColumn("Featured"),
        "open_source":           st.column_config.CheckboxColumn("OSS",         disabled=True),
        "website":               st.column_config.LinkColumn("Website",         disabled=True, display_text="link"),
        "github":                st.column_config.LinkColumn("GitHub",          disabled=True, display_text="link"),
        "first_seen":            st.column_config.TextColumn("First Seen",      disabled=True, width="small"),
        "latest_inv_source":     st.column_config.LinkColumn("Source",          disabled=True, display_text="link"),
    }

    _fc1, _fc2 = st.columns(2)
    with _fc1:
        _sel_flags = st.multiselect(
            "d/acc Flag", options=DACC_FLAG_OPTIONS,
            default=list(display_df["dacc_flag"].dropna().unique()),
            key="review_flag_filter",
        )
    with _fc2:
        _sel_statuses = st.multiselect(
            "Review Status", options=REVIEW_STATUS_OPTIONS,
            default=list(display_df["review_status"].dropna().unique()),
            key="review_status_filter",
        )

    _filtered_df = display_df[
        display_df["dacc_flag"].isin(_sel_flags) &
        display_df["review_status"].isin(_sel_statuses)
    ]

    _visible_cols = [c for c in _edit_cols if c in _filtered_df.columns]
    _orig = _filtered_df[_visible_cols].copy()

    _edited = st.data_editor(
        _orig,
        column_config=_edit_cols,
        use_container_width=True,
        hide_index=True,
        num_rows="fixed",
        key="grantee_table_editor",
    )

    if st.button("💾 Save changes", type="primary"):
        _n = save_table_edits(_edited, _orig)
        if _n:
            st.success(f"Saved {_n} record(s). Reloading…")
            st.cache_data.clear()
            st.rerun()
        else:
            st.info("No changes detected.")


# ===========================================================================
# TAB 1 — WEBSITE MOCKUP
# ===========================================================================

WEBSITE_JSON_PATH = DATA_DIR / "exports" / "website.json"

# Quadrant metadata: display name, icon, short tagline
_QUADRANT_META = {
    "digital_defense": {
        "label": "Digital Defense",
        "icon": "🔐",
        "tagline": "Privacy, ZK systems, encrypted communication & censorship resistance",
    },
    "physical_defense": {
        "label": "Physical Defense",
        "icon": "🛡️",
        "tagline": "Biodefense, pandemic preparedness & physical security technologies",
    },
    "digital_coordination": {
        "label": "Digital Coordination",
        "icon": "🗳️",
        "tagline": "Governance tooling, democratic funding & decentralized decision-making",
    },
    "physical_coordination": {
        "label": "Physical Coordination",
        "icon": "⚡",
        "tagline": "Decentralized energy, physical infrastructure & real-world coordination",
    },
}

_FLAG_COLORS = {
    "strong":       ("🟢", "Strong"),
    "partial":      ("🟡", "Partial"),
    "adjacent":     ("🔵", "Adjacent"),
    "borderline":   ("🟠", "Borderline"),
    "unclassified": ("⚪", "Unclassified"),
}

_ROUND_LABELS = {
    "grant_open":    "Open Grant",
    "grant_closed":  "Closed Grant",
    "grant_retro":   "Retro Grant",
    "bounty":        "Bounty",
    "accelerator":   "Accelerator",
    "pre_seed":      "Pre-Seed",
    "seed":          "Seed",
    "series_a":      "Series A",
    "series_b_plus": "Series B+",
    "token_raise":   "Token Raise",
    "strategic":     "Strategic",
    "acquisition":   "Acquisition",
}


def _stars(score: int, max_score: int = 3) -> str:
    """Return an HTML star strip: filled stars up to score, grey for the rest."""
    filled = "★"
    empty  = "★"
    filled_style = "color:#f5c518; font-size:1rem;"
    empty_style  = "color:#444;    font-size:1rem;"
    bits = (
        f'<span style="{filled_style}">{filled}</span>' * score
        + f'<span style="{empty_style}">{empty}</span>' * (max_score - score)
    )
    return bits


def _four_ds_html(four_ds: dict | None) -> str:
    """Render a compact 2×2 Four D's score grid with star ratings."""
    if not four_ds:
        return ""
    dims = [
        ("Defensive",    four_ds.get("defensive",    0)),
        ("Decentralized",four_ds.get("decentralized",0)),
        ("Democratic",   four_ds.get("democratic",   0)),
        ("Differential", four_ds.get("differential", 0)),
    ]
    cells = "".join(
        f'<div style="padding:3px 0">'
        f'<span style="font-size:0.75rem; color:#999; display:inline-block; width:88px">{label}</span>'
        f'{_stars(score)}'
        f'</div>'
        for label, score in dims
    )
    return (
        f'<div style="margin-top:10px; padding-top:8px; border-top:1px solid #333">'
        f'<div style="font-size:0.75rem; color:#888; margin-bottom:4px; font-weight:600">FOUR D\'s</div>'
        f'<div style="display:grid; grid-template-columns:1fr 1fr; column-gap:12px">{cells}</div>'
        f'</div>'
    )


def _fmt_amount(amount_usd, disclosed: bool) -> str:
    if not disclosed or amount_usd is None:
        return "Undisclosed"
    if amount_usd >= 1_000_000:
        return f"${amount_usd / 1_000_000:.1f}M"
    if amount_usd >= 1_000:
        return f"${amount_usd / 1_000:.0f}K"
    return f"${amount_usd:,.0f}"


@st.fragment
def _render_website_tab():
    _title_col, _dl_col = st.columns([4, 1])
    with _title_col:
        st.title("What's Getting Funded in d/acc?")
        st.caption(
            "Public-facing view of `data/exports/website.json` — **strong**, **partial**, and **adjacent** d/acc projects. "
            "Select a quadrant to explore its projects."
        )
    with _dl_col:
        if WEBSITE_JSON_PATH.exists():
            with open(WEBSITE_JSON_PATH, "rb") as _dl:
                st.download_button(
                    label="Download website.json",
                    data=_dl,
                    file_name="website.json",
                    mime="application/json",
                    use_container_width=True,
                )

    if not WEBSITE_JSON_PATH.exists():
        st.warning("No export file found. Run `python -m src.pipeline export` first.")
    else:
        with open(WEBSITE_JSON_PATH, encoding="utf-8") as _f:
            _website_payload = json.load(_f)
        _website_records = _website_payload.get("investments", [])

        # ── Session state for selected quadrant ──────────────────────────────
        if "selected_quadrant" not in st.session_state:
            st.session_state["selected_quadrant"] = "digital_defense"

        # ── Aggregate stats per quadrant ─────────────────────────────────────
        _q_projects: dict[str, list] = {}
        for _rec in _website_records:
            _q = _rec.get("quadrant") or "unclassified"
            _q_projects.setdefault(_q, []).append(_rec)

        def _q_total_raised(projects):
            total = sum(
                rd["amount_usd"]
                for p in projects
                for rd in (p.get("rounds") or [])
                if rd.get("amount_disclosed") and rd.get("amount_usd")
            )
            return total or None

        # ── Top-level summary strip ───────────────────────────────────────────
        _all_flags = [r.get("dacc_flag") for r in _website_records]
        _total_raised_all = _q_total_raised(_website_records)
        _c1, _c2, _c3, _c4, _c5 = st.columns(5)
        _c1.metric("Published Projects", len(_website_records))
        _c2.metric("Strong", _all_flags.count("strong"))
        _c3.metric("Partial", _all_flags.count("partial"))
        _c4.metric("Adjacent", _all_flags.count("adjacent"))
        _c5.metric(
            "Total Raised (disclosed)",
            _fmt_amount(_total_raised_all, _total_raised_all is not None),
        )

        st.divider()

        # ── Quadrant cards ────────────────────────────────────────────────────
        def _toggle_quadrant(qid):
            if st.session_state["selected_quadrant"] == qid:
                st.session_state["selected_quadrant"] = None
            else:
                st.session_state["selected_quadrant"] = qid

        st.subheader("Browse by Quadrant")
        _quad_cols = st.columns(4)
        _quad_order = ["digital_defense", "physical_defense", "digital_coordination", "physical_coordination"]

        for _qi, (_qid, _qcol) in enumerate(zip(_quad_order, _quad_cols)):
            _meta = _QUADRANT_META.get(_qid, {"label": _qid, "icon": "🔹", "tagline": ""})
            _projs = _q_projects.get(_qid, [])
            _raised = _q_total_raised(_projs)
            _strong_cnt = sum(1 for p in _projs if p.get("dacc_flag") == "strong")
            _selected = st.session_state["selected_quadrant"] == _qid

            with _qcol:
                _border = "border: 2px solid #4CAF50; border-radius: 10px; padding: 12px;" if _selected else "border: 1px solid #444; border-radius: 10px; padding: 12px;"
                st.markdown(
                    f"""<div style="{_border} margin-bottom: 8px;">
                    <div style="font-size:2rem; text-align:center">{_meta['icon']}</div>
                    <div style="font-weight:700; font-size:1rem; text-align:center; margin: 4px 0">{_meta['label']}</div>
                    <div style="font-size:0.78rem; color:#aaa; text-align:center; margin-bottom:8px">{_meta['tagline']}</div>
                    <div style="font-size:0.85rem; margin-top:4px; text-align:center">
                        🟢 <b>{_strong_cnt}</b> strong &nbsp;·&nbsp; 💰 {_fmt_amount(_raised, _raised is not None)}
                    </div>
                    </div>""",
                    unsafe_allow_html=True,
                )
                _btn_label = "✓ Selected" if _selected else "Explore →"
                st.button(
                    _btn_label,
                    key=f"quad_btn_{_qid}",
                    use_container_width=True,
                    on_click=_toggle_quadrant,
                    args=(_qid,),
                )

        # ── Project detail cards ──────────────────────────────────────────────
        _sel_q = st.session_state.get("selected_quadrant")
        if _sel_q:
            _sel_meta = _QUADRANT_META.get(_sel_q, {"label": _sel_q, "icon": "🔹"})
            st.divider()
            st.subheader(f"{_sel_meta['icon']} {_sel_meta['label']} — Funded Projects")

            _sel_projs = _q_projects.get(_sel_q, [])
            if not _sel_projs:
                st.info("No published projects in this quadrant yet.")
            else:
                # Sort: featured first, then strong, then by score desc
                _sel_projs = sorted(
                    _sel_projs,
                    key=lambda p: (0 if p.get("featured") else 1, 0 if p.get("dacc_flag") == "strong" else 1, -(p.get("dacc_score") or 0)),
                )

                # Two-column project cards
                _proj_cols = st.columns(2)
                for _pi, _proj in enumerate(_sel_projs):
                    _rounds = _proj.get("rounds") or []
                    _latest_round = _rounds[0] if _rounds else {}
                    _flag = _proj.get("dacc_flag", "unclassified")
                    _flag_icon, _flag_label = _FLAG_COLORS.get(_flag, ("⚪", _flag))
                    _sectors_str = " · ".join(
                        s.replace("_", " ").title() for s in (_proj.get("sectors") or [])
                    )
                    _round_label = _ROUND_LABELS.get(_latest_round.get("round_type", ""), _latest_round.get("round_type", "—"))
                    _amount_str = _fmt_amount(_latest_round.get("amount_usd"), _latest_round.get("amount_disclosed", False))
                    _investors = ", ".join(_latest_round.get("lead_investors") or []) or "—"
                    _score = _proj.get("dacc_score") or 0
                    _website = _proj.get("website") or ""
                    _ecosystem = ", ".join(_proj.get("ecosystem") or []) or "—"
                    _stage = (_proj.get("stage") or "unknown").replace("_", " ").title()
                    _open_src = {True: "✅ Open Source", False: "❌ Closed Source", None: ""}.get(_proj.get("open_source"), "")

                    # Escape all data-sourced text to prevent stray HTML/markdown
                    # in scraped descriptions from breaking the card layout.
                    _name_e       = html.escape(_proj.get("name", ""))
                    _desc_e       = html.escape(_proj.get("description", ""))
                    _sectors_e    = html.escape(_sectors_str or "—")
                    _round_e      = html.escape(_round_label)
                    _amount_e     = html.escape(_amount_str)
                    _investors_e  = html.escape(_investors)
                    _stage_e      = html.escape(_stage)
                    _ecosystem_e  = html.escape(_ecosystem)

                    _open_src_html = (
                        f'<div style="margin-top:8px; font-size:0.78rem; color:#888">{html.escape(_open_src)}</div>'
                        if _open_src else ""
                    )
                    _link_html = (
                        f'<div style="margin-top:10px"><a href="{html.escape(_website)}" target="_blank" '
                        f'style="font-size:0.82rem; color:#4fa3e0; text-decoration:none">'
                        f'🔗 Funding announcement →</a></div>'
                        if _website else ""
                    )
                    _four_ds_block = _four_ds_html(_proj.get("four_ds"))

                    _is_featured = bool(_proj.get("featured", False))
                    _featured_badge = (
                        '<span style="font-size:0.75rem; background:#2d4a1e; color:#7ecf52; '
                        'padding:2px 7px; border-radius:12px; white-space:nowrap; margin-left:6px">★ Featured</span>'
                        if _is_featured else ""
                    )
                    with _proj_cols[_pi % 2]:
                        st.markdown(
                            f"""<div style="border: 1px solid {'#5a8a3a' if _is_featured else '#555'}; border-radius: 10px; padding: 16px; margin-bottom: 14px;">
                            <div style="display:flex; justify-content:space-between; align-items:flex-start; margin-bottom:6px">
                                <span style="font-weight:700; font-size:1.05rem">{_name_e}{_featured_badge}</span>
                                <span style="font-size:0.8rem; background:#2a2a2a; color:#e0e0e0; padding:2px 8px; border-radius:12px; white-space:nowrap">{_flag_icon} {_flag_label}</span>
                            </div>
                            <div style="font-size:0.82rem; color:#bbb; margin-bottom:10px; line-height:1.45">{_desc_e}</div>
                            <div style="display:grid; grid-template-columns:1fr 1fr; gap:6px; font-size:0.82rem">
                                <div>🏷️ <b>Sectors</b><br/><span style="color:#ccc">{_sectors_e}</span></div>
                                <div>🔄 <b>Round Type</b><br/><span style="color:#ccc">{_round_e}</span></div>
                                <div>💰 <b>Funding</b><br/><span style="color:#ccc">{_amount_e}</span></div>
                                <div>🤝 <b>Investor</b><br/><span style="color:#ccc">{_investors_e}</span></div>
                                <div>🌱 <b>Stage</b><br/><span style="color:#ccc">{_stage_e}</span></div>
                                <div>🌐 <b>Ecosystem</b><br/><span style="color:#ccc">{_ecosystem_e}</span></div>
                            </div>
                            {_four_ds_block}{_open_src_html}{_link_html}
                            </div>""",
                            unsafe_allow_html=True,
                        )



with tab_website:
    _render_website_tab()


# ===========================================================================
# TAB 2 — INVESTMENT ANALYSIS
# ===========================================================================

INVESTMENTS_CSV_PATH = DATA_DIR / "exports" / "investments.csv"

# ── Analytics constants ──────────────────────────────────────────────────────
_FLAG_ORDER  = ["strong", "partial", "adjacent", "borderline"]
_FLAG_CHART_COLORS = {
    "strong":     "#4CAF50",
    "partial":    "#FFC107",
    "adjacent":   "#2196F3",
    "borderline": "#FF5722",
}
_DIM_ORDER = ["Defensive", "Decentralized", "Democratic", "Differential"]
_FOUR_DS_COLS = [
    "four_ds.defensive", "four_ds.decentralized",
    "four_ds.democratic", "four_ds.differential",
]


def _load_investments_csv() -> pd.DataFrame:
    """Load and type-cast the investments CSV. Returns empty DF if missing."""
    if not INVESTMENTS_CSV_PATH.exists():
        return pd.DataFrame()
    df = pd.read_csv(INVESTMENTS_CSV_PATH)
    df["total_raised_usd"]        = pd.to_numeric(df["total_raised_usd"],        errors="coerce")
    df["latest_round_amount_usd"] = pd.to_numeric(df["latest_round_amount_usd"], errors="coerce")
    df["dacc_score"]              = pd.to_numeric(df["dacc_score"],              errors="coerce").fillna(0).astype(int)
    # Normalise missing round type to a string so isin() filters work cleanly
    df["latest_round_type"] = df["latest_round_type"].fillna("unknown")
    return df


def _explode_semicolon(
    df: pd.DataFrame, col: str, fill_missing: str = "(untagged)"
) -> pd.DataFrame:
    """Return a copy of df with `col` exploded on semicolons."""
    out = df.copy()
    out[col] = out[col].fillna(fill_missing)
    out = out.assign(**{col: out[col].str.split(";")}).explode(col)
    out[col] = out[col].str.strip()
    return out


def _fmt_capital(val) -> str:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return "—"
    if val >= 1_000_000:
        return f"${val / 1_000_000:.1f}M"
    if val >= 1_000:
        return f"${val / 1_000:.0f}K"
    return f"${val:,.0f}"


@st.fragment
def _render_investments_tab():
    df = _load_investments_csv()

    _title_col, _dl_col = st.columns([4, 1])
    with _title_col:
        st.title("Portfolio Analytics")
        st.caption(
            "Capital allocation research dashboard — `data/exports/investments.csv`. "
            "All charts and metrics react to the filters below."
        )
    with _dl_col:
        if not df.empty:
            st.download_button(
                label="Download investments.csv",
                data=df.to_csv(index=False).encode("utf-8"),
                file_name="investments.csv",
                mime="text/csv",
                use_container_width=True,
            )

    if df.empty:
        st.warning("No export file found. Run `python -m src.pipeline export` first.")
        return

    # ── Filters ───────────────────────────────────────────────────────────────
    _avail_flags   = [f for f in _FLAG_ORDER if f in df["dacc_flag"].unique()]
    _avail_quads   = sorted(df["quadrant"].dropna().unique().tolist())
    _avail_rounds  = sorted(df["latest_round_type"].unique().tolist())
    _avail_funders = sorted(df["lead_investors"].dropna().unique().tolist())

    _fc1, _fc2, _fc3, _fc4 = st.columns(4)
    with _fc1:
        _sel_flags = st.multiselect(
            "d/acc Flag", options=_avail_flags, default=_avail_flags,
            key="inv_flag_filter",
        )
    with _fc2:
        _sel_quads = st.multiselect(
            "Quadrant", options=_avail_quads, default=_avail_quads,
            format_func=lambda x: x.replace("_", " ").title(),
            key="inv_quad_filter",
        )
    with _fc3:
        _sel_rounds = st.multiselect(
            "Round Type", options=_avail_rounds, default=_avail_rounds,
            format_func=lambda x: x.replace("_", " ").title(),
            key="inv_round_filter",
        )
    with _fc4:
        _sel_funders = st.multiselect(
            "Funder", options=_avail_funders, default=[],
            placeholder="All funders",
            key="inv_funder_filter",
        )

    _funder_mask = (
        df["lead_investors"].isin(_sel_funders)
        if _sel_funders else pd.Series(True, index=df.index)
    )
    fdf = df[
        df["dacc_flag"].isin(_sel_flags) &
        df["quadrant"].isin(_sel_quads) &
        df["latest_round_type"].isin(_sel_rounds) &
        _funder_mask
    ].copy()

    if fdf.empty:
        st.warning("No projects match the current filters.")
        return

    # ── KPI strip ─────────────────────────────────────────────────────────────
    _funded_kpi = fdf["total_raised_usd"].dropna()
    _km1, _km2, _km3, _km4, _km5, _km6 = st.columns(6)
    _km1.metric("Strong",     (fdf["dacc_flag"] == "strong").sum())
    _km2.metric("Partial",    (fdf["dacc_flag"] == "partial").sum())
    _km3.metric("Adjacent",   (fdf["dacc_flag"] == "adjacent").sum())
    _km4.metric("Borderline", (fdf["dacc_flag"] == "borderline").sum())
    _km5.metric("Projects",   len(fdf))
    _km6.metric("Disclosed Capital", _fmt_capital(_funded_kpi.sum()) if len(_funded_kpi) else "—")

    st.divider()

    # ── Portfolio Composition ─────────────────────────────────────────────────
    st.subheader("Portfolio Composition")

    _quad_flag = (
        fdf.groupby(["quadrant", "dacc_flag"]).size().reset_index(name="count")
    )
    _quad_flag["quadrant_label"] = _quad_flag["quadrant"].str.replace("_", " ").str.title()

    _chart_a = (
        alt.Chart(_quad_flag)
        .mark_bar()
        .encode(
            x=alt.X("quadrant_label:N", sort="-y", title=None, axis=alt.Axis(labelAngle=-15)),
            y=alt.Y("count:Q", title="# Projects"),
            color=alt.Color(
                "dacc_flag:N",
                scale=alt.Scale(domain=_FLAG_ORDER, range=list(_FLAG_CHART_COLORS.values())),
                legend=alt.Legend(title="Flag"),
            ),
            order=alt.Order("dacc_flag:N", sort="ascending"),
            tooltip=[
                alt.Tooltip("quadrant_label:N", title="Quadrant"),
                alt.Tooltip("dacc_flag:N",      title="Flag"),
                alt.Tooltip("count:Q",          title="Projects"),
            ],
        )
        .properties(title="Projects by Quadrant & Flag", height=260)
    )

    _flag_counts = (
        fdf["dacc_flag"].value_counts()
        .reindex(_FLAG_ORDER, fill_value=0)
        .reset_index()
    )
    _flag_counts.columns = ["flag", "count"]
    _flag_counts["pct"] = (
        _flag_counts["count"] / _flag_counts["count"].sum() * 100
    ).round(1)

    _chart_b = (
        alt.Chart(_flag_counts)
        .mark_bar(cornerRadiusTopRight=3, cornerRadiusBottomRight=3)
        .encode(
            y=alt.Y("flag:N", sort=_FLAG_ORDER, title=None, axis=alt.Axis(labelFontSize=12)),
            x=alt.X("count:Q", title="# Projects"),
            color=alt.Color(
                "flag:N",
                scale=alt.Scale(domain=_FLAG_ORDER, range=list(_FLAG_CHART_COLORS.values())),
                legend=None,
            ),
            tooltip=[
                alt.Tooltip("flag:N",  title="Flag"),
                alt.Tooltip("count:Q", title="Projects"),
                alt.Tooltip("pct:Q",   title="% of total", format=".1f"),
            ],
        )
        .properties(title="d/acc Flag Distribution", height=160)
    )

    _col_a, _col_b = st.columns([3, 2])
    with _col_a:
        st.altair_chart(_chart_a, use_container_width=True)
    with _col_b:
        st.altair_chart(_chart_b, use_container_width=True)

    _funded_df = fdf[fdf["total_raised_usd"].notna()].copy()
    _funded_df["capital_M"] = _funded_df["total_raised_usd"] / 1_000_000

    if not _funded_df.empty:
        _cap_quad = (
            _funded_df.groupby("quadrant")["total_raised_usd"].sum().reset_index()
        )
        _cap_quad["quadrant_label"] = _cap_quad["quadrant"].str.replace("_", " ").str.title()
        _cap_quad["capital_M"]      = (_cap_quad["total_raised_usd"] / 1_000_000).round(2)

        _chart_c = (
            alt.Chart(_cap_quad)
            .mark_bar(cornerRadiusTopRight=3, cornerRadiusBottomRight=3)
            .encode(
                y=alt.Y("quadrant_label:N", sort="-x", title=None),
                x=alt.X("capital_M:Q", title="Disclosed Capital ($M)"),
                color=alt.Color("quadrant_label:N", legend=None),
                tooltip=[
                    alt.Tooltip("quadrant_label:N", title="Quadrant"),
                    alt.Tooltip("capital_M:Q",      title="Capital ($M)", format=".2f"),
                ],
            )
            .properties(title="Disclosed Capital by Quadrant", height=280)
        )

        _cap_round = (
            _funded_df.groupby("latest_round_type")["total_raised_usd"].sum()
            .reset_index()
            .rename(columns={"latest_round_type": "round_type"})
        )
        _cap_round["round_label"] = _cap_round["round_type"].str.replace("_", " ").str.title()
        _cap_round["capital_M"]   = (_cap_round["total_raised_usd"] / 1_000_000).round(2)
        _cap_round = _cap_round[_cap_round["total_raised_usd"] > 0].sort_values(
            "total_raised_usd", ascending=False
        )

        _chart_d = (
            alt.Chart(_cap_round)
            .mark_bar(cornerRadiusTopRight=3, cornerRadiusBottomRight=3)
            .encode(
                y=alt.Y("round_label:N", sort="-x", title=None),
                x=alt.X("capital_M:Q", title="Disclosed Capital ($M)"),
                color=alt.Color("round_label:N", legend=None),
                tooltip=[
                    alt.Tooltip("round_label:N", title="Round Type"),
                    alt.Tooltip("capital_M:Q",   title="Capital ($M)", format=".2f"),
                ],
            )
            .properties(title="Capital by Round Type", height=280)
        )

        _col_c, _col_d = st.columns(2)
        with _col_c:
            st.altair_chart(_chart_c, use_container_width=True)
        with _col_d:
            st.altair_chart(_chart_d, use_container_width=True)
    else:
        st.info("No disclosed funding data for the current filter selection.")

    st.divider()

    # ── d/acc Alignment Quality ───────────────────────────────────────────────
    st.subheader("d/acc Alignment Quality")

    _four_ds_melted = fdf.melt(
        id_vars=["dacc_flag"],
        value_vars=_FOUR_DS_COLS,
        var_name="dimension",
        value_name="score",
    )
    _four_ds_melted["dimension"] = (
        _four_ds_melted["dimension"]
        .str.replace("four_ds.", "", regex=False)
        .str.title()
    )
    _four_ds_agg = (
        _four_ds_melted.groupby(["dacc_flag", "dimension"])["score"]
        .mean().reset_index()
    )
    _flags_present = [f for f in _FLAG_ORDER if f in fdf["dacc_flag"].unique()]

    _chart_e = (
        alt.Chart(_four_ds_agg[_four_ds_agg["dacc_flag"].isin(_flags_present)])
        .mark_bar()
        .encode(
            x=alt.X("dimension:N", sort=_DIM_ORDER, title=None, axis=alt.Axis(labelAngle=0)),
            y=alt.Y("score:Q", scale=alt.Scale(domain=[0, 3]), title="Avg Score (0–3)"),
            color=alt.Color(
                "dacc_flag:N",
                scale=alt.Scale(domain=_FLAG_ORDER, range=list(_FLAG_CHART_COLORS.values())),
                legend=alt.Legend(title="Flag"),
            ),
            xOffset=alt.XOffset("dacc_flag:N", sort=_flags_present),
            tooltip=[
                alt.Tooltip("dacc_flag:N",  title="Flag"),
                alt.Tooltip("dimension:N",  title="Dimension"),
                alt.Tooltip("score:Q",      title="Avg Score", format=".2f"),
            ],
        )
        .properties(title="Four D's Mean Score by Flag", height=260)
    )

    st.altair_chart(_chart_e, use_container_width=True)

    if not _funded_df.empty:
        _scatter_df = _funded_df.copy()
        _scatter_df["raised_M"]       = (_scatter_df["total_raised_usd"] / 1_000_000).round(2)
        _scatter_df["quadrant_label"] = _scatter_df["quadrant"].str.replace("_", " ").str.title()
        _label_threshold = (
            _scatter_df["raised_M"].quantile(0.75) if len(_scatter_df) > 4 else 0
        )

        _chart_g = (
            alt.Chart(_scatter_df)
            .mark_circle(opacity=0.8, size=110)
            .encode(
                x=alt.X("dacc_score:Q", scale=alt.Scale(domain=[0, 12]), title="d/acc Score"),
                y=alt.Y("raised_M:Q", title="Total Raised ($M)"),
                color=alt.Color(
                    "dacc_flag:N",
                    scale=alt.Scale(domain=_FLAG_ORDER, range=list(_FLAG_CHART_COLORS.values())),
                    legend=alt.Legend(title="Flag"),
                ),
                shape=alt.Shape("quadrant_label:N", legend=alt.Legend(title="Quadrant")),
                tooltip=[
                    alt.Tooltip("name:N",               title="Project"),
                    alt.Tooltip("dacc_score:Q",         title="Score"),
                    alt.Tooltip("raised_M:Q",           title="Raised ($M)", format=".2f"),
                    alt.Tooltip("dacc_flag:N",          title="Flag"),
                    alt.Tooltip("quadrant_label:N",     title="Quadrant"),
                    alt.Tooltip("latest_round_type:N",  title="Round"),
                ],
            )
        )
        _chart_g_labels = (
            alt.Chart(_scatter_df)
            .mark_text(align="left", dx=8, fontSize=10, color="#999")
            .encode(
                x=alt.X("dacc_score:Q"),
                y=alt.Y("raised_M:Q"),
                text=alt.condition(
                    alt.datum.raised_M > _label_threshold,
                    alt.Text("name:N"),
                    alt.value(""),
                ),
            )
        )
        st.altair_chart(
            (_chart_g + _chart_g_labels).properties(
                title="d/acc Score vs. Disclosed Capital (funded projects only)",
                height=320,
            ),
            use_container_width=True,
        )
        st.caption(
            f"Showing {len(_scatter_df)} of {len(fdf)} projects with disclosed funding. "
            f"{len(fdf) - len(_scatter_df)} projects have no disclosed amount."
        )

    st.divider()

    # ── Sector & Ecosystem Coverage ───────────────────────────────────────────
    st.subheader("Sector & Ecosystem Coverage")

    _heat_df = _explode_semicolon(fdf[["quadrant", "sectors"]].copy(), "sectors")
    _heat_df["quadrant_label"] = _heat_df["quadrant"].str.replace("_", " ").str.title()
    _heat_df["sector_label"]   = _heat_df["sectors"].str.replace("_", " ").str.title()
    _heat_agg = (
        _heat_df.groupby(["quadrant_label", "sector_label"])
        .size().reset_index(name="count")
    )
    _n_sectors = _heat_agg["sector_label"].nunique()

    _chart_h = (
        alt.Chart(_heat_agg)
        .mark_rect()
        .encode(
            x=alt.X("quadrant_label:N", title=None, axis=alt.Axis(labelAngle=-15)),
            y=alt.Y("sector_label:N", title=None),
            color=alt.Color(
                "count:Q",
                scale=alt.Scale(scheme="blues"),
                legend=alt.Legend(title="Projects"),
            ),
            tooltip=[
                alt.Tooltip("quadrant_label:N", title="Quadrant"),
                alt.Tooltip("sector_label:N",   title="Sector"),
                alt.Tooltip("count:Q",          title="# Projects"),
            ],
        )
    ) + (
        alt.Chart(_heat_agg)
        .mark_text(baseline="middle", fontSize=12)
        .encode(
            x=alt.X("quadrant_label:N"),
            y=alt.Y("sector_label:N"),
            text=alt.Text("count:Q"),
            color=alt.condition(
                alt.datum.count > 5,
                alt.value("white"),
                alt.value("#333"),
            ),
        )
    )
    _chart_h = _chart_h.properties(
        title="Sector × Quadrant Coverage",
        height=max(260, _n_sectors * 24),
    )

    _eco_df = _explode_semicolon(fdf[["ecosystem"]].copy(), "ecosystem", fill_missing="")
    _eco_df = _eco_df[_eco_df["ecosystem"] != ""]

    _col_h, _col_i = st.columns([3, 2])
    with _col_h:
        st.altair_chart(_chart_h, use_container_width=True)
    with _col_i:
        if not _eco_df.empty:
            _top_eco = (
                _eco_df.groupby("ecosystem").size()
                .reset_index(name="count")
                .sort_values("count", ascending=False)
                .head(10)
            )
            _chart_i = (
                alt.Chart(_top_eco)
                .mark_bar(cornerRadiusTopRight=3, cornerRadiusBottomRight=3)
                .encode(
                    y=alt.Y("ecosystem:N", sort="-x", title=None),
                    x=alt.X("count:Q", title="# Projects"),
                    color=alt.Color(
                        "count:Q",
                        scale=alt.Scale(scheme="tealblues"),
                        legend=None,
                    ),
                    tooltip=[
                        alt.Tooltip("ecosystem:N", title="Ecosystem"),
                        alt.Tooltip("count:Q",     title="Projects"),
                    ],
                )
                .properties(title="Top 10 Ecosystems", height=260)
            )
            st.altair_chart(_chart_i, use_container_width=True)
        else:
            st.info("No ecosystem data for the current selection.")

    st.divider()

    # ── Project Explorer ──────────────────────────────────────────────────────
    st.subheader(f"Project Explorer — {len(fdf)} projects")

    _table_cols = [
        "name", "dacc_flag", "dacc_score", "quadrant", "sectors",
        "latest_round_type", "total_raised_usd", "lead_investors",
        "website", "classification_notes",
    ]
    st.dataframe(
        fdf[_table_cols].reset_index(drop=True),
        column_config={
            "name":                 st.column_config.TextColumn("Project",       width="medium"),
            "dacc_flag":            st.column_config.TextColumn("Flag",          width="small"),
            "dacc_score":           st.column_config.NumberColumn("Score",       format="%d / 11", width="small"),
            "quadrant":             st.column_config.TextColumn("Quadrant"),
            "sectors":              st.column_config.TextColumn("Sectors"),
            "latest_round_type":    st.column_config.TextColumn("Round Type"),
            "total_raised_usd":     st.column_config.NumberColumn("Raised (USD)", format="$%.0f"),
            "lead_investors":       st.column_config.TextColumn("Lead Investors"),
            "website":              st.column_config.LinkColumn("Source",         display_text="link"),
            "classification_notes": st.column_config.TextColumn("Notes",         width="large"),
        },
        use_container_width=True,
        hide_index=True,
        height=420,
    )


with tab_investments:
    _render_investments_tab()


# ===========================================================================
# TAB 4 — DATA SCHEMA
# ===========================================================================

with tab_schema:
    st.title("Data Schema Reference")
    st.caption(
        "A guide to the three core entities in this repo — **Grantees**, **Investments**, and **Funders** — "
        "with field descriptions, allowed values, and real examples from the live dataset."
    )

    # ── Entity relationship diagram (text) ──────────────────────────────────
    st.subheader("Entity Overview")
    st.markdown("""
| Entity | File | Description |
|---|---|---|
| **Grantee** | `data/grantees.json` | A project, protocol, or team that received funding. Central entity — holds identity, classification, and provenance. |
| **Investment** | `data/investments.json` | A funding event linking a Grantee to a Funder. One grantee can have many investments. |
| **Funder** | `data/funders.json` | An investor, grant program, DAO, or institution that deployed capital. |

Relationships: `Investment.grantee_id → Grantee.id` · `Investment.lead_funder_id → Funder.id`
""")

    st.divider()

    # ── GRANTEE ─────────────────────────────────────────────────────────────
    with st.expander("Grantee — full field reference", expanded=True):
        st.markdown("**Source file:** `data/grantees.json`")
        st.dataframe(
            pd.DataFrame([
                # Identity
                {"Field": "id", "Type": "string", "Example": "valthos-5e5eb190", "Notes": "Slug + UUID suffix. Immutable primary key."},
                {"Field": "name", "Type": "string", "Example": "Valthos", "Notes": "Display name of the project or team."},
                {"Field": "type", "Type": "enum", "Example": "startup", "Notes": "startup · research_group · protocol · individual · dao · nonprofit · other"},
                {"Field": "description", "Type": "string", "Example": "An AI biodefense startup…", "Notes": "Free-text description. Sent to LLM during classification."},
                {"Field": "website", "Type": "string", "Example": "https://valthos.ai", "Notes": "Primary URL. Nullable."},
                {"Field": "github", "Type": "string", "Example": "https://github.com/acme", "Notes": "GitHub org or repo URL. Used as a dedup key."},
                {"Field": "twitter", "Type": "string", "Example": "@valthos", "Notes": "Twitter/X handle. Nullable."},
                {"Field": "founded_year", "Type": "integer", "Example": "2023", "Notes": "Year founded. Nullable."},
                {"Field": "open_source", "Type": "boolean", "Example": "true", "Notes": "Whether code is publicly licensed. Nullable."},
                {"Field": "stage", "Type": "enum", "Example": "seed", "Notes": "idea · prototype · mvp · growth · mature · unknown"},
                {"Field": "ecosystem", "Type": "list[string]", "Example": '["ethereum", "arbitrum"]', "Notes": "Blockchain/protocol ecosystems the project operates in."},
                {"Field": "geographic_focus", "Type": "list[string]", "Example": '["global", "usa"]', "Notes": "Regions the project primarily targets."},
                {"Field": "founders", "Type": "list[string]", "Example": '["Alice Smith"]', "Notes": "Founder names. Used as a fuzzy dedup signal."},
                {"Field": "key_team", "Type": "list[string]", "Example": '["Bob Jones (CTO)"]', "Notes": "Other notable team members."},
                # Classification
                {"Field": "dacc_flag", "Type": "enum", "Example": "strong", "Notes": "strong · partial · adjacent · borderline · unclassified"},
                {"Field": "dacc_score", "Type": "integer 0–12", "Example": "9", "Notes": "Sum of four_ds scores (each 0–3)."},
                {"Field": "four_ds.defensive", "Type": "integer 0–3", "Example": "2", "Notes": "How well the project strengthens defensive capabilities."},
                {"Field": "four_ds.decentralized", "Type": "integer 0–3", "Example": "3", "Notes": "Degree of decentralization / censorship resistance."},
                {"Field": "four_ds.democratic", "Type": "integer 0–3", "Example": "2", "Notes": "Breadth of access and community governance."},
                {"Field": "four_ds.differential", "Type": "integer 0–3", "Example": "2", "Notes": "Whether tech advantage accrues more to defenders than attackers."},
                {"Field": "quadrant", "Type": "enum", "Example": "physical_defense", "Notes": "Taxonomy quadrant. See taxonomy.yaml for all values."},
                {"Field": "sectors", "Type": "list[string]", "Example": '["biodefense_health"]', "Notes": "Taxonomy sector tags. Multiple allowed."},
                {"Field": "primitives", "Type": "list[string]", "Example": '["zk_proofs"]', "Notes": "Technology primitives. Multiple allowed."},
                {"Field": "classification_notes", "Type": "string", "Example": "Strong defensive posture but…", "Notes": "LLM reasoning summary for the classification decision."},
                {"Field": "ambiguity_flags", "Type": "list[string]", "Example": '["dual-use risk"]', "Notes": "Edge-case flags raised during classification."},
                # Provenance
                {"Field": "review_status", "Type": "enum", "Example": "auto_classified", "Notes": "pending_review · auto_classified · analyst_reviewed · community_submitted · rejected"},
                {"Field": "analyst_notes", "Type": "string", "Example": "Confirmed via founder call", "Notes": "Free-text human notes. Editable in the Table tab."},
                {"Field": "sources", "Type": "list[string]", "Example": '["web_search_keywords"]', "Notes": "Adapter IDs that contributed data for this record."},
                {"Field": "first_seen", "Type": "date", "Example": "2026-04-15", "Notes": "ISO date when the record was first ingested."},
                {"Field": "last_updated", "Type": "datetime", "Example": "2026-04-15T07:24:09Z", "Notes": "ISO datetime of the last write."},
            ]),
            use_container_width=True,
            hide_index=True,
        )

    # ── INVESTMENT ──────────────────────────────────────────────────────────
    with st.expander("Investment — full field reference"):
        st.markdown("**Source file:** `data/investments.json`  ·  One row per funding event.")
        st.dataframe(
            pd.DataFrame([
                {"Field": "id", "Type": "UUID", "Example": "90494c7f-fdfa-4631-85c4-c1ad9b2d8d65", "Notes": "Primary key. Auto-generated on ingest."},
                {"Field": "grantee_id", "Type": "string (FK)", "Example": "valthos-5e5eb190", "Notes": "→ Grantee.id"},
                {"Field": "lead_funder_id", "Type": "string (FK)", "Example": "openai-startup-fund", "Notes": "→ Funder.id. Nullable."},
                {"Field": "co_funder_ids", "Type": "list[string] (FK)", "Example": '["lux-capital", "founders-fund"]', "Notes": "→ Funder.id[]. Co-investors on this round."},
                {"Field": "grant_round_id", "Type": "string (FK)", "Example": "gitcoin-gg21", "Notes": "→ GrantRound.id. Only set for grant-program investments."},
                {"Field": "investment_type", "Type": "enum", "Example": "seed", "Notes": "grant_open · grant_closed · grant_retro · bounty · accelerator · pre_seed · seed · series_a · series_b_plus · token_raise · strategic · acquisition"},
                {"Field": "date", "Type": "date", "Example": "2024-11-01", "Notes": "ISO date of the funding event. Nullable if unknown."},
                {"Field": "amount_usd", "Type": "float", "Example": "30000000", "Notes": "Amount in USD. Nullable if undisclosed."},
                {"Field": "amount_disclosed", "Type": "boolean", "Example": "true", "Notes": "Whether the amount is publicly known."},
                {"Field": "source_url", "Type": "string", "Example": "https://techcrunch.com/…", "Notes": "URL where this investment was sourced from."},
                {"Field": "confidence", "Type": "enum", "Example": "high", "Notes": "high · medium · low — adapter's confidence in the data accuracy."},
                {"Field": "notes", "Type": "string", "Example": "", "Notes": "Free-text notes on this investment event."},
                {"Field": "sources", "Type": "list[string]", "Example": '["web_search_keywords"]', "Notes": "Adapter IDs that contributed this record."},
                {"Field": "first_seen", "Type": "date", "Example": "2026-04-15", "Notes": "ISO date first ingested."},
                {"Field": "last_updated", "Type": "datetime", "Example": "2026-04-15T07:24:09Z", "Notes": "ISO datetime of last write."},
            ]),
            use_container_width=True,
            hide_index=True,
        )

    # ── FUNDER ──────────────────────────────────────────────────────────────
    with st.expander("Funder — full field reference"):
        st.markdown("**Source file:** `data/funders.json`  ·  Investors, grant programs, DAOs, or institutions.")
        st.dataframe(
            pd.DataFrame([
                {"Field": "id", "Type": "string", "Example": "openai-startup-fund", "Notes": "Slug-style primary key. Auto-generated from name."},
                {"Field": "name", "Type": "string", "Example": "OpenAI Startup Fund", "Notes": "Display name."},
                {"Field": "aliases", "Type": "list[string]", "Example": '["OpenAI Fund"]', "Notes": "Alternative names used for fuzzy dedup."},
                {"Field": "type", "Type": "enum", "Example": "vc", "Notes": "vc · foundation · dao · protocol · government · corporate · individual · other"},
                {"Field": "website", "Type": "string", "Example": "https://fund.openai.com", "Notes": "Primary URL. Nullable."},
                {"Field": "dacc_aligned", "Type": "boolean", "Example": "true", "Notes": "Whether the funder's mission aligns with d/acc values. Nullable = unknown."},
                {"Field": "dacc_notes", "Type": "string", "Example": "Focus on AI safety…", "Notes": "Analyst notes on the funder's d/acc alignment."},
                {"Field": "headquarters", "Type": "string", "Example": "San Francisco, CA", "Notes": "Physical HQ location. Nullable."},
                {"Field": "ecosystem_focus", "Type": "list[string]", "Example": '["ethereum"]', "Notes": "Blockchain/protocol ecosystems the funder primarily backs."},
                {"Field": "first_seen", "Type": "date", "Example": "2026-04-15", "Notes": "ISO date first ingested."},
                {"Field": "last_updated", "Type": "datetime", "Example": "2026-04-15", "Notes": "ISO datetime of last write."},
            ]),
            use_container_width=True,
            hide_index=True,
        )

    st.divider()

    # ── Enum quick-reference ─────────────────────────────────────────────────
    st.subheader("Enum Quick Reference")

    sc1, sc2, sc3 = st.columns(3)

    with sc1:
        st.markdown("**`dacc_flag`** — classification outcome")
        st.dataframe(pd.DataFrame([
            {"Value": "strong",      "Meaning": "Core d/acc alignment (score ≥ 9)"},
            {"Value": "partial",     "Meaning": "Meaningful alignment (score 6–8)"},
            {"Value": "adjacent",    "Meaning": "Loosely related (score 3–5)"},
            {"Value": "borderline",  "Meaning": "Edge case — needs analyst review"},
            {"Value": "unclassified","Meaning": "Not yet sent to LLM"},
        ]), hide_index=True, use_container_width=True)

    with sc2:
        st.markdown("**`review_status`** — workflow state")
        st.dataframe(pd.DataFrame([
            {"Value": "pending_review",      "Meaning": "Newly ingested, awaiting action"},
            {"Value": "auto_classified",     "Meaning": "LLM classification applied"},
            {"Value": "analyst_reviewed",    "Meaning": "Human has reviewed and approved"},
            {"Value": "community_submitted", "Meaning": "Submitted via community channel"},
            {"Value": "rejected",            "Meaning": "Duplicate or out-of-scope; skipped in classify"},
        ]), hide_index=True, use_container_width=True)

    with sc3:
        st.markdown("**`investment_type`** — funding round category")
        st.dataframe(pd.DataFrame([
            {"Value": "grant_open",    "Meaning": "Open / public grant program"},
            {"Value": "grant_closed",  "Meaning": "Curated / invite-only grant"},
            {"Value": "grant_retro",   "Meaning": "Retroactive grant / RPGF"},
            {"Value": "bounty",        "Meaning": "Bounty or hackathon prize"},
            {"Value": "accelerator",   "Meaning": "Accelerator / incubator program"},
            {"Value": "pre_seed",      "Meaning": "Pre-seed round"},
            {"Value": "seed",          "Meaning": "Seed round"},
            {"Value": "series_a",      "Meaning": "Series A"},
            {"Value": "series_b_plus", "Meaning": "Series B or later"},
            {"Value": "token_raise",   "Meaning": "ICO / IDO / token sale"},
            {"Value": "strategic",     "Meaning": "Strategic / DAO treasury investment"},
            {"Value": "acquisition",   "Meaning": "Acquisition"},
        ]), hide_index=True, use_container_width=True)

    st.divider()

    # ── Export outputs ───────────────────────────────────────────────────────
    st.subheader("Export Files")
    st.markdown("Run `python -m src.pipeline export` to regenerate all four files from the live dataset.")
    st.dataframe(
        pd.DataFrame([
            {"File": "data/exports/website.json",      "Format": "JSON", "Filter": "dacc_flag: strong, partial, adjacent", "Audience": "Public website feed — internal fields stripped"},
            {"File": "data/exports/agent_context.json","Format": "JSON", "Filter": "None (all records)",         "Audience": "AI agent — includes embedded taxonomy + rubric"},
            {"File": "data/exports/investments.csv",   "Format": "CSV",  "Filter": "None (all records)",         "Audience": "Analyst spreadsheet — Four D's as separate columns"},
            {"File": "data/exports/deal_flow.json",    "Format": "JSON", "Filter": "strong/partial + idea/prototype/mvp", "Audience": "Investment team deal pipeline"},
        ]),
        use_container_width=True,
        hide_index=True,
    )


# ===========================================================================
# TAB 5 — GRANT ROUNDS
# ===========================================================================

if tab_rounds is not None:
    with tab_rounds:
        st.title("Grant Programs & Rounds")

        program_by_id = {p["id"]: p for p in programs_data}
        funder_by_id_gr = {f["id"]: f for f in funders_data}

        inv_by_grantee_gr: dict[str, list[dict]] = {}
        for inv in investments_data:
            inv_by_grantee_gr.setdefault(inv["grantee_id"], []).append(inv)

        grantees_per_round: dict[str, list[str]] = {}
        amount_per_round: dict[str, float] = {}
        for inv in investments_data:
            rid = inv.get("grant_round_id")
            if rid:
                grantees_per_round.setdefault(rid, []).append(inv["grantee_id"])
                if inv.get("amount_disclosed") and inv.get("amount_usd"):
                    amount_per_round[rid] = amount_per_round.get(rid, 0) + inv["amount_usd"]

        rounds_rows = []
        for r in rounds_data:
            prog = program_by_id.get(r.get("program_id") or "")
            prog_name = prog["name"] if prog else r.get("program_id", "")
            fid = prog.get("funder_id") if prog else None
            funder_rec = funder_by_id_gr.get(fid) if fid else None
            funder_name = funder_rec["name"] if funder_rec else fid or ""
            rid = r["id"]
            rounds_rows.append({
                "Round": r["name"],
                "Program": prog_name,
                "Funder": funder_name,
                "Round #": r.get("round_number"),
                "Open Date": r.get("open_date", ""),
                "Close Date": r.get("close_date", ""),
                "Budget (USD)": r.get("total_budget_usd"),
                "# Grantees": len(set(grantees_per_round.get(rid, []))),
                "Deployed (USD)": amount_per_round.get(rid),
                "_id": rid,
            })

        rounds_display_df = pd.DataFrame(rounds_rows).sort_values("Open Date", ascending=False, na_position="last")

        st.dataframe(
            rounds_display_df.drop(columns=["_id"]).reset_index(drop=True),
            column_config={
                "Budget (USD)": st.column_config.NumberColumn(format="$%,.0f"),
                "Deployed (USD)": st.column_config.NumberColumn(format="$%,.0f"),
            },
            use_container_width=True,
            hide_index=True,
        )

        st.divider()
        st.subheader("Drill into a Round")

        round_names = [r["Round"] for r in rounds_rows]
        if round_names:
            selected_round_name = st.selectbox("Select round", round_names)
            selected_round_row = next((r for r in rounds_rows if r["Round"] == selected_round_name), None)
            if selected_round_row:
                rid = selected_round_row["_id"]
                st.markdown(f"**Grantees funded in {selected_round_name}:**")

                round_grantee_ids = list(set(grantees_per_round.get(rid, [])))
                round_grantees = [grantee_by_id[gid] for gid in round_grantee_ids if gid in grantee_by_id]
                if round_grantees:
                    st.dataframe(
                        pd.DataFrame([
                            {
                                "Name": g["name"],
                                "d/acc Flag": g.get("dacc_flag", ""),
                                "Stage": g.get("stage", ""),
                                "Sectors": ", ".join(g.get("sectors") or []),
                            }
                            for g in round_grantees
                        ]),
                        use_container_width=True,
                        hide_index=True,
                    )
                else:
                    st.info("No linked grantees found. Investments may need grant_round_id populated.")
