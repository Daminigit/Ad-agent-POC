# Approval Screen Spec (task 2.5)

Page: **Ad Approval** (`pages/2_Ad_Approval.py`, opens from the sidebar of the video app).
Pipeline: `ad_pipeline.py` · rules: `ad_rules.py` · judge: `ad_judge.py` + `prompts/ad_judge.txt` ·
media checks: `media_checks.py` · decisions: `output/approvals/<project>.json`.

## Flow

1. **Project** – sample (Aurelia Heights) or upload: project JSON, logo, approved renders (uploads are kept in
   `output/approvals/uploads/<project>/`).
2. **Inputs** – target keywords (one per line, pre-filled from the JSON), festival wording, reviewer name,
   videos to check (from `output/`).
3. **Run** – `Generate ad text`, `Make image ads (4–6 renders)`, `Check videos`, or `Run everything`.
4. **Review** – one card per ad, grouped in tabs: Search text · Demand Gen text · Image ads · Videos ·
   Ready to publish.

## What each card shows

| Area | Text ads (Search, Demand Gen) | Image ads | Videos |
|---|---|---|---|
| **The ad** | Google-style preview + every asset with its character count (x/30, x/40, x/90) | The image (landscape 1200×628, square 1080×1080, portrait 1080×1350) and its source render | Video player |
| **Rule results** | ✅/❌ per rule: RERA in a description, character limits, asset counts, banned words, price wording without a price, numbers and travel times match the JSON (hard); duplicates, ALL CAPS/!!, keyword in a headline (soft, ⚠️) | – | – |
| **Checks** | – | RERA readable (OCR) · Nothing that isn't in the project (Gemini compares with the render) | RERA readable on ≥ 90 % of seconds (OCR, Gemini second opinion) · Nothing that isn't in the project (4 frames vs the renders) |
| **Judge flags** | Verdict (approve / needs changes / reject), scores 1–5 for accuracy, compliance, clarity, keyword relevance, appeal, flags by severity (🔴 high, 🟠 medium, 🟡 low) with a suggested fix | – | – |
| **Status** | pending · approved · rejected (+ "blocked" while a hard rule or check fails) | same | same |

## Buttons

| Button | Enabled when | What it does |
|---|---|---|
| **✅ Approve** | No failed hard rule and no failed check. If the judge said *reject* / *needs changes*, gave a high flag, or a check could not run, the approver must tick "I've read the judge's flags… and still approve" | Saves `approved` with reviewer, time and the ad's version |
| **❌ Reject** | At least one reject reason picked | Saves `rejected` with reasons and note |
| **🔄 Regenerate** (text) | Always | Writes a new version using the reject reasons, note, failed rules and the judge's high/medium flags as feedback; rules and judge run again |
| **🔄 Re-check** (image/video) | Always | Runs the media checks again |

A decision belongs to one **version** of the ad (a hash of its content). A regenerated ad starts as *pending*.

## Reject reasons (fixed list, multi-select, plus an optional note)

- Wrong or unsupported fact
- RERA number missing or unreadable
- Banned or misleading claim
- Shows something not in the project
- Too long / cut off / unclear
- Off-brand tone or look
- People look unnatural
- Poor image or video quality
- Other

## Ready to publish

The last tab lists the latest decision per ad when it is *approved* (`ad_pipeline.approved_items()`); the publish
step should take ads only from this list.

## Rule list per campaign type

| Rule | Search | Demand Gen | Severity |
|---|---|---|---|
| RERA number in at least one description | ✓ | ✓ | hard |
| Headlines ≤ 30 chars, 3–15 | ✓ | – | hard |
| Headlines ≤ 40 chars, 1–5 | – | ✓ | hard |
| Long headlines ≤ 90 chars, 1–5 | – | ✓ | hard |
| Descriptions ≤ 90 chars (Search 2–4, Demand Gen 1–5) | ✓ | ✓ | hard |
| Paths ≤ 15 chars / business name ≤ 25 chars | ✓ | ✓ | hard |
| No banned words (best, no. 1, guaranteed, assured returns, lowest price, cheapest, risk-free, 100%, …) | ✓ | ✓ | hard |
| No price wording or amounts when the JSON has no price | ✓ | ✓ | hard |
| Numbers and "N min/km to X" claims match the JSON | ✓ | ✓ | hard |
| No duplicate assets | ✓ | ✓ | soft |
| No ALL CAPS words (except acronyms in the JSON) or repeated !! | ✓ | ✓ | soft |
| A headline contains a target keyword | ✓ | ✓ | soft |

Tests: `tests/test_ad_rules.py` – a good sample of each type plus 19 more cases, mostly deliberately bad ads (`.venv/bin/python tests/test_ad_rules.py`).
