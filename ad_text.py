"""
Ad Text Generator – Google Search & Demand Gen
==============================================
Writes Search (headlines ≤ 30, descriptions ≤ 90) and Demand Gen (headlines ≤ 40,
long headlines ≤ 90, descriptions ≤ 90, business name ≤ 25) text from the project
JSON plus target keywords. Gemini writes it (prompts/ad_text.txt); if Gemini is
unavailable a fact-only template is used. Facts come only from the JSON.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from ad_rules import BANNED_WORDS, LIMITS, PRICE_WORDS
from planner import amenity_highlight, build_facts, cta_line, location_line
from project_data import ProjectData, format_inr

PROMPT_PATH = Path(__file__).parent / "prompts" / "ad_text.txt"


@dataclass
class AdText:
    campaign: str                    # search | demand_gen
    fields: Dict[str, Any]           # headlines, descriptions, ...
    source: str = "template"         # gemini model name or "template"
    keywords: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)


def default_keywords(project: ProjectData) -> List[str]:
    """Simple keyword set from the JSON when the Market Research pack isn't pasted in."""
    city = project.city or ""
    loc = (project.marketing_name or "").split(",")[0].strip()
    units = [u.replace("BHK", " BHK").replace("  ", " ").strip() for u in project.available_units[:2]]
    kws = []
    for u in units:
        if loc:
            kws.append(f"{u} flats in {loc}")
        if city:
            kws.append(f"{u} apartments {city}")
    if loc:
        kws.append(f"new projects in {loc}")
    if city:
        kws.append(f"flats in {city}")
    kws.append(project.name)
    return list(dict.fromkeys(k.lower() for k in kws if k.strip()))


def _facts_block(project: ProjectData) -> str:
    facts = build_facts(project)
    lines = [
        f"Project name: {project.name}",
        f"Promoter: {project.promoter or 'not given'}",
        f"Location: {location_line(project) or 'not given'}",
        f"City: {project.city or 'not given'}",
        f"RERA number: {project.rera_number}",
        f"Available unit types: {', '.join(project.available_units) if project.available_units else 'not given'}",
        f"Lowest price: {format_inr(project.lowest_price_inr) if project.lowest_price_inr else 'NOT GIVEN – no price wording at all'}",
        f"Largest carpet area: {project.max_carpet_sqft:,} sq ft" if project.max_carpet_sqft else "Carpet area: not given",
        f"Travel times: {'; '.join(project.travel_times) if project.travel_times else 'not given'}",
        f"Amenities: {', '.join(project.amenities) if project.amenities else 'not given'}",
        f"Possession: {project.possession or 'not given'}",
        f"Call to action: {cta_line(project)}",
        "Selling lines in priority order: " + " | ".join(f.display for f in facts),
    ]
    return "\n".join(lines)


def _limits_block(campaign: str) -> str:
    return "\n".join(
        f"- {f}: {v['min_count']}–{v['max_count']} items, each at most {v['max_chars']} characters"
        for f, v in LIMITS[campaign].items()
    )


def _fit(text: str, max_chars: int) -> str:
    """Trim to the limit at a word boundary (never mid-word)."""
    t = re.sub(r"\s+", " ", str(text)).strip()
    if len(t) <= max_chars:
        return t
    cut = t[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;:-–|")
    return cut


def _fix_case(text: str, project: ProjectData) -> str:
    """BHK / RERA and acronyms from the JSON (e.g. ITPL) always upper-case."""
    text = re.sub(r"\bbhk(s?)\b", lambda m: "BHK" + m.group(1), str(text), flags=re.I)
    text = re.sub(r"\brera\b", "RERA", text, flags=re.I)
    for word in set(re.findall(r"\b[A-Z]{3,}\b", json.dumps(project.raw_data, ensure_ascii=False))):
        text = re.sub(rf"\b{word}\b", word, text, flags=re.I)
    return text


def _star_prices(text: str, project: ProjectData) -> str:
    """'₹96 Lakh' -> '₹96 Lakh*' when the JSON lists extra charges or a '*' disclaimer."""
    if not (project.extra_charges or any(str(d).strip().startswith("*") for d in project.disclaimers)):
        return text
    # Match the whole amount (number + unit + any existing "*") so nothing is inserted mid-amount
    text = re.sub(r"(₹\s*\d+(?:\.\d+)?)\s*\*\s*(Lakh|Lac|Crore|Cr)\b\*?", r"\1 \2", text, flags=re.I)  # "₹96 *Lakh*"
    return re.sub(r"₹\s*\d+(?:\.\d+)?(?:\s*(?:Lakh|Lac|Crore|Cr)\b)?\*?",
                  lambda m: m.group(0) if m.group(0).endswith("*") else m.group(0) + "*", text, flags=re.I)


def _fit_desc(text: str, max_chars: int, rera: str) -> str:
    """Trim a description but never cut the RERA number: shorten the words before it."""
    t = re.sub(r"\s+", " ", str(text)).strip()
    if len(t) <= max_chars or not rera or rera not in t:
        return _fit(t, max_chars)
    tail = f"RERA: {rera}"
    head = t.replace(f"RERA: {rera}", "").replace(rera, "").strip(" .,;:-–|")
    room = max_chars - len(tail) - 2
    return (f"{_fit(head, room)}. {tail}" if room > 8 else tail)[:max_chars]


def _ensure_rera(items: List[str], rera: str, max_chars: int) -> List[str]:
    """Guarantee the RERA number appears whole in at least one description."""
    key = re.sub(r"[^a-z0-9]", "", rera.lower())
    if not rera or any(key in re.sub(r"[^a-z0-9]", "", d.lower()) for d in items):
        return items
    tail = f"RERA: {rera}"
    if not items:
        return [tail[:max_chars]]
    i = min(range(len(items)), key=lambda k: len(items[k]))      # shortest description takes it
    room = max_chars - len(tail) - 2
    items = list(items)
    items[i] = f"{_fit(items[i].rstrip('.'), room)}. {tail}" if room > 8 else tail[:max_chars]
    return items


def _clean(campaign: str, raw: Dict[str, Any], project: ProjectData) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    rera = (project.rera_number or "").strip()
    for f, lim in LIMITS[campaign].items():
        v = raw.get(f)
        items = [v] if isinstance(v, str) else list(v or [])
        items = [_star_prices(_fix_case(x, project), project) for x in items if str(x).strip()]
        if f == "descriptions":
            items = [_fit_desc(x, lim["max_chars"], rera) for x in items]
        else:
            items = [_fit(x, lim["max_chars"]) for x in items]
        items = list(dict.fromkeys(i for i in items if i))[: lim["max_count"]]
        if f == "descriptions":
            items = _ensure_rera(items, rera, lim["max_chars"])
        out[f] = (items[0] if items else "") if lim["max_count"] == 1 else items
    return out


def _title(text: str) -> str:
    """Title case that keeps BHK, RERA and other acronyms upper-case."""
    return " ".join(w.upper() if w.lower() in {"bhk", "rera", "itpl"} else (w if w.isupper() else w.capitalize())
                    for w in text.split())


def _template(campaign: str, project: ProjectData, keywords: List[str]) -> Dict[str, Any]:
    """Fact-only text when Gemini isn't available."""
    name = project.name
    city = project.city or project.marketing_name or ""
    loc = (project.marketing_name or city).split(",")[0].strip()
    units = project.formatted_units_summary if project.available_units else ""
    price = format_inr(project.lowest_price_inr) if project.lowest_price_inr else ""
    amen = amenity_highlight(project).replace("the ", "", 1).title() if project.amenities else ""
    rera = f"RERA: {project.rera_number}"
    cta = "Book a site visit" if project.site_visits.formatted_text else "Enquire today"
    travel = project.travel_times[0] if project.travel_times else ""
    heads = [name, f"{units} Homes in {loc}" if units else f"New Homes in {loc}",
             f"Homes from {price}" if price else f"Homes in {city}", f"{name}, {city}",
             cta, amen, travel, f"Homes in {loc}"]
    kw_heads = [_title(k) for k in keywords if len(k) <= 30][:3]
    if campaign == "search":
        descs = [
            f"{units + ' homes' if units else 'Homes'} at {name}, {loc}. {rera}"[:90],
            f"{('From ' + price + '. ') if price else ''}{amen + '. ' if amen else ''}{cta}.",
            f"{travel + '. ' if travel else ''}{cta} at {name}.",
        ]
        slug = re.sub(r"[^A-Za-z0-9]+", "-", loc).strip("-")[:15]
        return {"headlines": kw_heads + heads, "descriptions": descs, "path1": slug,
                "path2": (units.split()[0] + "-BHK" if units else "Homes")[:15]}
    long_heads = [f"{units + ' homes' if units else 'Homes'} at {name}, {loc}" + (f" – from {price}" if price else ""),
                  f"{name}: {amen.lower()} and more in {loc}" if amen else f"Discover {name} in {city}"]
    descs = [f"{rera}. {cta} at {name}, {loc}.",
             f"{amen + '. ' if amen else ''}{travel + '. ' if travel else ''}{cta}."]
    return {"headlines": [name, f"Homes in {loc}"] + kw_heads, "long_headlines": long_heads, "descriptions": descs,
            "business_name": project.promoter or name}


def generate_ad_text(project: ProjectData, campaign: str, keywords: Optional[List[str]] = None,
                     festival: str = "None", api_key: Optional[str] = None,
                     feedback: str = "") -> AdText:
    """Generate one campaign's text. feedback: reviewer notes when regenerating after a reject."""
    if campaign not in LIMITS:
        raise ValueError(f"Unknown campaign {campaign!r}")
    kws = [k.strip() for k in (keywords or default_keywords(project)) if k.strip()]
    notes: List[str] = []
    try:
        from gemini_text import credentials_available, generate_json

        if not credentials_available(api_key):
            raise RuntimeError("no Gemini credentials")
        prompt = PROMPT_PATH.read_text(encoding="utf-8").format(
            campaign_label="Google Search responsive search ad" if campaign == "search" else "Google Demand Gen ad",
            facts=_facts_block(project),
            keywords="\n".join(f"- {k}" for k in kws) or "- (none)",
            limits=_limits_block(campaign),
            fields=", ".join(LIMITS[campaign]),
            banned=", ".join(BANNED_WORDS),
            price_words=", ".join(PRICE_WORDS),
            festival=festival if festival not in ("None", "Family", "") else "none (no festival wording)",
            feedback=feedback.strip() or "none",
        )
        data, used = None, ""
        for attempt in range(2):     # a reply cut off mid-JSON gets one retry
            try:
                data, used = generate_json(prompt, api_key=api_key, temperature=0.5,
                                           max_output_tokens=16384, timeout=120)
                break
            except ValueError as exc:
                if attempt:
                    raise RuntimeError(f"Gemini returned invalid JSON twice ({exc})")
        if isinstance(data, list):
            data = data[0] if data else {}
        fields = _clean(campaign, data, project)
        return AdText(campaign, fields, used, kws, notes)
    except Exception as exc:
        notes.append(f"Gemini unavailable ({exc}); used the fact-only template.")
    return AdText(campaign, _clean(campaign, _template(campaign, project, kws), project), "template", kws, notes)
