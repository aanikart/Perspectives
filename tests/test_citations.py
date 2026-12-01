"""Strict citation validator: sentence splitting (abbreviations, initials, decimals) and rules."""
import pytest

from pipeline.citations import check_citations, cited_ids, split_sentences

ALLOWED = {"rss:a1", "rss:b2", "guardian:c3"}


@pytest.mark.parametrize("abbr", ["Rep.", "Sen.", "Gov.", "Mr.", "Mrs.", "Ms.", "Dr.", "St.",
                                  "U.S.", "U.K.", "U.N."])
def test_abbreviation_before_a_name_does_not_split(abbr):
    text = f"It quotes {abbr} Smith at length [rss:a1]. It omits the vote count [rss:b2]."
    check = check_citations(text, ALLOWED)
    assert check.sentences == [f"It quotes {abbr} Smith at length [rss:a1].",
                               "It omits the vote count [rss:b2]."]
    assert check.ok


def test_jr_does_not_split():
    text = "It leads with Martin Luther King Jr. Day events [rss:a1]. It adds polling [rss:b2]."
    assert len(split_sentences(text)) == 2
    assert check_citations(text, ALLOWED).ok


def test_initials_and_decimals_do_not_split():
    text = "It centers J. D. Vance and a 3.5 percent rise [rss:a1]. It skips the $2.75 billion cost [rss:b2]."
    assert split_sentences(text) == ["It centers J. D. Vance and a 3.5 percent rise [rss:a1].",
                                     "It skips the $2.75 billion cost [rss:b2]."]


def test_us_at_sentence_end_with_citation():
    text = "It stresses sanctions imposed by the U.S. [rss:a1] It does not mention Europe [rss:b2]."
    check = check_citations(text, ALLOWED)
    assert check.sentences == ["It stresses sanctions imposed by the U.S. [rss:a1]",
                               "It does not mention Europe [rss:b2]."]
    assert check.ok


def test_us_at_end_of_text():
    assert split_sentences("It focuses on the U.S. [rss:a1]") == ["It focuses on the U.S. [rss:a1]"]


def test_citation_after_period_belongs_to_that_sentence():
    text = "It leads with the ruling. [rss:a1] It omits the appeal [rss:b2]."
    assert split_sentences(text) == ["It leads with the ruling. [rss:a1]", "It omits the appeal [rss:b2]."]
    assert check_citations(text, ALLOWED).ok


def test_multiple_citations_both_styles():
    assert cited_ids("It reports the vote [rss:a1][rss:b2].") == ["rss:a1", "rss:b2"]
    assert cited_ids("It reports the vote [rss:a1, guardian:c3].") == ["rss:a1", "guardian:c3"]
    assert check_citations("It reports the vote [rss:a1][rss:b2].", ALLOWED).ok


def test_missing_citation_fails_with_sentence_and_reason():
    text = "It leads with the ruling [rss:a1]. It ignores the families."
    check = check_citations(text, ALLOWED)
    assert not check.ok
    assert check.problems == [{"sentence": "It ignores the families.", "reason": "no citation"}]


def test_foreign_id_fails():
    check = check_citations("It leads with the ruling [rss:zz9].", ALLOWED)
    assert not check.ok
    assert check.problems[0]["reason"] == "unknown id(s): rss:zz9"


def test_one_foreign_id_among_good_ones_fails():
    assert not check_citations("It leads with the ruling [rss:a1, rss:zz9].", ALLOWED).ok


def test_required_ids_each_sentence_needs_one_of_its_own():
    text = "It leads with the ruling [rss:a1]. Others stress the appeal [rss:b2]."
    check = check_citations(text, ALLOWED, required_ids={"rss:a1"})
    assert [p["reason"] for p in check.problems] == ["cites none of this side's articles"]
    ok = "It leads with the ruling, unlike reports that stress the appeal [rss:a1][rss:b2]."
    assert check_citations(ok, ALLOWED, required_ids={"rss:a1"}).ok


def test_max_sentences():
    text = "One [rss:a1]. Two [rss:a1]. Three [rss:a1]."
    assert not check_citations(text, ALLOWED, max_sentences=2).ok
    assert check_citations(text, ALLOWED, max_sentences=3).ok


def test_empty_text_fails():
    assert not check_citations("", ALLOWED).ok
    assert not check_citations("   ", ALLOWED).ok


def test_trailing_uncited_fragment_fails():
    assert not check_citations("It leads with the ruling [rss:a1]. And more", ALLOWED).ok


def test_question_and_exclamation_split():
    assert len(split_sentences("Is it new? [rss:a1] Yes! [rss:b2]")) == 2


def test_party_state_parenthetical_does_not_split():
    text = "Sen. Chris Van Hollen (D-Md.) is challenging Sen. Chuck Schumer (D-N.Y.) for leader [a]."
    assert split_sentences(text) == [text]
    assert check_citations(text, {"a"}).ok


def test_parenthetical_period_with_citation_still_ends_sentence():
    text = "He spoke (in Annapolis, Md.) [a] Then he left [b]."
    assert len(split_sentences(text)) == 2
