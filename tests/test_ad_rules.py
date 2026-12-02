"""
Rule checks on a good sample ad and deliberately bad ads (Search + Demand Gen).

Run:  .venv/bin/python -m pytest tests/test_ad_rules.py      (if pytest is installed)
  or: .venv/bin/python tests/test_ad_rules.py                (built-in runner)
"""

import copy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ad_rules import check_ad, hard_failures  # noqa: E402
from project_data import parse_project_json  # noqa: E402

PROJECT = parse_project_json(ROOT / "inputs" / "project.json")          # Aurelia Heights, has a price
RERA = PROJECT.rera_number
_raw = copy.deepcopy(PROJECT.raw_data)
for _u in _raw["units"]:
    _u.pop("price_min_inr", None)
    _u.pop("price_max_inr", None)
NO_PRICE = parse_project_json(_raw)                                       # same project, no price
KEYWORDS = ["2 bhk flats in hoodi", "flats in bengaluru"]

GOOD_SEARCH = {
    "headlines": ["2 BHK Flats in Hoodi", "Aurelia Heights", "Homes from ₹96 Lakh*",
                  "5 min to Hoodi Metro", "Book Your Site Visit"],
    "descriptions": ["2 & 3 BHK homes at Aurelia Heights, Hoodi. Up to 1,680 sq ft carpet.",
                     f"Book your site visit – Sat & Sun. RERA: {RERA}"],
    "path1": "Hoodi", "path2": "2-3-BHK",
}
GOOD_DEMAND_GEN = {
    "headlines": ["2 BHK Flats in Hoodi from ₹96 Lakh*", "Aurelia Heights, Bengaluru"],
    "long_headlines": ["2 & 3 BHK homes at Aurelia Heights, 5 min to Hoodi Metro"],
    "descriptions": [f"Book your site visit this weekend. RERA: {RERA}"],
    "business_name": "Aurelia Developers",
}


def failed_ids(campaign, ad, project=PROJECT, keywords=KEYWORDS, hard_only=False):
    res = check_ad(campaign, ad, project, keywords)
    return {r.id for r in res if not r.passed and (r.severity == "hard" or not hard_only)}


def bad(base, **changes):
    ad = copy.deepcopy(base)
    ad.update(changes)
    return ad


# ── Good samples pass everything ───────────────────────────────────────────
def test_good_search_passes():
    assert failed_ids("search", GOOD_SEARCH) == set()


def test_good_demand_gen_passes():
    assert failed_ids("demand_gen", GOOD_DEMAND_GEN) == set()


# ── Deliberately bad ads: each breaks one rule ─────────────────────────────
def test_missing_rera():
    ad = bad(GOOD_SEARCH, descriptions=["2 & 3 BHK homes at Aurelia Heights.", "Book your site visit."])
    assert "rera" in failed_ids("search", ad)


def test_search_headline_over_30():
    ad = bad(GOOD_SEARCH, headlines=GOOD_SEARCH["headlines"] + ["Spacious Homes Near Hoodi Metro Station"])
    assert "limits" in failed_ids("search", ad)


def test_demand_gen_headline_over_40():
    ad = bad(GOOD_DEMAND_GEN, headlines=["Spacious 2 & 3 BHK Homes Near Hoodi Metro Now"])
    assert len(ad["headlines"][0]) > 40
    assert "limits" in failed_ids("demand_gen", ad)


def test_demand_gen_40_is_fine_but_too_long_for_search():
    h = "2 BHK Flats in Hoodi from ₹96 Lakh*"       # 35 chars
    assert "limits" not in failed_ids("demand_gen", bad(GOOD_DEMAND_GEN, headlines=[h]))
    assert "limits" in failed_ids("search", bad(GOOD_SEARCH, headlines=GOOD_SEARCH["headlines"] + [h]))


def test_description_over_90():
    ad = bad(GOOD_SEARCH, descriptions=[GOOD_SEARCH["descriptions"][1],
                                        "x" * 60 + " spacious homes with landscaped gardens nearby"])
    assert "limits" in failed_ids("search", ad)


def test_too_few_headlines():
    ad = bad(GOOD_SEARCH, headlines=["Aurelia Heights", "2 BHK Flats in Hoodi"])
    assert "counts" in failed_ids("search", ad)


def test_too_many_demand_gen_headlines():
    ad = bad(GOOD_DEMAND_GEN, headlines=[f"Aurelia Heights {i}" for i in range(6)])
    assert "counts" in failed_ids("demand_gen", ad)


def test_banned_words():
    for word in ["Best Homes in Hoodi", "Guaranteed Returns", "Lowest Price in Hoodi", "No.1 Project"]:
        ad = bad(GOOD_SEARCH, headlines=GOOD_SEARCH["headlines"] + [word])
        assert "banned" in failed_ids("search", ad), word


def test_banned_word_inside_other_word_is_fine():
    # "bestseller"-style matches must not trip the rule; "Beston Road" is a place
    ad = bad(GOOD_SEARCH, headlines=GOOD_SEARCH["headlines"] + ["Near Beston Road"])
    assert "banned" not in failed_ids("search", ad)


def test_price_words_without_price():
    ad = bad(GOOD_SEARCH, headlines=["2 BHK Flats in Hoodi", "Aurelia Heights", "Affordable 2 BHK Homes"])
    assert "price_words" in failed_ids("search", ad, project=NO_PRICE)


def test_price_amount_without_price():
    assert "price_words" in failed_ids("search", GOOD_SEARCH, project=NO_PRICE)   # good ad says ₹96 Lakh


def test_invented_number():
    ad = bad(GOOD_SEARCH, headlines=GOOD_SEARCH["headlines"] + ["3 min to Hoodi Metro"])
    assert "facts" in failed_ids("search", ad)


def test_invented_price():
    ad = bad(GOOD_SEARCH, headlines=GOOD_SEARCH["headlines"] + ["Homes from ₹79 Lakh"])
    assert "facts" in failed_ids("search", ad)


def test_real_numbers_pass():
    ad = bad(GOOD_SEARCH, headlines=GOOD_SEARCH["headlines"] + ["10 min to ITPL", "Up to 1,680 sq ft"])
    assert "facts" not in failed_ids("search", ad)


def test_travel_time_with_extra_place_words_is_fine():
    ad = bad(GOOD_SEARCH, headlines=GOOD_SEARCH["headlines"] + ["10 min to ITPL Whitefield"])
    assert "facts" not in failed_ids("search", ad)


def test_travel_time_wrong_number_with_extra_words():
    ad = bad(GOOD_SEARCH, headlines=GOOD_SEARCH["headlines"] + ["8 min to ITPL Whitefield"])
    assert "facts" in failed_ids("search", ad)


def test_price_without_star_when_extra_charges():
    ad = bad(GOOD_SEARCH, headlines=GOOD_SEARCH["headlines"][:-1] + ["Homes from ₹96 Lakh"])
    assert "price_star" in failed_ids("search", bad(ad, headlines=[h.replace("*", "") for h in ad["headlines"]]))


def test_generator_adds_the_star():
    from ad_text import _clean
    out = _clean("search", {"headlines": ["From ₹96 Lakh", "A", "B"], "descriptions": ["x", "y"]}, PROJECT)
    assert any("₹96 Lakh*" in h for h in out["headlines"])


def test_star_is_not_doubled():
    from ad_text import _star_prices
    for src, want in [("From ₹96 Lakh*", "From ₹96 Lakh*"), ("From ₹96 Lakh", "From ₹96 Lakh*"),
                      ("₹96 *Lakh*", "₹96 Lakh*"), ("₹1.42 Cr and ₹96 Lakh*", "₹1.42 Cr* and ₹96 Lakh*")]:
        assert _star_prices(src, PROJECT) == want, (src, _star_prices(src, PROJECT))


def test_duplicates_are_a_warning_only():
    ad = bad(GOOD_SEARCH, headlines=GOOD_SEARCH["headlines"] + ["aurelia heights"])
    assert "duplicates" in failed_ids("search", ad)
    assert "duplicates" not in failed_ids("search", ad, hard_only=True)


def test_shouting_and_bangs():
    ad = bad(GOOD_SEARCH, headlines=GOOD_SEARCH["headlines"] + ["HUGE HOMES Await!!"])
    assert "editorial" in failed_ids("search", ad)


def test_place_acronym_from_json_is_not_shouting():
    ad = bad(GOOD_SEARCH, headlines=GOOD_SEARCH["headlines"] + ["10 min to ITPL"])
    assert "editorial" not in failed_ids("search", ad)


def test_no_keyword_in_headlines():
    ad = bad(GOOD_SEARCH, headlines=["Aurelia Heights", "Book Your Site Visit", "5 min to Hoodi Metro"])
    assert "keywords" in failed_ids("search", ad)


def test_hard_failures_block_approval():
    ad = bad(GOOD_SEARCH, headlines=GOOD_SEARCH["headlines"] + ["Best Homes Guaranteed"],
             descriptions=["No RERA here.", "Still none."])
    hard = {r.id for r in hard_failures(check_ad("search", ad, PROJECT, KEYWORDS))}
    assert {"banned", "rera"} <= hard


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS  {name}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL  {name} {exc}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
