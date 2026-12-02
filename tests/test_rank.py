"""Ranking shared by the page and the pipeline: all three sides, then outlets, then recency.
Never which side covered a story."""
from pipeline.rank import rank_key, top_multi_side

RATINGS = {"L1": "left", "L2": "left", "C1": "center", "R1": "right", "R2": "right"}


def arts(*outlets, at="2026-12-02T10:00:00+00:00"):
    return [{"outlet": o, "published_at": at} for o in outlets]


STORIES = {
    "three_sides": arts("L1", "C1", "R1"),
    "more_outlets_two_sides": arts("L1", "L2", "R1", "R2"),
    "two_sides_newer": arts("L1", "C1", at="2026-12-02T12:00:00+00:00"),
    "two_sides_older": arts("C1", "R1", at="2026-12-01T12:00:00+00:00"),
    "one_side": arts("L1", "L2"),
}


def test_three_sides_first_then_outlets_then_recency():
    assert top_multi_side(STORIES, RATINGS, 10) == [
        "three_sides", "more_outlets_two_sides", "two_sides_newer", "two_sides_older"]


def test_single_side_never_selected_and_n_respected():
    assert "one_side" not in top_multi_side(STORIES, RATINGS, 10)
    assert top_multi_side(STORIES, RATINGS, 2) == ["three_sides", "more_outlets_two_sides"]


def test_lean_does_not_change_rank():
    """Swapping which side covered a story (left <-> right) gives the same key."""
    flipped = {"L1": "right", "L2": "right", "C1": "center", "R1": "left", "R2": "left"}
    for a in STORIES.values():
        assert rank_key(a, RATINGS) == rank_key(a, flipped)
