"""Streamlit panel: publish a generated video/poster to Facebook, Instagram, or as a paid Meta ad."""
from __future__ import annotations

import math
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import streamlit as st

from meta_publisher import (
    CTA_TYPES,
    OBJECTIVES,
    AdTargeting,
    MetaConfig,
    MetaPublisher,
    MetaPublishError,
    default_caption,
)

_OBJECTIVE_LABELS = {
    "OUTCOME_TRAFFIC": "Traffic — send people to your website",
    "OUTCOME_AWARENESS": "Awareness — reach the most people",
    "OUTCOME_ENGAGEMENT": "Engagement — video views / interactions",
}


def render_meta_sidebar_status() -> None:
    cfg = MetaConfig.from_env()
    rows = [
        ("Facebook Page", cfg.can_post_facebook),
        ("Instagram", cfg.can_post_instagram),
        ("Ads account", cfg.can_run_ads),
    ]
    st.markdown("### 📣 Meta Publishing")
    for label, ok in rows:
        st.caption(f"{'🟢' if ok else '⚪'} {label}{'' if ok else ' — not configured'}")


def render_meta_publish_panel(
    media_path: Path,
    project: Any,
    festival: str,
    key_prefix: str,
    simulation: bool = False,
    is_story_format: bool = False,
) -> None:
    """Render a 'Publish to Meta' expander for one generated media file."""
    media_path = Path(media_path)
    if not media_path.exists():
        return
    cfg = MetaConfig.from_env()
    is_video = media_path.suffix.lower() in {".mp4", ".mov", ".m4v"}

    with st.expander(f"🚀 Publish to Facebook / Instagram — {media_path.name}", expanded=False):
        if simulation:
            st.info("🧪 Simulation mode is on: this shows the API calls that would be made, without posting anything.")

        caption = st.text_area(
            "Caption / primary text",
            value=default_caption(project, festival),
            height=150,
            key=f"{key_prefix}_caption",
        )
        if getattr(project, "rera_number", "") and project.rera_number not in caption:
            st.warning("The RERA number is missing from the caption.")

        targets = st.multiselect(
            "Where to publish",
            options=["facebook", "instagram", "ads"],
            default=["facebook"],
            format_func={
                "facebook": "📘 Facebook Page post (organic)",
                "instagram": "📸 Instagram " + ("Reel" if is_video else "post"),
                "ads": "💰 Paid Meta ad (FB + IG, created paused)",
            }.get,
            key=f"{key_prefix}_targets",
        )

        ig_story = False
        if "instagram" in targets:
            ig_story = st.checkbox("Post to Instagram as a Story instead", value=is_story_format,
                                   key=f"{key_prefix}_ig_story")

        ad_opts = {}
        if "ads" in targets:
            st.markdown("**Paid ad settings**")
            c1, c2 = st.columns(2)
            ad_opts["name"] = c1.text_input("Ad name", value=f"{project.name} {festival if festival not in ('None', '') else ''}".strip(),
                                            key=f"{key_prefix}_ad_name")
            ad_opts["headline"] = c2.text_input("Headline", value=(project.name or project.marketing_name)[:40],
                                                key=f"{key_prefix}_ad_headline")
            ad_opts["link_url"] = c1.text_input("Landing page URL", value="https://", key=f"{key_prefix}_ad_link")
            ad_opts["cta"] = c2.selectbox("Call to action", CTA_TYPES, index=0, key=f"{key_prefix}_ad_cta")
            ad_opts["objective"] = c1.selectbox("Objective", list(OBJECTIVES), format_func=_OBJECTIVE_LABELS.get,
                                                key=f"{key_prefix}_ad_obj")
            ad_opts["daily_budget"] = c2.number_input("Daily budget (ad account currency)", min_value=100.0,
                                                      value=500.0, step=100.0, key=f"{key_prefix}_ad_budget")
            ad_opts["days"] = c1.number_input("Run for (days)", min_value=1, max_value=90, value=7,
                                              key=f"{key_prefix}_ad_days")
            countries = c2.text_input("Countries (comma separated ISO codes)", value="IN", key=f"{key_prefix}_ad_geo")
            housing = st.checkbox(
                "🏠 Housing special ad category",
                value=True,
                help="Meta requires this category for real-estate ads in many regions. It fixes age to 18–65+ and "
                     "limits detailed targeting.",
                key=f"{key_prefix}_ad_housing",
            )
            age_min, age_max = 18, 65
            if not housing:
                age_min, age_max = st.slider("Age range", 18, 65, (25, 60), key=f"{key_prefix}_ad_age")
            ad_opts["targeting"] = AdTargeting(
                countries=[c.strip().upper() for c in countries.split(",") if c.strip()] or ["IN"],
                age_min=age_min,
                age_max=age_max,
                housing_category=housing,
            )
            ad_opts["include_instagram"] = st.checkbox("Also run on Instagram", value=bool(cfg.ig_user_id),
                                                       key=f"{key_prefix}_ad_ig")
            total = ad_opts["daily_budget"] * ad_opts["days"]
            st.caption(f"Max spend if switched on: {ad_opts['daily_budget']:,.0f} × {ad_opts['days']} days = "
                       f"**{total:,.0f}**. The ad is created **PAUSED** — nothing spends until you switch it on in Ads Manager.")

        if not simulation:
            missing = {t: cfg.missing_for(t) for t in targets}
            missing = {t: m for t, m in missing.items() if m}
            for t, m in missing.items():
                st.error(f"{t}: set {', '.join(m)} in .env (see .env.example).")
        else:
            missing = {}

        can_go = bool(targets) and not missing
        if "ads" in targets:
            link = ad_opts["link_url"].strip()
            if not link.startswith(("http://", "https://")) or link in ("http://", "https://"):
                st.warning("Enter a landing page URL for the ad.")
                can_go = False

        confirm = st.checkbox("I've reviewed the caption and media — publish now", key=f"{key_prefix}_confirm")
        go = st.button("🚀 Publish", type="primary", disabled=not (can_go and confirm), key=f"{key_prefix}_go",
                       use_container_width=True)

        if go:
            pub = MetaPublisher(cfg, dry_run=simulation)
            results = []
            with st.status("Publishing to Meta…", expanded=True) as status:
                pub.log = st.write
                for t in targets:
                    try:
                        if t == "facebook":
                            results.append(pub.post_to_facebook(media_path, caption, title=project.name))
                        elif t == "instagram":
                            results.append(pub.post_to_instagram(media_path, caption, as_story=ig_story))
                        elif t == "ads":
                            results.append(pub.create_paid_ad(media_path, primary_text=caption, **ad_opts))
                    except Exception as e:  # MetaPublishError, network, file errors — keep going with other targets
                        st.error(f"{t}: {e}")
                ok = all(r.ok for r in results) and len(results) == len(targets)
                status.update(label="Published" if ok else "Finished with errors",
                              state="complete" if ok else "error")
            st.session_state[f"{key_prefix}_results"] = results

        for r in st.session_state.get(f"{key_prefix}_results", []):
            prefix = "🧪 [dry run] " if r.dry_run else "✅ "
            link = f" — [open]({r.url})" if r.url and not r.dry_run else ""
            st.success(f"{prefix}**{r.target}**: {r.message}{link}")
            st.json(r.ids, expanded=False)
            if r.dry_run:
                with st.popover("Show API calls"):
                    st.json(r.requests)


# ═════════════════════════════════════════════════════════════════
# Manage existing campaigns
# ═════════════════════════════════════════════════════════════════

_STATUS_ICON = {"ACTIVE": "🟢", "PAUSED": "⏸️", "ARCHIVED": "🗄️", "IN_PROCESS": "⏳", "WITH_ISSUES": "⚠️",
                "CAMPAIGN_PAUSED": "⏸️", "ADSET_PAUSED": "⏸️", "PENDING_REVIEW": "🔎", "DISAPPROVED": "⛔"}


def _parse_time(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return None


def _adsets(campaign: Dict[str, Any]) -> List[Dict[str, Any]]:
    return (campaign.get("adsets") or {}).get("data", [])


def _max_spend(campaign: Dict[str, Any]) -> Tuple[float, bool]:
    """Most the campaign could spend from now to its end dates. Returns (amount, open_ended)."""
    now = datetime.now(timezone.utc)
    total, open_ended = 0.0, False
    for a in _adsets(campaign):
        if a.get("lifetime_budget"):
            total += int(a["lifetime_budget"]) / 100
            continue
        daily = int(a.get("daily_budget") or 0) / 100
        end = _parse_time(a.get("end_time", ""))
        if not end:
            open_ended = True
            continue
        start = max(now, _parse_time(a.get("start_time", "")) or now)
        days = max(0.0, (end - start).total_seconds() / 86400)
        total += daily * math.ceil(days)
    return total, open_ended


def _refresh(pub: MetaPublisher) -> None:
    st.session_state["meta_campaigns"] = pub.list_campaigns()
    st.session_state["meta_currency"] = pub.account_currency()


def _do(pub: MetaPublisher, fn, *args, **kwargs) -> None:
    try:
        res = fn(*args, **kwargs)
        st.session_state["meta_manage_msg"] = ("success", ("🧪 [dry run] " if res.dry_run else "✅ ") + res.message)
        if not res.dry_run:
            _refresh(pub)
    except Exception as e:
        st.session_state["meta_manage_msg"] = ("error", f"❌ {e}")
    st.rerun()


def render_meta_campaign_manager(simulation: bool = False) -> None:
    cfg = MetaConfig.from_env()
    with st.expander("📣 Manage Meta Ad Campaigns", expanded=False):
        if simulation:
            st.info("🧪 Simulation mode is on: showing sample data. Changes are not sent to Meta.")
        elif not cfg.can_run_ads:
            st.error(f"Set {', '.join(cfg.missing_for('ads'))} in .env to manage campaigns.")
            return

        pub = MetaPublisher(cfg, dry_run=simulation)

        c1, c2 = st.columns([1, 2])
        if c1.button("🔄 Load / refresh campaigns", key="meta_mgr_refresh", use_container_width=True) \
                or st.session_state.get("meta_campaigns_sim") != simulation:
            try:
                _refresh(pub)
                st.session_state["meta_campaigns_sim"] = simulation
            except Exception as e:
                st.error(f"Could not load campaigns: {e}")
                return
        only_ours = c2.checkbox("Only campaigns created from this studio", value=True, key="meta_mgr_ours")

        msg = st.session_state.pop("meta_manage_msg", None)
        if msg:
            (st.success if msg[0] == "success" else st.error)(msg[1])

        cur = st.session_state.get("meta_currency", "")
        campaigns = st.session_state.get("meta_campaigns", [])
        if only_ours:
            campaigns = [c for c in campaigns if c.get("name", "").endswith("— Campaign")]
        if not campaigns:
            st.caption("No campaigns found.")
            return

        for camp in campaigns:
            cid = camp["id"]
            eff = camp.get("effective_status", camp.get("status", ""))
            ins = ((camp.get("insights") or {}).get("data") or [{}])[0]
            with st.container(border=True):
                st.markdown(f"**{_STATUS_ICON.get(eff, '•')} {camp.get('name', cid)}**  \n"
                            f"`{eff}` · {camp.get('objective', '')} · ID `{cid}`")
                m1, m2, m3 = st.columns(3)
                m1.metric("Spent", f"{float(ins.get('spend', 0) or 0):,.2f} {cur}")
                m2.metric("Impressions", f"{int(ins.get('impressions', 0) or 0):,}")
                m3.metric("Clicks", f"{int(ins.get('clicks', 0) or 0):,}")

                # ── Status controls
                active = camp.get("status") == "ACTIVE"
                agree = False
                if not active:
                    spend, open_ended = _max_spend(camp)
                    note = (f"up to {spend:,.0f} {cur}" if not open_ended
                            else f"{spend:,.0f} {cur} plus an ad set with no end date (spends daily until paused)")
                    agree = st.checkbox(f"I approve spending {note} on this campaign", key=f"mgr_ok_on_{cid}")
                b1, b2, b3 = st.columns(3)
                if active:
                    if b1.button("⏸️ Pause", key=f"mgr_pause_{cid}", use_container_width=True):
                        _do(pub, pub.set_status, cid, "PAUSED")
                else:
                    if b1.button("▶️ Switch on", key=f"mgr_on_{cid}", disabled=not agree, use_container_width=True,
                                 type="primary"):
                        _do(pub, pub.activate_campaign, camp)
                arch_ok = b3.checkbox("Confirm archive", key=f"mgr_ok_arch_{cid}")
                if b3.button("🗄️ Archive", key=f"mgr_arch_{cid}", disabled=not arch_ok, use_container_width=True):
                    _do(pub, pub.set_status, cid, "ARCHIVED")
                new_name = b2.text_input("Rename campaign", value=camp.get("name", ""), key=f"mgr_name_{cid}",
                                         label_visibility="collapsed")
                if new_name != camp.get("name") and b2.button("✏️ Rename", key=f"mgr_rename_{cid}",
                                                             use_container_width=True):
                    _do(pub, pub.rename, cid, new_name)

                # ── Ad sets
                for a in _adsets(camp):
                    aid = a["id"]
                    a_eff = a.get("effective_status", a.get("status", ""))
                    st.markdown(f"↳ Ad set **{a.get('name', aid)}** · `{a_eff}`")
                    if a.get("lifetime_budget"):
                        st.caption(f"Lifetime budget {int(a['lifetime_budget']) / 100:,.0f} {cur} — edit in Ads Manager.")
                        continue
                    end = _parse_time(a.get("end_time", ""))
                    e1, e2, e3 = st.columns([2, 2, 1])
                    budget = e1.number_input(f"Daily budget ({cur})", min_value=1.0, step=100.0,
                                             value=int(a.get("daily_budget") or 0) / 100, key=f"mgr_bud_{aid}")
                    end_date = e2.date_input("End date", value=end.date() if end else None,
                                             min_value=date.today(), key=f"mgr_end_{aid}")
                    changed_budget = abs(budget - int(a.get("daily_budget") or 0) / 100) > 0.001
                    changed_end = end_date and (not end or end_date != end.date())
                    if e3.button("💾 Save", key=f"mgr_save_{aid}", disabled=not (changed_budget or changed_end),
                                 use_container_width=True):
                        end_ts = None
                        if changed_end:
                            t = end.timetz() if end else datetime.now().astimezone().timetz()
                            end_ts = int(datetime.combine(end_date, t).timestamp())
                        _do(pub, pub.update_adset, aid,
                            daily_budget=budget if changed_budget else None, end_time=end_ts)
                    for ad in (a.get("ads") or {}).get("data", []):
                        ad_eff = ad.get("effective_status", ad.get("status", ""))
                        st.caption(f"    ↳ Ad {_STATUS_ICON.get(ad_eff, '•')} {ad.get('name', ad['id'])} · `{ad_eff}`")

        acct_num = cfg.ad_account_id.replace("act_", "")
        if acct_num:
            st.markdown(f"[Open Ads Manager](https://adsmanager.facebook.com/adsmanager/manage/campaigns?act={acct_num})")
