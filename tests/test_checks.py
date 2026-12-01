"""Deterministic checks shared by summaries and framings (pipeline/checks.py): no LLM."""
import pytest

from pipeline import checks, config

IDS = {"rss:a1", "rss:b2"}


# ---------- banned phrases ----------

@pytest.mark.parametrize("text, found", [
    ("The excerpt focuses on the vote [rss:a1].", ["excerpt"]),
    ("EXCERPTS stress the vote [rss:a1].", ["excerpts"]),
    ("The Summary says little [rss:a1].", ["summary"]),
    ("Based on the text provided, the vote passed [rss:a1].", ["text provided"]),
    ("The abstract mentions a vote [rss:a1].", ["abstract"]),
    ("Its headline leads with the vote [rss:a1].", ["headline"]),
    ("Both Headlines lead with the vote [rss:a1].", ["headlines"]),
    ("THIS GROUP leads with the vote [rss:a1].", ["this group"]),
    ("This   group leads with the vote [rss:a1].", ["this group"]),     # any whitespace
    ("Only short descriptions are available [rss:a1].", ["short descriptions"]),
])
def test_banned_phrases_found_case_insensitive(text, found):
    assert checks.banned_phrases(text) == found


@pytest.mark.parametrize("text", [
    "Fox News leads with the vote [rss:a1].",
    "Right-leaning outlets focus on the cost [rss:a1].",
    "The groups met on Tuesday [rss:a1].",          # "groups" is not "this group"
    "The summit ended early [rss:a1].",             # "summit" is not "summary"
    "Headliners played the festival [rss:a1].",     # whole words only
    "Officials said the abstraction was costly [rss:a1].",
])
def test_ordinary_words_are_not_banned(text):
    assert checks.banned_phrases(text) == []


def test_citations_are_ignored_by_banned_check():
    assert checks.banned_phrases("The vote passed [rss:summary][headline:1].") == []


def test_every_configured_phrase_is_caught():
    for phrase in config.BANNED_PHRASES:
        assert checks.banned_phrases(f"Before {phrase.upper()} after [rss:a1].") == [phrase]


# ---------- word counts ----------

def test_word_count_ignores_citations():
    assert checks.word_count("One two three [rss:a1][rss:b2]. Four [rss:a1, rss:b2].") == 4


# ---------- check_text ----------

SHORT_FRAMING = checks.Rules(allowed_ids={"rss:a1"}, required_ids={"rss:a1"}, min_sentences=1,
                             max_sentences=1, max_words=config.SHORT_FRAMING_MAX_WORDS,
                             positive_only=True)
SHORT_SUMMARY = checks.Rules(allowed_ids=IDS, max_sentences=config.SHORT_SUMMARY_MAX_SENTENCES,
                             max_words=config.SHORT_SUMMARY_MAX_WORDS)


def reasons(text, rules):
    return [p["reason"] for p in checks.check_text(text, rules)]


def test_good_short_framing_passes():
    assert checks.check_text("Fox News leads with the vote count [rss:a1].", SHORT_FRAMING) == []


def test_short_framing_must_be_exactly_one_sentence():
    assert any("2 sentences, at most 1" in r
               for r in reasons("Fox leads [rss:a1]. It adds more [rss:a1].", SHORT_FRAMING))


def test_short_framing_word_limit():
    words = " ".join(["word"] * (config.SHORT_FRAMING_MAX_WORDS + 1))
    assert any(f"{config.SHORT_FRAMING_MAX_WORDS + 1} words, at most" in r
               for r in reasons(f"{words} [rss:a1].", SHORT_FRAMING))
    exact = " ".join(["word"] * config.SHORT_FRAMING_MAX_WORDS)
    assert checks.check_text(f"{exact} [rss:a1].", SHORT_FRAMING) == []


def test_short_framing_cannot_cite_other_sides():
    assert any("unknown id(s): rss:b2" in r
               for r in reasons("Fox leads, unlike CNN [rss:a1][rss:b2].", SHORT_FRAMING))


def test_short_summary_limits():
    assert checks.check_text("A vote passed [rss:a1]. It cost $4 [rss:b2].", SHORT_SUMMARY) == []
    assert any("3 sentences" in r for r in
               reasons("One [rss:a1]. Two [rss:a1]. Three [rss:b2].", SHORT_SUMMARY))
    long = " ".join(["word"] * 41)
    assert any("41 words" in r for r in reasons(f"{long} [rss:a1].", SHORT_SUMMARY))


def test_banned_phrase_is_a_problem():
    rs = reasons("The headline stresses the vote [rss:a1].", SHORT_FRAMING)
    assert len(rs) == 1 and 'banned word/phrase "headline"' in rs[0]


def test_min_sentences():
    rules = checks.Rules(allowed_ids=IDS, min_sentences=2)
    assert any("at least 2" in r for r in reasons("Only one [rss:a1].", rules))


# ---------- framings: positive claims only (no absence / comparison) ----------

@pytest.mark.parametrize("text, found", [
    ("Fox News doesn't mention the cost [rss:a1].", ["doesn't mention"]),
    ("Fox News doesn’t mention the cost [rss:a1].", ["doesn't mention"]),   # curly apostrophe
    ("Fox News does not mention the cost [rss:a1].", ["not mention"]),
    ("CNN leaves out the cost [rss:a1].", ["leaves out"]),
    ("CNN OMITS the cost [rss:a1].", ["omits"]),
    ("Unlike other outlets, CNN leads with the cost [rss:a1].", ["unlike", "other outlets"]),
    ("CNN focuses on the cost instead [rss:a1].", ["instead"]),
    ("CNN leads with the cost rather than the vote [rss:a1].", ["rather than"]),
    ("In contrast, CNN leads with the cost [rss:a1].", ["contrast"]),
])
def test_absence_phrases_found(text, found):
    assert checks.absence_phrases(text) == found


@pytest.mark.parametrize("text", [
    "Fox News focuses on the cost and quotes the mayor [rss:a1].",
    "CNN highlights the vote and mentions the cost [rss:a1].",
    "The Hill reports the omnibus bill passed [rss:a1].",        # "omnibus" is not "omit"
    "Outlets lead with the mentioned figures [rss:a1].",
    "The vote passed [rss:instead][rss:unlike].",                 # citations are ignored
])
def test_positive_claims_have_no_absence_phrases(text):
    assert checks.absence_phrases(text) == []


def test_every_configured_absence_phrase_is_caught_for_framings():
    rules = checks.Rules(allowed_ids={"rss:a1"}, positive_only=True)
    for phrase in config.ABSENCE_PHRASES:
        assert phrase in checks.absence_phrases(f"Before {phrase.upper()} after [rss:a1].")
        assert any(f'uses "{phrase}", an absence or comparison claim' in r
                   for r in reasons(f"Before {phrase} after [rss:a1].", rules))


def test_absence_check_only_when_asked():
    """Summaries don't use it (positive_only defaults to False)."""
    assert checks.check_text("The vote passed instead of failing [rss:a1].", SHORT_SUMMARY) == []
    rs = reasons("Fox leads with the vote, unlike CNN [rss:a1].", SHORT_FRAMING)
    assert len(rs) == 1 and '"unlike"' in rs[0]


def test_short_framing_cap_is_35_with_25_as_target():
    assert config.SHORT_FRAMING_TARGET_WORDS == 25 and config.SHORT_FRAMING_MAX_WORDS == 35
    thirty = " ".join(["word"] * 30)
    assert checks.check_text(f"{thirty} [rss:a1].", SHORT_FRAMING) == []
