"""
Ad Pipeline – generate → rules → judge / media checks → approval items
=====================================================================
Builds the items shown on the approval screen (pages/2_Ad_Approval.py) and stores
the approver's decisions. Also runnable from the command line:

    .venv/bin/python ad_pipeline.py --project inputs/project.json --renders inputs/renders \
        --logo inputs/logo.png --keywords "2 bhk flats in hoodi" "flats in bengaluru" --videos output/*.mp4
"""

from __future__ import annotations

import argparse
import hashlib
from concurrent.futures import ThreadPoolExecutor
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from ad_judge import judge_ad
from ad_rules import CAMPAIGN_LABELS, check_ad, hard_failures
from ad_text import AdText, generate_ad_text
from image_ads import make_image_ads, slug
from media_checks import check_image, check_video
from project_data import ProjectData, RenderInfo

APPROVALS_DIR = Path("output/approvals")

REJECT_REASONS = [
    "Wrong or unsupported fact",
    "RERA number missing or unreadable",
    "Banned or misleading claim",
    "Shows something not in the project",
    "Too long / cut off / unclear",
    "Off-brand tone or look",
    "People look unnatural",
    "Poor image or video quality",
    "Other",
]


def _version(payload: Any) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:10]


def blocking_reasons(item: Dict[str, Any]) -> List[str]:
    """Why Approve is disabled: failed hard rules or failed media checks."""
    out = [f"Rule failed: {r['label']}" + (f" – {r['detail']}" if r.get("detail") else "")
           for r in item.get("rules", []) if r["severity"] == "hard" and not r["passed"]]
    out += [f"Check failed: {c['label']}" + (f" – {c['detail']}" if c.get("detail") else "")
            for c in item.get("checks", []) if c.get("passed") is False]
    return out


def needs_acknowledgement(item: Dict[str, Any]) -> bool:
    """Judge said reject/needs_changes, gave a high flag, or a check could not run: the approver must confirm."""
    j = item.get("judge") or {}
    return (j.get("verdict") in ("reject", "needs_changes")
            or any(f.get("severity") == "high" for f in j.get("flags", []))
            or any(c.get("passed") is None for c in item.get("checks", [])))


# ── Text ads ──────────────────────────────────────────────────────────────
def text_item(project: ProjectData, ad: AdText, run_judge: bool = True) -> Dict[str, Any]:
    rules = check_ad(ad.campaign, ad.fields, project, ad.keywords)
    judge = judge_ad(ad.campaign, ad.fields, project, ad.keywords, rules) if run_judge else None
    item = {
        "id": f"{ad.campaign}",
        "kind": ad.campaign,
        "title": f"{CAMPAIGN_LABELS[ad.campaign]} text",
        "version": _version(ad.fields),
        "payload": {"fields": ad.fields, "keywords": ad.keywords, "source": ad.source, "notes": ad.notes},
        "rules": [r.to_dict() for r in rules],
        "judge": judge.to_dict() if judge else None,
        "checks": [],
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    return item


def run_text(project: ProjectData, keywords: List[str], festival: str = "None",
             campaigns: Optional[List[str]] = None, feedback: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """Generate → rules → judge for each campaign type (campaigns run in parallel)."""
    camps = campaigns or ["search", "demand_gen"]

    def one(camp: str) -> Dict[str, Any]:
        ad = generate_ad_text(project, camp, keywords, festival, feedback=(feedback or {}).get(camp, ""))
        return text_item(project, ad)

    with ThreadPoolExecutor(max_workers=len(camps)) as pool:
        return list(pool.map(one, camps))


def feedback_from(item: Dict[str, Any], reasons: List[str], note: str) -> str:
    """Reviewer feedback for regenerating a text ad: reject reasons, note, failed rules and judge flags."""
    parts = []
    if reasons:
        parts.append("Rejected because: " + "; ".join(reasons))
    if note.strip():
        parts.append("Reviewer note: " + note.strip())
    parts += [b for b in blocking_reasons(item)]
    for f in (item.get("judge") or {}).get("flags", []):
        if f.get("severity") in ("high", "medium"):
            parts.append(f"{f.get('asset')}: {f.get('issue')} → {f.get('suggestion')}")
    return "\n".join(parts)


# ── Images and videos ─────────────────────────────────────────────────────
def run_images(project: ProjectData, renders: List[RenderInfo], logo: Optional[str] = None) -> tuple:
    ads, note = make_image_ads(project, renders, logo_path=logo)
    with ThreadPoolExecutor(max_workers=6) as pool:          # Gemini checks run side by side
        all_checks = list(pool.map(lambda a: check_image(a.path, project.rera_number, a.render_path), ads))
    items = []
    for a, checks in zip(ads, all_checks):
        items.append({
            "id": f"image:{Path(a.path).name}",
            "kind": "image",
            "title": f"Image ad – {Path(a.render_path).stem.replace('_', ' ')} ({a.shape} {a.size[0]}×{a.size[1]})",
            "version": _version([a.path, Path(a.path).stat().st_mtime]),
            "payload": {"path": a.path, "render": a.render_path, "shape": a.shape, "size": list(a.size)},
            "rules": [], "judge": None, "checks": [c.to_dict() for c in checks],
            "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })
    return items, note


def run_videos(project: ProjectData, videos: List[str], renders: List[RenderInfo]) -> List[Dict[str, Any]]:
    refs = [r.filepath for r in renders if r.approved and not r.needs_review]
    with ThreadPoolExecutor(max_workers=3) as pool:
        all_checks = list(pool.map(lambda v: check_video(v, project.rera_number, refs), videos))
    items = []
    for v, checks in zip(videos, all_checks):
        items.append({
            "id": f"video:{Path(v).name}",
            "kind": "video",
            "title": f"Video – {Path(v).stem}",
            "version": _version([v, Path(v).stat().st_mtime]),
            "payload": {"path": v},
            "rules": [], "judge": None, "checks": [c.to_dict() for c in checks],
            "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })
    return items


# ── Decisions ─────────────────────────────────────────────────────────────
def _store(project: ProjectData) -> Path:
    return APPROVALS_DIR / f"{slug(project.name)}.json"


def load_decisions(project: ProjectData) -> List[Dict[str, Any]]:
    p = _store(project)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
    except Exception:
        return []


def record_decision(project: ProjectData, item: Dict[str, Any], decision: str, reviewer: str,
                    reasons: Optional[List[str]] = None, note: str = "") -> Dict[str, Any]:
    """decision: approved | rejected. Saved with the item's version so a changed ad needs a new decision."""
    if decision not in ("approved", "rejected"):
        raise ValueError(decision)
    if decision == "approved" and blocking_reasons(item):
        raise ValueError("Cannot approve: " + "; ".join(blocking_reasons(item)))
    if decision == "rejected" and not reasons:
        raise ValueError("Pick at least one reject reason")
    rec = {
        "item_id": item["id"], "kind": item["kind"], "title": item["title"], "version": item["version"],
        "decision": decision, "reasons": reasons or [], "note": note.strip(), "reviewer": reviewer.strip() or "unknown",
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "judge_verdict": (item.get("judge") or {}).get("verdict"),
        "rules_failed": [r["id"] for r in item.get("rules", []) if not r["passed"]],
        "checks": {c["id"]: c.get("passed") for c in item.get("checks", [])},
        "payload": item["payload"],
    }
    all_recs = load_decisions(project) + [rec]
    APPROVALS_DIR.mkdir(parents=True, exist_ok=True)
    _store(project).write_text(json.dumps(all_recs, indent=2, ensure_ascii=False), encoding="utf-8")
    return rec


def current_decision(decisions: List[Dict[str, Any]], item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Latest decision for this exact version of the item (an edited ad starts pending again)."""
    for rec in reversed(decisions):
        if rec["item_id"] == item["id"] and rec["version"] == item["version"]:
            return rec
    return None


def approved_items(project: ProjectData) -> List[Dict[str, Any]]:
    """What the publish step may use: the latest decision per item, if it is 'approved'."""
    latest: Dict[str, Dict[str, Any]] = {}
    for rec in load_decisions(project):
        latest[rec["item_id"]] = rec
    return [r for r in latest.values() if r["decision"] == "approved"]


# ── CLI ───────────────────────────────────────────────────────────────────
def _cli() -> None:
    from dotenv import load_dotenv

    load_dotenv(".env")
    from main import load_renders_from_dir
    from project_data import filter_approved_renders, parse_project_json

    ap = argparse.ArgumentParser(description="Generate → rules → judge for text ads; checks for images and videos")
    ap.add_argument("--project", required=True)
    ap.add_argument("--renders")
    ap.add_argument("--logo")
    ap.add_argument("--keywords", nargs="*", default=None)
    ap.add_argument("--festival", default="None")
    ap.add_argument("--videos", nargs="*", default=[])
    ap.add_argument("--skip-images", action="store_true")
    args = ap.parse_args()

    project = parse_project_json(args.project)
    renders = filter_approved_renders(load_renders_from_dir(Path(args.renders)), project.raw_data.get("review")) \
        if args.renders else []
    from ad_text import default_keywords
    kws = args.keywords or default_keywords(project)
    items = run_text(project, kws, args.festival)
    if renders and not args.skip_images:
        img_items, note = run_images(project, renders, args.logo)
        items += img_items
        if note:
            print("NOTE:", note)
    items += run_videos(project, args.videos, renders)
    for it in items:
        block = blocking_reasons(it)
        j = it.get("judge") or {}
        print(f"\n[{it['kind']}] {it['title']}")
        print("  Approve:", "BLOCKED – " + "; ".join(block) if block else "allowed"
              + (" (judge flags need review)" if needs_acknowledgement(it) else ""))
        if j:
            print(f"  Judge: {j.get('verdict')} {j.get('scores')} {j.get('error') or ''}")
        for c in it.get("checks", []):
            print(f"  Check: {c['label']}: {c['passed']} – {c['detail']} {c.get('items') or ''}")


if __name__ == "__main__":
    _cli()
