"""
Ad Approval – review every ad before it can be published
========================================================
Shows each ad (Search text, Demand Gen text, image ads, videos) with its rule results,
judge flags and media checks; the approver approves, rejects (with reasons) or regenerates.
Spec: docs/approval_screen_spec.md
"""

from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

from ad_pipeline import (  # noqa: E402
    REJECT_REASONS, approved_items, blocking_reasons, current_decision, feedback_from, load_decisions,
    needs_acknowledgement, record_decision, run_images, run_text, run_videos,
)
from ad_rules import CAMPAIGN_LABELS, LIMITS  # noqa: E402
from ad_text import default_keywords  # noqa: E402
from image_ads import slug  # noqa: E402
from project_data import RenderInfo, filter_approved_renders, parse_project_json  # noqa: E402

st.set_page_config(page_title="Ad Approval", page_icon="✅", layout="wide")

st.markdown("""
<style>
.aq-ad { background: rgba(127,127,127,.06); border: 1px solid rgba(127,127,127,.25); border-radius: 10px; padding: 14px 16px; }
.aq-ad .sp { font-size: 12px; opacity: .75; }
.aq-ad .hl { color: #1a5fd0; font-size: 18px; line-height: 1.3; margin: 4px 0; }
.aq-ad .ds { font-size: 14px; opacity: .9; }
.aq-pill { display: inline-block; padding: 1px 10px; border-radius: 999px; font-size: 12.5px; font-weight: 600; border: 1px solid currentColor; margin-right: 6px; }
.aq-ok { color: #2e9a5b; } .aq-warn { color: #c98510; } .aq-bad { color: #d64545; } .aq-muted { color: #8a8f99; }
</style>
""", unsafe_allow_html=True)

st.title("✅ Ad Approval")
st.caption("Generate → rule checks → LLM judge → your decision. Only approved ads go to publishing.")

UPLOAD_ROOT = ROOT / "output" / "approvals" / "uploads"
FESTIVALS = ["None", "Diwali", "Ugadi", "Dussehra", "Ganesh Chaturthi", "Onam", "Pongal/Sankranti",
             "Christmas", "Eid", "New Year", "Family"]


# ── 1. Project, renders, logo ─────────────────────────────────────────────
def load_sample():
    from main import load_renders_from_dir

    project = parse_project_json(ROOT / "inputs" / "project.json")
    renders = load_renders_from_dir(ROOT / "inputs" / "renders")
    return project, renders, str(ROOT / "inputs" / "logo.png")


with st.expander("1 · Project, renders and logo", expanded="aq_project" not in st.session_state):
    source = st.radio("Project", ["Sample: Aurelia Heights", "Upload my project"], horizontal=True, key="aq_source")
    if source.startswith("Sample"):
        project, renders, logo = load_sample()
    else:
        up_json = st.file_uploader("Project details JSON", type=["json"], key="aq_json")
        up_logo = st.file_uploader("Logo", type=["png", "jpg", "jpeg", "webp"], key="aq_logo")
        up_renders = st.file_uploader("Approved renders", type=["png", "jpg", "jpeg", "webp"],
                                      accept_multiple_files=True, key="aq_renders")
        project, renders, logo = None, [], None
        if up_json:
            try:
                project = parse_project_json(json.loads(up_json.getvalue()))
            except Exception as exc:
                st.error(f"Project JSON error: {exc}")
        if project:
            folder = UPLOAD_ROOT / slug(project.name)       # kept in output/, not a temp folder
            folder.mkdir(parents=True, exist_ok=True)
            if up_logo:
                logo_path = folder / f"logo_{up_logo.name}"
                logo_path.write_bytes(up_logo.getvalue())
                logo = str(logo_path)
            cols = st.columns(3)
            for i, f in enumerate(up_renders or []):
                dest = folder / f.name
                dest.write_bytes(f.getvalue())
                with cols[i % 3]:
                    st.image(str(dest), width=180)
                    rtype = st.selectbox("Type", ["exterior", "amenity", "interior"], key=f"aq_rtype_{i}",
                                         index=0 if i == 0 else 1)
                    ok = st.checkbox("Approved", value=True, key=f"aq_rok_{i}")
                renders.append(RenderInfo(str(dest), rtype, ok))
    if project:
        renders = filter_approved_renders(renders, project.raw_data.get("review"))
        st.session_state["aq_project"] = project.name
        st.success(f"**{project.name}** · RERA {project.rera_number} · {len(renders)} approved render(s)"
                   + ("" if logo else " · no logo"))

if not project:
    st.info("Upload a project JSON (or use the sample) to start.")
    st.stop()

# ── 2. Inputs for generation ──────────────────────────────────────────────
c1, c2, c3 = st.columns([3, 1.2, 1.2])
with c1:
    kw_text = st.text_area("Target keywords (one per line, from Market Research)",
                           value="\n".join(default_keywords(project)), height=120, key=f"aq_kw_{slug(project.name)}")
keywords = [k.strip() for k in kw_text.splitlines() if k.strip()]
with c2:
    festival = st.selectbox("Festival wording", FESTIVALS, key="aq_fest")
    reviewer = st.text_input("Your name (saved with decisions)", key="aq_reviewer")
with c3:
    videos_all = sorted((ROOT / "output").glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
    default_videos = [str(v) for v in videos_all if slug(project.name) in v.stem.lower()][:3]
    videos = st.multiselect("Videos to check", [str(v) for v in videos_all], default=default_videos,
                            format_func=lambda p: Path(p).name, key="aq_videos")

items_key = f"aq_items_{slug(project.name)}"
items = st.session_state.setdefault(items_key, {})
b1, b2, b3, b4 = st.columns(4)
run_all = b4.button("▶ Run everything", type="primary", use_container_width=True)
if b1.button("Generate ad text", use_container_width=True) or run_all:
    with st.status("Writing Search and Demand Gen text → rule checks → judge…", expanded=False):
        for it in run_text(project, keywords, festival):
            items[it["id"]] = it
if b2.button("Make image ads (4–6 renders)", use_container_width=True) or run_all:
    if not renders:
        st.warning("No approved renders.")
    else:
        with st.status("Making image ads and checking RERA + nothing invented…", expanded=False):
            img_items, note = run_images(project, renders, logo)
            for it in img_items:
                items[it["id"]] = it
        if note:
            st.warning(note)
if b3.button("Check videos", use_container_width=True) or run_all:
    with st.status("Reading the RERA bar on every second and comparing frames with the renders…", expanded=False):
        for it in run_videos(project, videos, renders):
            items[it["id"]] = it

if not items:
    st.info("Run a step above to see ads for approval.")
    st.stop()

# ── 3. Summary ────────────────────────────────────────────────────────────
decisions = load_decisions(project)
state = {iid: (current_decision(decisions, it) or {}).get("decision", "pending") for iid, it in items.items()}
m1, m2, m3, m4 = st.columns(4)
m1.metric("Ads", len(items))
m2.metric("Approved", sum(v == "approved" for v in state.values()))
m3.metric("Rejected", sum(v == "rejected" for v in state.values()))
m4.metric("Pending", sum(v == "pending" for v in state.values()))


# ── 4. Item cards ─────────────────────────────────────────────────────────
def md(text) -> str:
    """Escape Markdown so '₹96 Lakh*' and 'asterisk (*)' show as written."""
    return re.sub(r"([\\`*_{}\[\]<>#+|~])", r"\\\1", str(text))


def pill(text, cls):
    return f'<span class="aq-pill {cls}">{html.escape(text)}</span>'


def preview_text(it):
    f = it["payload"]["fields"]
    heads = f.get("headlines", [])
    descs = f.get("descriptions", [])
    if it["kind"] == "search":
        path = "/".join(x for x in (f.get("path1"), f.get("path2")) if x)
        st.markdown(f"""<div class="aq-ad"><div class="sp">Sponsored · {html.escape(slug(project.name))}.in/{html.escape(path)}</div>
            <div class="hl">{html.escape(' | '.join(heads[:3]))}</div><div class="ds">{html.escape(' '.join(descs[:2]))}</div></div>""",
                    unsafe_allow_html=True)
    else:
        st.markdown(f"""<div class="aq-ad"><div class="sp">{html.escape(f.get('business_name', ''))} · Sponsored</div>
            <div class="hl">{html.escape((f.get('long_headlines') or heads or [''])[0])}</div>
            <div class="ds">{html.escape((descs or [''])[0])}</div></div>""", unsafe_allow_html=True)
    rows = []
    for field, lim in LIMITS[it["kind"]].items():
        vals = f.get(field)
        for i, v in enumerate([vals] if isinstance(vals, str) else (vals or []), 1):
            if v:
                rows.append({"Asset": f"{field.replace('_', ' ')} {i}", "Text": v,
                             "Chars": f"{len(v)}/{lim['max_chars']}" + (" ⚠️" if len(v) > lim["max_chars"] else "")})
    st.dataframe(rows, hide_index=True, use_container_width=True, height=min(400, 38 + 35 * len(rows)))
    st.caption(f"Written by {it['payload']['source']} · keywords: {', '.join(it['payload']['keywords'])}"
               + ("".join(f"  \n⚠️ {n}" for n in it["payload"].get("notes", []))))


def show_results(it):
    for r in it.get("rules", []):
        icon = "✅" if r["passed"] else ("❌" if r["severity"] == "hard" else "⚠️")
        st.markdown(f"{icon} **{md(r['label'])}**" + (f" – {md(r['detail'])}" if r["detail"] and not r["passed"] else ""))
    for c in it.get("checks", []):
        icon = {True: "✅", False: "❌", None: "⚪"}[c.get("passed")]
        st.markdown(f"{icon} **{md(c['label'])}** – {md(c.get('detail', ''))}")
        for x in c.get("items") or []:
            st.markdown(f"&nbsp;&nbsp;&nbsp;• {md(x)}")
    j = it.get("judge")
    if j:
        cls = {"approve": "aq-ok", "needs_changes": "aq-warn", "reject": "aq-bad"}.get(j["verdict"], "aq-muted")
        st.markdown("**Judge** " + pill(j["verdict"].replace("_", " "), cls)
                    + " ".join(pill(f"{k.replace('_', ' ')} {v}/5", "aq-muted") for k, v in j.get("scores", {}).items()),
                    unsafe_allow_html=True)
        if j.get("summary"):
            st.caption(md(j["summary"]))
        if j.get("error"):
            st.caption(f"⚪ {j['error']}")
        for f in j.get("flags", []):
            icon = {"high": "🔴", "medium": "🟠", "low": "🟡"}.get(f["severity"], "•")
            st.markdown(f"{icon} **{md(f['asset'])}** – {md(f['issue'])}" + (f"  \n&nbsp;&nbsp;&nbsp;↳ {md(f['suggestion'])}" if f.get("suggestion") else ""))


def decision_controls(it):
    key = f"{it['id']}_{it['version']}"
    dec = current_decision(decisions, it)
    if dec:
        cls = "aq-ok" if dec["decision"] == "approved" else "aq-bad"
        st.markdown(pill(dec["decision"].upper(), cls) + f" by {html.escape(dec['reviewer'])} · {dec['at']}"
                    + (f" · {html.escape('; '.join(dec['reasons']))}" if dec["reasons"] else ""), unsafe_allow_html=True)
    blocked = blocking_reasons(it)
    ack = True
    if blocked:
        st.error("Approve is blocked until these are fixed:  \n" + "  \n".join(f"• {b}" for b in blocked))
    elif needs_acknowledgement(it):
        ack = st.checkbox("I've read the judge's flags / unchecked items and still approve", key=f"aq_ack_{key}")
    reasons = st.multiselect("Reject reasons", REJECT_REASONS, key=f"aq_rs_{key}")
    note = st.text_input("Note (optional)", key=f"aq_note_{key}")
    a, r, g = st.columns(3)
    if a.button("✅ Approve", key=f"aq_ap_{key}", type="primary", disabled=bool(blocked) or not ack, use_container_width=True):
        record_decision(project, it, "approved", reviewer)
        st.rerun()
    if r.button("❌ Reject", key=f"aq_rj_{key}", disabled=not reasons, use_container_width=True,
                help="Pick at least one reason first"):
        record_decision(project, it, "rejected", reviewer, reasons, note)
        st.rerun()
    regen_label = "🔄 Regenerate" if it["kind"] in ("search", "demand_gen") else "🔄 Re-check"
    if g.button(regen_label, key=f"aq_rg_{key}", use_container_width=True):
        with st.spinner("Working…"):
            if it["kind"] in ("search", "demand_gen"):
                new = run_text(project, keywords, festival, [it["kind"]], {it["kind"]: feedback_from(it, reasons, note)})[0]
            elif it["kind"] == "image":
                from media_checks import check_image
                new = dict(it, checks=[c.to_dict() for c in check_image(it["payload"]["path"], project.rera_number,
                                                                         it["payload"]["render"])])
            else:
                new = run_videos(project, [it["payload"]["path"]], renders)[0]
            items[it["id"]] = new
        st.rerun()


tab_names = {"search": "Search text", "demand_gen": "Demand Gen text", "image": "Image ads", "video": "Videos"}
kinds = [k for k in tab_names if any(it["kind"] == k for it in items.values())]
tabs = st.tabs([f"{tab_names[k]} ({sum(it['kind'] == k for it in items.values())})" for k in kinds] + ["Ready to publish"])
for tab, kind in zip(tabs, kinds):
    with tab:
        for it in [x for x in items.values() if x["kind"] == kind]:
            with st.container(border=True):
                status = state.get(it["id"], "pending")
                cls = {"approved": "aq-ok", "rejected": "aq-bad"}.get(status, "aq-muted")
                st.markdown(f"#### {html.escape(it['title'])} " + pill(status, cls)
                            + (pill("blocked", "aq-bad") if blocking_reasons(it) else ""), unsafe_allow_html=True)
                left, right = st.columns([3, 2], gap="large")
                with left:
                    if kind in ("search", "demand_gen"):
                        preview_text(it)
                    elif kind == "image":
                        st.image(it["payload"]["path"], use_container_width=True)
                        st.caption(f"From {Path(it['payload']['render']).name}")
                    else:
                        st.video(it["payload"]["path"])
                with right:
                    show_results(it)
                st.divider()
                decision_controls(it)          # full card width so the buttons have room

with tabs[-1]:
    ok = approved_items(project)
    if not ok:
        st.info("Nothing approved yet. Approved ads appear here and are what the publish step uses.")
    for rec in ok:
        st.markdown(f"✅ **{rec['title']}** – approved by {rec['reviewer']} · {rec['at']}")
    st.caption(f"Decisions are saved in output/approvals/{slug(project.name)}.json")
