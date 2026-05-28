"""Tests for title normalization in features_recovery.

These functions decide which user tracks match a ReccoBeats track during gap
recovery, so their behavior — especially what they DON'T collapse — is load-
bearing for feature coverage. The critical invariant: distinct musical works
(Original Mix vs Remix vs Radio Edit) must stay distinct.
"""

from features_recovery import _norm, _norm_loose


class TestNorm:
    def test_lowercases_and_strips_nonalnum(self):
        assert _norm("Midnight City") == "midnightcity"

    def test_strips_punctuation_and_parens(self):
        assert _norm("Get Lucky (Radio Edit)") == "getluckyradioedit"

    def test_keeps_digits(self):
        assert _norm("1979") == "1979"

    def test_empty(self):
        assert _norm("") == ""

    def test_idempotent(self):
        once = _norm("Some Track!!")
        assert _norm(once) == once


class TestNormLoose:
    def test_strips_parenthetical_feat(self):
        assert _norm_loose("Latch (feat. Sam Smith)") == "latch"

    def test_strips_trailing_feat(self):
        assert _norm_loose("Latch feat. Sam Smith") == "latch"

    def test_strips_ft_abbreviation(self):
        assert _norm_loose("Stay ft. Mikky Ekko") == "stay"

    def test_strips_featuring_spelled_out(self):
        assert _norm_loose("Stay featuring Mikky Ekko") == "stay"

    def test_feat_is_case_insensitive(self):
        assert _norm_loose("Latch (FEAT. Sam Smith)") == "latch"

    def test_plain_title_matches_norm(self):
        title = "Midnight City"
        assert _norm_loose(title) == _norm(title)


class TestMixSuffixesStayDistinct:
    """The load-bearing invariant: ' - <suffix>' marks a distinct work and
    must NOT be stripped, or different mixes collapse onto one ReccoBeats id."""

    def test_radio_edit_suffix_preserved(self):
        assert _norm_loose("Animals - Radio Edit") == "animalsradioedit"

    def test_original_mix_and_remix_differ(self):
        original = _norm_loose("Strangers - Original Mix")
        remix = _norm_loose("Strangers - Remix")
        assert original != remix

    def test_feat_stripped_but_remix_kept(self):
        # parenthetical feat removed, remix suffix retained
        assert _norm_loose("Title (feat. A) - Remix") == "titleremix"

    def test_extended_vs_radio_differ(self):
        assert _norm_loose("Faded - Extended Mix") != _norm_loose("Faded - Radio Edit")
