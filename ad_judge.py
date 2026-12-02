"""
LLM Judge – one prompt for Search and Demand Gen text
=====================================================
Sends the ad, the project facts, the keywords and the code rule results to Gemini
(prompts/ad_judge.txt) and returns a verdict, scores and flags for the approval screen.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from ad_rules import CAMPAIGN_LABELS, RuleResult
from ad_text import _facts_block
from project_data import ProjectData

PROMPT_PATH = Path(__file__).parent / "prompts" / "ad_judge.txt"
SCORE_KEYS = ["accuracy", "compliance", "clarity", "keyword_relevance", "appeal"]


@dataclass
class JudgeResult:
    verdict: str = "not_judged"          # approve | needs_changes | reject | not_judged
    scores: Dict[str, int] = field(default_factory=dict)
    flags: List[Dict[str, str]] = field(default_factory=list)
    summary: str = ""
    model: str = ""
    error: str = ""

    @property
    def high_flags(self) -> List[Dict[str, str]]:
        return [f for f in self.flags if f.get("severity") == "high"]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def judge_ad(campaign: str, ad: Dict[str, Any], project: ProjectData, keywords: List[str],
             rule_results: Optional[List[RuleResult]] = None, api_key: Optional[str] = None) -> JudgeResult:
    """Run the judge. Never raises: on failure the result says 'not_judged' with the reason."""
    try:
        from gemini_text import credentials_available, generate_json

        if not credentials_available(api_key):
            return JudgeResult(error="No Gemini credentials – judge skipped")
        rules_txt = "\n".join(
            f"- {'PASS' if r.passed else 'FAIL'} [{r.severity}] {r.label}{': ' + r.detail if r.detail else ''}"
            for r in (rule_results or [])
        ) or "- (not run)"
        prompt = PROMPT_PATH.read_text(encoding="utf-8").format(
            campaign=CAMPAIGN_LABELS.get(campaign, campaign),
            facts=_facts_block(project),
            keywords="\n".join(f"- {k}" for k in keywords) or "- (none)",
            ad=json.dumps(ad, ensure_ascii=False, indent=1),
            rules=rules_txt,
        )
        data, used = None, ""
        for attempt in range(2):
            try:
                data, used = generate_json(prompt, api_key=api_key, temperature=0.1, max_output_tokens=16384, timeout=120)
                break
            except ValueError:
                if attempt:
                    raise
        if isinstance(data, list):
            data = data[0] if data else {}
        verdict = str(data.get("verdict", "")).lower().strip()
        if verdict not in ("approve", "needs_changes", "reject"):
            verdict = "needs_changes"
        scores = {}
        for k in SCORE_KEYS:
            try:
                scores[k] = max(1, min(5, int(data.get("scores", {}).get(k, 0))))
            except (TypeError, ValueError):
                continue
        flags = [
            {"severity": str(f.get("severity", "low")).lower(), "asset": str(f.get("asset", "")),
             "issue": str(f.get("issue", "")), "suggestion": str(f.get("suggestion", ""))}
            for f in (data.get("flags") or []) if isinstance(f, dict) and f.get("issue")
        ]
        # A high flag can never come with an "approve"
        if verdict == "approve" and any(f["severity"] == "high" for f in flags):
            verdict = "needs_changes"
        return JudgeResult(verdict, scores, flags, str(data.get("summary", "")), used)
    except Exception as exc:
        return JudgeResult(error=f"Judge failed: {exc}")
