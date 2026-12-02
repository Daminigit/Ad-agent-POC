"""
Ad Rules – rule list per campaign type and the checks that run them
===================================================================
Used for Google Search (responsive search ads) and Google Demand Gen text.
Every check returns a RuleResult; "hard" failures block approval on the
approval screen, "soft" ones are shown as warnings.

Rule list (per campaign type, see RULES below):
  - RERA number present (in at least one description)
  - character limits and asset counts (Google's limits)
  - banned words / claims (RERA & ASCI-sensitive)
  - no price wording when the project JSON has no price
  - every number must exist in the project JSON (no invented facts)
  - no duplicate assets, no SHOUTING / "!!!" (Google editorial policy)
  - at least one headline uses a target keyword
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional

from project_data import ProjectData

# ── Limits (Google Ads, Dec 2026) ─────────────────────────────────────────
LIMITS: Dict[str, Dict[str, Dict[str, int]]] = {
    "search": {
        "headlines": {"max_chars": 30, "min_count": 3, "max_count": 15},
        "descriptions": {"max_chars": 90, "min_count": 2, "max_count": 4},
        "path1": {"max_chars": 15, "min_count": 0, "max_count": 1},
        "path2": {"max_chars": 15, "min_count": 0, "max_count": 1},
    },
    "demand_gen": {
        "headlines": {"max_chars": 40, "min_count": 1, "max_count": 5},
        "long_headlines": {"max_chars": 90, "min_count": 1, "max_count": 5},
        "descriptions": {"max_chars": 90, "min_count": 1, "max_count": 5},
        "business_name": {"max_chars": 25, "min_count": 1, "max_count": 1},
    },
}

CAMPAIGN_LABELS = {"search": "Google Search", "demand_gen": "Google Demand Gen"}

# Claims that real-estate ads must not make (RERA Act s.12 false statements, ASCI code)
BANNED_WORDS = [
    "best", "no. 1", "no.1", "number one", "#1", "guaranteed", "guarantee", "assured returns",
    "assured", "high returns", "lowest price", "cheapest", "risk-free", "risk free", "100%",
    "luxury-most", "unbeatable", "unmatched", "world's finest", "investment returns",
    "appreciation", "double your money",
]
# Only allowed when the JSON actually has a price
PRICE_WORDS = ["affordable", "budget", "low price", "best price", "value for money", "discount", "offer", "deal"]

RULES: Dict[str, List[Dict[str, str]]] = {
    camp: [
        {"id": "rera", "label": "RERA number in a description", "severity": "hard"},
        {"id": "limits", "label": "Character limits", "severity": "hard"},
        {"id": "counts", "label": "Number of headlines / descriptions", "severity": "hard"},
        {"id": "banned", "label": "No banned words or claims", "severity": "hard"},
        {"id": "price_words", "label": "No price wording without a price", "severity": "hard"},
        {"id": "price_star", "label": "Price shown with * (extra charges apply)", "severity": "hard"},
        {"id": "facts", "label": "Numbers match the project JSON", "severity": "hard"},
        {"id": "duplicates", "label": "No duplicate headlines or descriptions", "severity": "soft"},
        {"id": "editorial", "label": "No ALL CAPS words or repeated !!", "severity": "soft"},
        {"id": "keywords", "label": "A headline uses a target keyword", "severity": "soft"},
    ]
    for camp in LIMITS
}


@dataclass
class RuleResult:
    id: str
    label: str
    severity: str        # hard | soft
    passed: bool
    detail: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _as_list(v: Any) -> List[str]:
    if v is None:
        return []
    if isinstance(v, str):
        return [v] if v.strip() else []
    return [str(x) for x in v if str(x).strip()]


def ad_fields(campaign: str, ad: Dict[str, Any]) -> Dict[str, List[str]]:
    """Normalise an ad dict to {field: [texts]} using the campaign's field names."""
    return {f: _as_list(ad.get(f)) for f in LIMITS[campaign]}


def all_text(campaign: str, ad: Dict[str, Any]) -> str:
    return " \n".join(t for texts in ad_fields(campaign, ad).values() for t in texts)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _known_numbers(project: ProjectData) -> set:
    """Every number that appears anywhere in the project JSON (plus common forms of the price)."""
    raw = json.dumps(project.raw_data, ensure_ascii=False).replace(",", "")
    nums = set(re.findall(r"\d+(?:\.\d+)?", raw))
    for p in [u.get("price_min_inr") for u in project.raw_data.get("units", []) if isinstance(u, dict)]:
        try:
            v = float(p)
        except (TypeError, ValueError):
            continue
        if v >= 1e7:
            nums |= {f"{v / 1e7:.2f}".rstrip("0").rstrip("."), f"{v / 1e7:.1f}".rstrip("0").rstrip(".")}
        if v >= 1e5:
            nums |= {f"{v / 1e5:.2f}".rstrip("0").rstrip("."), str(int(v / 1e5))}
    return nums


_TRAVEL = re.compile(r"(\d+(?:\.\d+)?)\s*(min(?:ute)?s?|km|kms|kilomet(?:er|re)s?)\s+(?:to|from|away from)\s+"
                     r"([A-Za-z][A-Za-z &'-]{1,40}?)(?=[.,;|!?\n]|\s+(?:and|&)\s|$)", re.I | re.M)


def _travel_claim_problems(text: str, project: ProjectData) -> List[str]:
    """'3 min to Hoodi Metro' must match a travel time in the JSON (same place, same number)."""
    entries = []
    for t in project.travel_times:
        m = re.match(r"\s*(\d+(?:\.\d+)?)\s*(\w+)\s+(?:to|from)\s+(.+)", t, re.I)
        if m:
            entries.append((float(m.group(1)), m.group(3).strip().lower()))
    problems = []
    for num, _unit, place in _TRAVEL.findall(text):
        place_l = place.strip().lower()
        words = set(w for w in re.findall(r"[a-z]+", place_l) if len(w) > 2)

        def same_place(entry_place: str) -> bool:
            ew = set(w for w in re.findall(r"[a-z]+", entry_place) if len(w) > 2)
            # "ITPL Whitefield" mentions all of "ITPL"; "Metro" is part of "Hoodi Metro"
            return bool(words and ew) and (ew <= words or words <= ew)

        match = [e for e in entries if same_place(e[1])]
        if not match:
            problems.append(f"'{num} … to {place.strip()}' is not a travel time in the JSON")
        elif all(abs(e[0] - float(num)) > 1e-6 for e in match):
            problems.append(f"'{num} … to {place.strip()}' – the JSON says {match[0][0]:g}")
    return problems


def check_ad(campaign: str, ad: Dict[str, Any], project: ProjectData,
             keywords: Optional[List[str]] = None) -> List[RuleResult]:
    """Run every rule for this campaign type."""
    if campaign not in LIMITS:
        raise ValueError(f"Unknown campaign type {campaign!r}")
    fields = ad_fields(campaign, ad)
    text = all_text(campaign, ad)
    low = text.lower()
    meta = {r["id"]: r for r in RULES[campaign]}
    out: List[RuleResult] = []

    def add(rid: str, ok: bool, detail: str = "") -> None:
        out.append(RuleResult(rid, meta[rid]["label"], meta[rid]["severity"], ok, detail))

    # RERA number in at least one description
    rera = _norm(project.rera_number or "")
    descs = fields.get("descriptions", [])
    has_rera = bool(rera) and any(rera in _norm(d) for d in descs)
    add("rera", has_rera, "" if has_rera else f"Add 'RERA: {project.rera_number}' to a description")

    # Character limits
    too_long = []
    for f, texts in fields.items():
        mx = LIMITS[campaign][f]["max_chars"]
        for i, t in enumerate(texts, 1):
            if len(t) > mx:
                too_long.append(f"{f} {i} is {len(t)}/{mx}: \"{t}\"")
    add("limits", not too_long, "; ".join(too_long))

    # Counts
    bad_counts = []
    for f, texts in fields.items():
        lim = LIMITS[campaign][f]
        if not (lim["min_count"] <= len(texts) <= lim["max_count"]):
            bad_counts.append(f"{f}: {len(texts)} (need {lim['min_count']}–{lim['max_count']})")
    add("counts", not bad_counts, "; ".join(bad_counts))

    # Banned words
    hits = sorted({w for w in BANNED_WORDS if re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", low)})
    add("banned", not hits, ("Remove: " + ", ".join(f'"{h}"' for h in hits)) if hits else "")

    # Price wording without a price
    if project.lowest_price_inr:
        add("price_words", True, "Project has a price")
    else:
        ph = sorted({w for w in PRICE_WORDS if re.search(rf"\b{re.escape(w)}\b", low)})
        price_digits = re.findall(r"(₹|rs\.?|inr)\s*\d|\d+(?:\.\d+)?\s*(lakh|lac|cr|crore)\b", low)
        bad = ph + (["a price"] if price_digits else [])
        add("price_words", not bad, ("No price in the JSON – remove: " + ", ".join(bad)) if bad else "")

    # Price amounts carry "*" when the JSON lists extra charges or a "*" disclaimer
    needs_star = bool(project.extra_charges) or any(str(d).strip().startswith("*") for d in project.disclaimers)
    amounts = re.findall(r"₹\s*\d+(?:\.\d+)?\s*(?:lakh|lac|cr|crore)?(\*?)", text, re.I)
    missing_star = needs_star and any(star != "*" for star in amounts)
    add("price_star", not missing_star,
        "Add * after every price (the JSON lists extra charges)" if missing_star else "")

    # Numbers must come from the project JSON (RERA number itself excluded)
    known = _known_numbers(project)
    scrubbed = text.replace(project.rera_number or "\0", " ").replace(",", "")
    unknown = sorted({n for n in re.findall(r"\d+(?:\.\d+)?", scrubbed) if n not in known})
    problems = (["not in the project JSON: " + ", ".join(unknown)] if unknown else []) + _travel_claim_problems(scrubbed, project)
    add("facts", not problems, "; ".join(problems))

    # Duplicates
    dups = []
    for f, texts in fields.items():
        seen = set()
        for t in texts:
            k = _norm(t)
            if k in seen:
                dups.append(f"{f}: \"{t}\"")
            seen.add(k)
    add("duplicates", not dups, "; ".join(dups))

    # Editorial: ALL CAPS words (allow BHK, RERA, short acronyms) and repeated punctuation
    raw_json = json.dumps(project.raw_data, ensure_ascii=False)
    caps_text = text.replace(project.rera_number or "\0", " ")
    caps = sorted({w for w in re.findall(r"\b[A-Z]{4,}\b", caps_text)
                   if w not in {"RERA", "BHKS"} and w not in raw_json})   # place names like ITPL are fine
    bangs = bool(re.search(r"[!?]{2,}", text))
    issues = (["ALL CAPS: " + ", ".join(caps)] if caps else []) + (["repeated !!"] if bangs else [])
    add("editorial", not issues, "; ".join(issues))

    # Keywords in a headline
    kws = [k.strip().lower() for k in (keywords or []) if k.strip()]
    if not kws:
        add("keywords", True, "No keywords given")
    else:
        heads = [h.lower() for f in ("headlines", "long_headlines") for h in fields.get(f, [])]
        def kw_hit(k: str) -> bool:
            words = [w for w in re.findall(r"[a-z0-9]+", k) if len(w) > 2 or w.isdigit()]
            return any(all(w in h for w in words) for h in heads) if words else False
        hit = [k for k in kws if kw_hit(k)]
        add("keywords", bool(hit), ("Uses: " + ", ".join(hit[:3])) if hit else "No headline contains a target keyword")
    return out


def hard_failures(results: List[RuleResult]) -> List[RuleResult]:
    return [r for r in results if r.severity == "hard" and not r.passed]


def summary(results: List[RuleResult]) -> str:
    hard = hard_failures(results)
    soft = [r for r in results if r.severity == "soft" and not r.passed]
    if hard:
        return f"{len(hard)} rule(s) failed"
    if soft:
        return f"Passed with {len(soft)} warning(s)"
    return "All rules passed"
