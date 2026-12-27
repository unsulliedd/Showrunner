# ruff: noqa: RUF001 (Turkish letters are the point of this data)
"""Re-split by timing: the words of the subtitle laid onto the reference cues as an ordered whole, by time, by length
against each cue and at punctuation, every word kept once and in order. Pairs by meaning use a stand-in model: a text's
meaning is the words `wN` it holds."""

from __future__ import annotations

import random
import re
from collections.abc import Sequence
from itertools import pairwise
from typing import Any

import numpy as np
import pytest

from showrunner.core.cue import Cue
from showrunner.stages.subtitles.phrases import holds
from showrunner.stages.subtitles.resplit import (
    HOLD,
    PULLS,
    Tuning,
    accepts,
    by_timing,
    plain_words,
    unmarked,
    wordless,
)
from showrunner.stages.subtitles.starts import FRAME
from showrunner.stages.subtitles.timing import Timing, fix, fixed


def meant(texts: Sequence[str]) -> np.ndarray:
    found = np.zeros((len(texts), 100), np.float32)
    for row, text in enumerate(texts):
        for word in re.findall(r"w(\d+)", text):
            found[row, int(word) % 100] += 1.0
        found[row] /= max(float(np.linalg.norm(found[row])), 1e-9)
    return found


def words(cues: list[Cue]) -> list[str]:
    # Without the ellipses at a word's edges, which go where a cut sentence is joined on one cue.
    return [unmarked(word) for cue in cues for word in plain_words(cue.text)]


def test_a_sentence_over_a_short_cue_stays_whole_and_takes_both_cues_time() -> None:
    # Cutting inside the sentence costs more than leaving the short cue without words.
    reference = [Cue(0.0, 1.0, "Go."), Cue(1.0, 4.0, "Run to the house and hide.")]
    line = Cue(0.0, 4.0, "bir iki üç dört beş altı yedi sekiz")
    assert by_timing([line], reference).cues() == [Cue(0.0, 4.0, "bir iki üç dört beş altı yedi sekiz")]


def test_a_line_of_two_sentences_over_two_cues_is_cut_where_the_lengths_fit() -> None:
    reference = [Cue(0.0, 2.0, "Where were you all night?"), Cue(2.0, 4.0, "Out.")]
    line = Cue(0.0, 4.0, "Bütün gece neredeydin? Dışarıda.")
    assert [cue.text for cue in by_timing([line], reference).cues()] == ["Bütün gece neredeydin?", "Dışarıda."]


def test_lines_a_cue_early_land_where_their_length_fits() -> None:
    # The times of a real episode: a sync right overall puts these lines about a second early, chained end to start, so
    # by overlap alone both sentences of the third went onto one short cue and the fourth was cut over two.
    reference = [
        Cue(1.34, 2.88, "Well, Sam, we found\nanother leak"),
        Cue(3.01, 4.55, "and I believe only you\ncan fix it."),
        Cue(4.68, 6.80, "I guess you are talking about\nthe broken water main."),
        Cue(6.93, 9.06, "Yes, the water level is\nslowly rising every hour!"),
        Cue(9.18, 11.06, "I need you\nto find the cause."),
        Cue(11.18, 13.27, "Sir, I think I am a bit\ntoo senior for this job."),
    ]
    lines = [
        Cue(0.20, 3.59, "Evet, Sam. Yeni bir sızıntı bulduk\nve bence bunu sadece sen onarırsın."),
        Cue(3.59, 5.97, "Sanırım şu patlayan büyük\nsu borusundan bahsediyorsunuz efendim."),
        Cue(5.97, 10.05, "Evet. Su seviyesi her saat yükseliyor.\nNedenini bulmanı istiyorum."),
        Cue(10.05, 12.42, "Efendim, bence ben bu iş için\nbiraz fazla kıdemliyim."),
    ]
    result = {cue.start: cue.text.replace("\n", " ") for cue in by_timing(lines, reference).cues()}
    assert result[4.68] == "Sanırım şu patlayan büyük su borusundan bahsediyorsunuz efendim."
    assert result[6.93] == "Evet. Su seviyesi her saat yükseliyor."
    assert result[9.18] == "Nedenini bulmanı istiyorum."
    assert result[11.18] == "Efendim, bence ben bu iş için biraz fazla kıdemliyim."


def test_no_word_moves_further_than_the_longest_move() -> None:
    # The second cue is 4 s past the line and the first is said over: the whole line stays on it.
    reference = [Cue(0.0, 2.0, "Hi there."), Cue(6.0, 8.0, "How are you doing today?")]
    line = Cue(0.0, 2.0, "Merhaba. Bugün nasılsın bakalım?")
    assert by_timing([line], reference).cues() == [Cue(0.0, 2.0, "Merhaba. Bugün nasılsın bakalım?")]


def test_a_cut_moves_to_punctuation_nearby() -> None:
    reference = [Cue(0.0, 2.0, "Hello there."), Cue(2.0, 4.0, "How are you?")]
    line = Cue(0.0, 4.0, "Merhaba dostum, nasılsın bugün?")
    result = by_timing([line], reference).cues()
    assert [cue.text for cue in result] == ["Merhaba dostum,", "nasılsın bugün?"]


def test_a_cut_prefers_another_speaker() -> None:
    # By time alone the cut would fall after "-Eve".
    reference = [Cue(0.0, 2.8, "- Where are you going?"), Cue(2.8, 4.0, "- Home.")]
    line = Cue(0.0, 4.0, "-Nereye gidiyorsun\n-Eve dönüyorum")
    result = by_timing([line], reference).cues()
    assert [cue.text for cue in result] == ["-Nereye gidiyorsun", "-Eve dönüyorum"]


def test_two_lines_on_one_cue_are_joined_and_put_on_its_lines() -> None:
    reference = [Cue(0.0, 4.0, "I told you\nnot to touch that.")]
    lines = [Cue(0.0, 2.0, "Sana söyledim,"), Cue(2.1, 4.0, "ona dokunma dedim.")]
    result = by_timing(lines, reference).cues()
    assert result == [Cue(0.0, 4.0, "Sana söyledim,\nona dokunma dedim.")]


def test_a_short_text_stays_on_one_line_and_a_long_one_goes_on_two() -> None:
    reference = [Cue(0.0, 2.0, "Yes,\nsir.")]
    assert by_timing([Cue(0.0, 2.0, "Evet efendim.")], reference).cues()[0].text == "Evet efendim."
    long = "Bunu sana kaç kere söyledim ama sen hiç dinlemedin beni"
    one_line = [Cue(0.0, 2.0, "Fine.")]
    assert by_timing([Cue(0.0, 2.0, long)], one_line).cues()[0].text.count("\n") == 1


def test_speakers_each_get_a_line() -> None:
    reference = [Cue(0.0, 2.0, "- Hi. - Hello.")]
    result = by_timing([Cue(0.0, 2.0, "- Selam. - Merhaba.")], reference).cues()
    assert result[0].text == "- Selam.\n- Merhaba."


def test_a_cue_the_next_line_is_said_over_longer_goes_to_the_next_line() -> None:
    # The first line stays on screen 0.4 s into the third cue, which the second line is said over for 1.5 s.
    reference = [
        Cue(51.9, 53.6, "And it's 'cause my dad doesn't have one."),
        Cue(53.8, 55.1, "So I wanna get him one!"),
        Cue(55.2, 57.1, "Dammit, what is wrong with everybody?"),
    ]
    lines = [
        Cue(51.6, 55.6, "Babamda olmadığı için diyorlar. Ben de almak istiyorum işte."),
        Cue(55.6, 57.3, "Kahretsin! Herkesin neyi var böyle?"),
    ]
    result = by_timing(lines, reference).cues()
    assert [cue.text.replace("\n", " ") for cue in result] == [
        "Babamda olmadığı için diyorlar.",
        "Ben de almak istiyorum işte.",
        "Kahretsin! Herkesin neyi var böyle?",
    ]


def test_speakers_marked_with_an_em_dash_each_get_a_line() -> None:
    reference = [Cue(0.0, 2.0, "- What's that? - A hair dryer!")]
    result = by_timing([Cue(0.0, 2.0, "— Bu ne? — Saç kurutma makinesi!")], reference).cues()
    assert result[0].text == "— Bu ne?\n— Saç kurutma makinesi!"


def test_a_speaker_after_a_sentence_end_gets_a_line_where_the_cue_starts_mid_line() -> None:
    reference = [Cue(0.0, 2.0, "Got any? - Got what?")]
    result = by_timing([Cue(0.0, 2.0, "Sizde hiç var mı? — Ne var mı?")], reference).cues()
    assert result[0].text == "Sizde hiç var mı?\n— Ne var mı?"


def test_a_dash_inside_a_sentence_is_not_a_speaker() -> None:
    reference = [Cue(0.0, 2.0, "Well - fine.")]
    result = by_timing([Cue(0.0, 2.0, "Peki — tamam.")], reference).cues()
    assert result[0].text == "Peki — tamam."


def test_a_line_over_no_cue_keeps_its_own_timing_and_text() -> None:
    reference = [Cue(0.0, 1.0, "One."), Cue(5.0, 6.0, "Two.")]
    lines = [Cue(0.0, 1.0, "Bir."), Cue(2.0, 3.0, "Şarkı\nsözü"), Cue(5.0, 6.0, "İki.")]
    result = by_timing(lines, reference).cues()
    assert result == [Cue(0.0, 1.0, "Bir."), Cue(2.0, 3.0, "Şarkı\nsözü"), Cue(5.0, 6.0, "İki.")]


def test_a_clip_at_a_cue_s_edge_is_a_sync_error_not_the_line() -> None:
    reference = [Cue(0.0, 2.0, "First line."), Cue(2.0, 4.0, "Second line.")]
    # Runs 0.2 s into the second cue.
    lines = [Cue(0.0, 2.2, "Birinci satır."), Cue(2.2, 4.0, "İkinci satır.")]
    result = by_timing(lines, reference).cues()
    assert [cue.text for cue in result] == ["Birinci satır.", "İkinci satır."]


def test_fewer_words_than_cues_lend_the_empty_cue_s_time() -> None:
    reference = [Cue(0.0, 1.0, "Wait."), Cue(1.0, 2.0, "Wait!")]
    result = by_timing([Cue(0.0, 2.0, "Bekle!")], reference).cues()
    assert result == [Cue(0.0, 2.0, "Bekle!")]


def test_an_italic_line_cut_in_two_stays_italic_in_both() -> None:
    reference = [Cue(0.0, 2.0, "Once upon"), Cue(2.0, 4.0, "a time.")]
    result = by_timing([Cue(0.0, 4.0, r"{\an8}{\i1}Bir varmış bir yokmuş{\i0}")], reference).cues()
    assert result[0].text.startswith(r"{\an8}{\i1}")
    assert result[1].text.startswith(r"{\an8\i1}")
    assert words(result) == ["Bir", "varmış", "bir", "yokmuş"]


def test_a_reference_cue_given_to_no_line_is_left_out() -> None:
    reference = [Cue(0.0, 1.0, "Hi."), Cue(1.0, 2.0, "[DOOR SLAMS]"), Cue(2.0, 3.0, "Bye.")]
    lines = [Cue(0.0, 1.0, "Selam."), Cue(2.0, 3.0, "Hoşça kal.")]
    assert [cue.text for cue in by_timing(lines, reference).cues()] == ["Selam.", "Hoşça kal."]


def test_empty_lines_and_lines_of_markup_hold_nothing_to_move() -> None:
    reference = [Cue(0.0, 1.0, "Hi.")]
    lines = [Cue(0.0, 1.0, ""), Cue(0.0, 1.0, r"{\i1}{\i0}"), Cue(0.0, 1.0, "Selam.")]
    assert by_timing(lines, reference).cues() == [Cue(0.0, 1.0, "Selam.")]


def test_no_reference_keeps_every_line() -> None:
    lines = [Cue(0.0, 1.0, "Bir."), Cue(1.0, 2.0, "İki.")]
    assert by_timing(lines, []).cues() == lines


@pytest.mark.parametrize("seed", range(300))
def test_every_word_is_kept_once_and_in_order(seed: int) -> None:
    """Random lines and cues, overlapping, nested, of no length, out of order: the words come out as they went in."""
    rng = random.Random(seed)

    def cues(count: int, prefix: str) -> list[Cue]:
        found = []
        for number in range(count):
            start = rng.uniform(0, 60)
            length = rng.choice([0.0, rng.uniform(0.05, 0.5), rng.uniform(0.5, 8)])
            text = " ".join(
                rng.choice(
                    [f"{prefix}{number}w{word}", f"{prefix}{number}w{word}.", "-", r"{\i1}x", r"y{\i0}", "...z", "z…"]
                )
                for word in range(rng.randint(0, 9))
            )
            if rng.random() < 0.2:
                text = "Mrph hmm."
            if rng.random() < 0.3:
                text = text.replace(" ", "\n", 1)
            found.append(Cue(start, start + length, text))
        if rng.random() < 0.7:
            found.sort(key=lambda cue: cue.start)
        return found

    lines = cues(rng.randint(0, 25), "t")
    # Any values in range keep the words as well.
    tuning = Tuning(rng.randint(20, 80), rng.randint(0, 80), rng.uniform(0, 2), rng.choice(list(PULLS)))
    layout = by_timing(lines, cues(rng.randint(0, 25), "e"), tuning, embed=rng.choice([None, meant]))
    result = layout.cues()
    assert words(result) == words(lines)
    assert all(cue.end >= cue.start for cue in result)
    assert sum(unit.count for unit in layout.units) == len(layout.words)


# A reference with an aside the translation has no line for, before three cues the subtitle's sentences say.
_ASIDE = [
    Cue(0.0, 2.0, "Wow, look."),
    Cue(2.1, 4.0, "You must be w1."),
    Cue(4.1, 6.0, "I heard of w2."),
    Cue(6.1, 8.0, "You never respect w3."),
]
_SAID = [Cue(0.0, 5.0, "Sen w1 olmalısın. Hakkında w2 çok şey duydum."), Cue(5.1, 8.0, "Hiç w3 saygı duymuyorsun.")]


def test_by_length_alone_a_sentence_takes_an_aside_and_the_next_is_cut() -> None:
    assert [cue.text for cue in by_timing(_SAID, _ASIDE).cues()] == [
        "Sen w1 olmalısın.",
        "Hakkında w2 çok",
        "şey duydum.",
        "Hiç w3 saygı duymuyorsun.",
    ]


def test_pieces_paired_by_meaning_leave_the_aside_without_words() -> None:
    layout = by_timing(_SAID, _ASIDE, embed=meant)
    assert [(unit.slot, unit.count) for unit in layout.units] == [(0, 0), (1, 3), (2, 5), (3, 4)]
    assert [cue.text for cue in layout.cues()] == [
        "Sen w1 olmalısın.",
        "Hakkında w2 çok şey duydum.",
        "Hiç w3 saygı duymuyorsun.",
    ]


def test_pieces_the_model_pairs_with_nothing_are_laid_as_without_it() -> None:
    def unrelated(texts: Sequence[str]) -> np.ndarray:
        return np.eye(len(texts), dtype=np.float32)

    assert by_timing(_SAID, _ASIDE, embed=unrelated) == by_timing(_SAID, _ASIDE)


def test_new_counts_move_only_the_cuts() -> None:
    reference = [Cue(0.0, 2.0, "A"), Cue(2.0, 4.0, "B")]
    layout = by_timing([Cue(0.0, 4.0, "bir iki üç dört")], reference)
    moved = layout.with_counts([3, 1]).cues()
    assert [cue.text for cue in moved] == ["bir iki üç", "dört"]
    with pytest.raises(ValueError, match="words placed"):
        layout.with_counts([3, 2])


def test_no_word_moves_across_a_kept_line() -> None:
    reference = [Cue(0.0, 1.0, "A"), Cue(5.0, 6.0, "B")]
    lines = [Cue(0.0, 1.0, "bir iki"), Cue(2.0, 3.0, "kendi"), Cue(5.0, 6.0, "üç")]
    layout = by_timing(lines, reference)
    assert layout.barriers() == frozenset({1})
    with pytest.raises(ValueError, match="kept line"):
        layout.with_counts([1, 2])


def test_the_values_are_read_from_the_settings_and_one_that_cannot_be_taken_is_its_default() -> None:
    settings = {"timing.longest_line": "37", "timing.smallest_overlap": "0.5", "timing.punctuation": "strong"}
    assert Tuning.read(settings) == Tuning(longest_line=37, smallest_overlap=0.5, punctuation="strong")
    wrong = {"timing.longest_line": "5", "timing.two_lines_from": "many", "timing.punctuation": "loud", "window": "9"}
    assert Tuning.read(wrong) == Tuning()


@pytest.mark.parametrize(
    ("key", "text", "taken"),
    [
        ("timing.longest_line", "", True),
        ("timing.longest_line", "37", True),
        ("timing.longest_line", "19", False),
        ("timing.longest_line", "37.5", False),
        ("timing.smallest_overlap", "0.5", True),
        ("timing.smallest_overlap", "3", False),
        ("timing.punctuation", "weak", True),
        ("timing.punctuation", "loud", False),
        ("ai.window", "20", True),
        ("ai.window", "1", False),
        ("ai.other", "1", False),
        ("other.longest_line", "37", False),
    ],
)
def test_a_value_is_taken_only_within_its_range_or_choices(key: str, text: str, taken: bool) -> None:
    assert accepts(key, text) is taken


def test_the_longest_line_decides_where_a_text_wraps() -> None:
    reference = [Cue(0.0, 2.0, "One line.")]
    text = "Bunu yarın sabah erkenden yapacağız."  # 36 characters
    assert "\n" not in by_timing([Cue(0.0, 2.0, text)], reference).cues()[0].text
    assert by_timing([Cue(0.0, 2.0, text)], reference, Tuning(longest_line=30)).cues()[0].text.count("\n") == 1


def test_two_lines_from_decides_when_a_two_line_cue_gets_two() -> None:
    reference = [Cue(0.0, 2.0, "Two\nlines.")]
    text = "Yarın sabah gidiyoruz."  # 22 characters
    assert "\n" not in by_timing([Cue(0.0, 2.0, text)], reference).cues()[0].text
    assert by_timing([Cue(0.0, 2.0, text)], reference, Tuning(two_lines_from=10)).cues()[0].text.count("\n") == 1


def test_a_larger_smallest_overlap_leaves_a_short_overlap_out() -> None:
    reference = [Cue(0.0, 2.0, "First."), Cue(2.0, 4.0, "Second.")]
    line = Cue(0.0, 2.4, "bir iki üç dört")  # 0.4 s over the second cue, which no other line takes
    assert [cue.end for cue in by_timing([line], reference).cues()] == [4.0]
    assert [cue.end for cue in by_timing([line], reference, Tuning(smallest_overlap=0.5)).cues()] == [2.0]


def test_a_stronger_pull_moves_a_cut_further_to_punctuation() -> None:
    reference = [Cue(0.0, 2.0, "One two three four five."), Cue(2.0, 4.0, "Seven eight.")]
    line = Cue(0.0, 4.0, "Bir iki. üç dört beş altı yedi sekiz")
    weak = by_timing([line], reference, Tuning(punctuation="weak")).cues()
    strong = by_timing([line], reference, Tuning(punctuation="strong")).cues()
    assert strong[0].text == "Bir iki."
    assert weak[0].text != "Bir iki."


def test_left_out_sound_descriptions_take_no_words() -> None:
    reference = [Cue(1.0, 2.0, "I hate them."), Cue(2.1, 4.0, "[laughter]")]
    line = [Cue(1.5, 3.5, "Onlardan nefret ediyorum.")]
    # Kept, the sound cue is a slot like any other and takes the end of the sentence.
    assert len(by_timing(line, reference).cues()) == 2
    (whole,) = by_timing(line, reference, keep_sounds=False).cues()
    assert (whole.start, whole.end, whole.text) == (1.0, 2.0, "Onlardan nefret ediyorum.")


def test_a_lines_own_sound_description_keeps_its_timing_when_left_out() -> None:
    reference = [Cue(1.0, 2.0, "Hello."), Cue(2.5, 4.0, "Bye.")]
    lines = [Cue(1.0, 2.0, "Merhaba."), Cue(2.2, 2.6, "[kapı]"), Cue(2.7, 4.0, "Hoşça kal.")]
    cues = by_timing(lines, reference, keep_sounds=False).cues()
    assert [(c.start, c.end, c.text) for c in cues] == [
        (1.0, 2.0, "Merhaba."),
        (2.2, 2.6, "[kapı]"),
        (2.5, 4.0, "Hoşça kal."),
    ]


# A sentence cut in two lines with ellipses, its tail timed over a mumbled cue.
MUMBLED = [
    Cue(1.0, 3.0, "We're gonna do a big tour\ndown to the coast"),
    Cue(3.1, 6.4, "to help save the old harbour,\nand you can be a part of it."),
    Cue(6.9, 9.1, "Mrph rmhmhm rm.\n-[laughter]"),
    Cue(9.2, 11.1, "Sam Porter, you speak\nwhen you're spoken to!"),
]
TAILED = [
    Cue(1.0, 3.0, "Sahile doğru uzun bir tura çıkacağız."),
    Cue(3.1, 6.1, "Eski limanı kurtarmak için\nsiz de bunun bir parçası..."),
    Cue(6.9, 9.1, "...olabilirsiniz."),
    Cue(9.2, 11.1, "Sam Porter, konuşmanı\nsöylediğim zaman konuş!"),
]


@pytest.mark.parametrize("ellipsis", ["...", "…"])
@pytest.mark.parametrize("pull", list(PULLS))
def test_a_tail_over_a_cue_of_no_words_joins_the_sentence_it_continues(ellipsis: str, pull: str) -> None:
    lines = [Cue(cue.start, cue.end, cue.text.replace("...", ellipsis)) for cue in TAILED]
    result = by_timing(lines, MUMBLED, Tuning(punctuation=pull)).cues()
    assert [(cue.start, cue.end) for cue in result] == [(1.0, 3.0), (3.1, 6.4), (9.2, 11.1)]  # not the empty cue's
    assert result[1].text == "Eski limanı kurtarmak için siz de\nbunun bir parçası olabilirsiniz."


def test_a_line_ends_at_its_last_cue_with_words_not_at_the_mumble_it_is_said_over() -> None:
    reference = [
        Cue(64.898, 66.650, "We're gonna do a big tour\ndown in Central America"),
        Cue(66.775, 70.028, "to help save the rainforest,\nand you can be a part of it."),
        Cue(70.540, 72.739, "Mrph rmhmhm rm."),
        Cue(72.864, 74.700, "Sam Porter, you speak\nwhen you're spoken to!"),
    ]
    lines = [
        Cue(66.910, 69.916, "büyük bir Orta Amerika turnesine\nçıkacağız ve siz de bunun bir parçası..."),
        Cue(70.116, 71.720, "...olabilirsiniz."),
        Cue(72.900, 74.600, "Sam Porter, konuşmanı\nsöylediğim zaman konuş!"),
    ]
    result = by_timing(lines, reference).cues()
    assert [(cue.start, cue.end) for cue in result] == [(66.775, 70.028), (72.864, 74.700)]
    assert result[0].text.endswith("bir parçası olabilirsiniz.")


def test_another_speakers_line_after_a_trailing_ellipsis_gets_its_own_cue() -> None:
    reference = [
        Cue(57.224, 58.767, 'Sam Porter,\nyou say "excuse me"!'),
        Cue(59.140, 60.269, "Okay."),
        Cue(60.394, 61.520, "Go ahead."),
        Cue(61.645, 62.938, "Children, we are\na national choir called"),
    ]
    lines = [
        Cue(56.223, 58.827, "Sam Porter, hemen özür dile...\nTamam."),
        Cue(59.429, 62.301, "- Devam edin.\n- Bizler Neşeli Çocuklar adında ulusal..."),
    ]
    result = by_timing(lines, reference).cues()
    assert [(cue.start, cue.end) for cue in result] == [
        (57.224, 58.767),
        (59.140, 60.269),
        (60.394, 61.520),
        (61.645, 62.938),
    ]
    assert [cue.text.replace("\n", " ") for cue in result][:3] == [
        "Sam Porter, hemen özür dile...",
        "Tamam.",
        "- Devam edin.",
    ]


@pytest.mark.parametrize("ellipsis", ["...", "…", "...."])
def test_the_ellipses_of_a_cut_sentence_go_where_its_halves_share_a_cue(ellipsis: str) -> None:
    reference = [Cue(0.0, 3.0, "You can be a part of it.")]
    lines = [Cue(0.0, 1.5, rf"{{\i1}}bir parçası{ellipsis}{{\i0}}"), Cue(1.5, 3.0, f"{ellipsis}olabilirsiniz.")]
    assert [cue.text for cue in by_timing(lines, reference).cues()] == [r"{\i1}bir parçası{\i0} olabilirsiniz."]


def test_an_ellipsis_with_no_word_of_its_own_stays() -> None:
    reference = [Cue(0.0, 3.0, "Let's review it.")]
    lines = [Cue(0.0, 1.5, "gözden ...."), Cue(1.5, 3.0, "...geçirelim.")]
    assert [cue.text for cue in by_timing(lines, reference).cues()] == ["gözden .... ...geçirelim."]


@pytest.mark.parametrize(
    ("word", "bare"), [("parçası...", "parçası"), ("…olabilir.", "olabilir."), ("....bir", "bir"), ("a...b", "a...b")]
)
def test_a_word_is_read_without_the_ellipses_at_its_edges(word: str, bare: str) -> None:
    assert unmarked(word) == bare


def test_two_lines_joined_by_ellipses_keep_their_own_cues_where_each_fits() -> None:
    reference = [Cue(0.0, 2.0, "We run a shop called"), Cue(2.1, 4.0, "the Blue Door.")]
    lines = [Cue(0.0, 2.0, "Bizim bir dükkânımız var..."), Cue(2.1, 4.0, "...adı Mavi Kapı.")]
    assert [cue.text for cue in by_timing(lines, reference).cues()] == [line.text for line in lines]


def test_a_reference_cue_of_trailing_moans_draws_no_line_to_it() -> None:
    # The moans have no line of their own: read as one sentence, they would take one and shift the lines before them.
    reference = [
        Cue(6.46, 9.3, "or we let our water out\nand ruin our entire valley!"),
        Cue(9.42, 11.09, "Well, I for one,\nam not washing anymore!"),
        Cue(12.64, 14.39, "uh, I'll try to\nfind a solution."),
        Cue(14.51, 16.26, "We don't want\nyour proposals, cheat!"),
        Cue(16.39, 17.93, "Gimme that!"),
        Cue(18.06, 19.56, "Damn you, Brown,\nget out of town!"),
        Cue(19.68, 21.06, "You fraud!"),
        Cue(21.24, 22.48, "Oh... oh...\noh... oh!"),
        Cue(22.61, 24.73, "Mr. Porteous, help me!"),
        Cue(24.86, 26.9, "I-- do not\nknow you sir."),
        Cue(27.54, 28.69, "Oh... oh..."),
        Cue(28.82, 29.9, "Up yours!!"),
        Cue(30.03, 31.24, "Yeah take that!!"),
        Cue(31.36, 32.37, "Look,\nthat's my dog!"),
    ]
    lines = [
        Cue(8.71, 14.3, "...ya da çöplerimizi salıp tüm gezegeni\nöldüreceğiz. Ben, şahsen, artık oynamayacağım!"),
        Cue(14.3, 18.22, "— Bir çözüm bulmaya çalışacağım.\n— Senin çözümlerini istemiyoruz, sahtekâr!"),
        Cue(18.22, 19.35, "Ver onu bana!"),
        Cue(19.35, 22.84, "— Kahrol Brown! Kasabadan defol!\n— Pis kandırıkçı!"),
        Cue(24.91, 28.85, "— Bay Porteous, yardım edin.\n— Sizi tanımıyorum beyefendi."),
        Cue(31.58, 32.47, "Hah, al sana!"),
    ]
    result = {cue.start: cue.text.replace("\n", " ") for cue in by_timing(lines, reference).cues()}
    assert result[16.39] == "Ver onu bana!"
    assert result[18.06] == "— Kahrol Brown!"


def test_a_whole_line_of_its_own_stays_on_a_cue_of_no_words() -> None:
    reference = [Cue(0.0, 2.0, "Do you want to come with us?"), Cue(2.1, 4.0, "Mrph rmhmhm.")]
    lines = [Cue(0.0, 2.0, "Bizimle gelmek ister misin?"), Cue(2.1, 4.0, "Hayır!")]
    assert [cue.text for cue in by_timing(lines, reference).cues()] == ["Bizimle gelmek ister misin?", "Hayır!"]


def test_a_sentence_opening_a_longer_line_stays_on_a_cue_of_no_words() -> None:
    reference = [Cue(0.0, 2.0, "Do you want to come?"), Cue(2.1, 3.0, "Mrph?"), Cue(3.1, 5.0, "I am going home.")]
    lines = [Cue(0.0, 2.0, "Gelmek ister misin?"), Cue(2.1, 5.0, "Hayır! Ben eve gidiyorum.")]
    result = [cue.text for cue in by_timing(lines, reference).cues()]
    assert result == ["Gelmek ister misin?", "Hayır!", "Ben eve gidiyorum."]


def test_a_sentence_timed_well_after_a_cue_of_no_words_is_not_drawn_to_it() -> None:
    reference = [Cue(0.0, 1.0, "Call me."), Cue(1.1, 2.0, "Mrph rmhmhm rm."), Cue(2.6, 4.0, "Aah!")]
    lines = [Cue(0.0, 1.0, "Beni ara."), Cue(3.5, 5.0, "Sami!")]
    assert [(cue.start, cue.text) for cue in by_timing(lines, reference).cues()][-1] == (2.6, "Sami!")


@pytest.mark.parametrize(
    "text",
    ["Mrph rmhmhm rm.\n-[laughter]", "Hmm.", "Mm-hmm!", "<i>Pfft</i>", "(muffled) Mmm!", "Lalala", "Хм-м", "Мрф"],
)
def test_sounds_that_are_no_words_are_told(text: str) -> None:
    assert wordless(text)


@pytest.mark.parametrize(
    "text",
    [
        "Why?", "My.", "TV!", "Dr.", "Mr. Mrs.", "Shhh!", "Psssst!", "Aaaa!", "No, no, no!", "Mama", "Banana",
        "Rm 237", "[laughter]", "♪", "", "Mm", "Brr, it's cold.", "はい", "مرحبا", "שלום", "Ναι", "Да", "Çık", "Şu",
        "Съм.", "Mən.",
    ],
)  # fmt: skip
def test_words_and_what_cannot_be_judged_are_not_taken_for_sounds(text: str) -> None:
    assert not wordless(text)


@pytest.mark.parametrize("pull", list(PULLS))
def test_a_cut_at_an_ellipsis_where_the_reference_trails_off_too_is_kept(pull: str) -> None:
    reference = [
        Cue(0.0, 2.5, "Let us give thanks\nfor the bread..."),
        Cue(2.6, 3.9, "and the wine."),
        Cue(4.0, 6.0, "Lord, hear us."),
    ]
    lines = [
        Cue(0.0, 4.0, "Ekmek için şükredelim,\nekmek... ve şarap için."),
        Cue(4.0, 6.0, "Tanrım, bizi duy."),
    ]
    result = [cue.text.replace("\n", " ") for cue in by_timing(lines, reference, Tuning(punctuation=pull)).cues()]
    assert result == ["Ekmek için şükredelim, ekmek...", "ve şarap için.", "Tanrım, bizi duy."]


def test_a_line_taken_up_on_an_ellipsis_stays_joined_where_the_reference_trails_off() -> None:
    reference = [
        Cue(0.0, 2.0, "It is needed for the facts of life."),
        Cue(2.1, 3.0, "So let's review..."),
        Cue(3.1, 5.0, "Sam left in the third year,"),
    ]
    lines = [
        Cue(0.0, 2.6, "Hayat için gereklidir. Bir kez daha\ngözden ...."),
        Cue(2.7, 5.0, "...geçirelim. Sam üçüncü yılda gitti,"),
    ]
    result = [cue.text.replace("\n", " ") for cue in by_timing(lines, reference).cues()]
    assert result == ["Hayat için gereklidir. Bir kez daha", "gözden .... ...geçirelim.", "Sam üçüncü yılda gitti,"]


def heard(*spans: tuple[float, float], length: float = 10.0) -> bytes:
    """A voice map of `length` seconds, a voice heard over each of `spans`."""
    return bytes(any(start <= frame * FRAME < end for start, end in spans) for frame in range(round(length / FRAME)))


SONG = [Cue(2.1, 4.0, "♪ You and me girl ♪"), Cue(4.1, 6.0, "♪ Forever and ever ♪")]


def test_a_line_before_a_song_left_out_ends_at_its_own_cue_where_the_voice_map_tells_them_apart() -> None:
    reference = [Cue(0.0, 2.0, "I'm gonna kick you both in the nuts!"), *SONG]
    layout = by_timing([Cue(0.0, 3.0, "İkinizin de taşaklarını tekmeleyeceğim!")], reference)
    assert [cue.end for cue in layout.cues()] == [4.0]  # without a map the empty cue still lends its time
    assert [cue.end for cue in layout.cues(heard((0.0, 1.8), (2.2, 6.0)))] == [2.0]


def test_a_line_cut_back_from_a_song_keeps_the_shortest_time_on_screen() -> None:
    reference = [Cue(0.0, 1.0, "Kick them!"), Cue(1.1, 3.0, "♪ You and me girl ♪"), Cue(3.1, 5.0, "♪ Forever ♪")]
    layout = by_timing([Cue(0.0, 2.0, "Tekmele!")], reference)
    voice = heard((0.0, 0.8), (1.2, 6.0))
    assert [cue.end for cue in layout.cues(voice, Timing(shortest=1.5))] == [1.5]


def test_a_single_empty_cue_still_lends_its_time_with_a_voice_map() -> None:
    reference = [Cue(0.0, 1.0, "Wait."), Cue(1.0, 2.0, "Wait!")]
    layout = by_timing([Cue(0.0, 2.0, "Bekle!")], reference)
    assert layout.cues(heard((0.0, 0.5))) == [Cue(0.0, 2.0, "Bekle!")]


REFERENCE = [Cue(0.0, 2.0, "How are we all doing today?"), Cue(3.0, 5.0, "Fine, thank you.")]
LINES = [Cue(0.0, 2.0, "Bugün nasılsınız?"), Cue(3.0, 5.0, "İyiyiz, teşekkürler.")]


@pytest.mark.parametrize(
    ("voice", "end"),
    [
        ((0.0, 2.5), 2.8),  # the voice goes on a little: the line ends with it, then holds
        ((0.0, 2.8), 2.31),  # further than the reach: another's voice, only the hold past its own end
        ((0.0, 1.5), 2.0),  # the voice stops more than the hold before the end: the end stays
    ],
)
def test_a_line_ends_where_its_voice_stops_soon_after_and_holds(voice: tuple[float, float], end: float) -> None:
    result = by_timing(LINES, REFERENCE).cues(heard(voice, (3.0, 5.0)))
    assert [cue.end for cue in result] == [end, 5.0]


def test_a_line_holds_past_the_last_voice_in_it() -> None:
    result = by_timing(LINES, REFERENCE).cues(heard((0.0, 1.9), (3.0, 5.0)))
    assert result[0].end == pytest.approx(1.9 + HOLD)


def test_the_hold_stops_at_the_next_line_less_the_gap() -> None:
    result = by_timing(LINES, REFERENCE).cues(heard((0.0, 2.5), (3.0, 5.0)), Timing(gap=0.4))
    assert result[0].end == 2.6


def test_without_a_voice_map_no_line_holds() -> None:
    assert [cue.end for cue in by_timing(LINES, REFERENCE).cues()] == [2.0, 5.0]


def test_the_hold_moves_no_end_earlier_and_keeps_the_order() -> None:
    reference = [Cue(n * 1.5, n * 1.5 + 1.0, f"Line number {n}.") for n in range(8)]
    lines = [Cue(n * 1.5, n * 1.5 + 1.0, f"Satır {n}.") for n in range(8)]
    voice = heard(*[(n * 1.5, n * 1.5 + 0.2 * n) for n in range(8)], length=13.0)
    layout = by_timing(lines, reference)
    before, after = layout.cues(), layout.cues(voice, Timing(gap=0.1))
    assert all(new.end >= old.end for new, old in zip(after, before, strict=True))
    assert all(a.end <= b.start - 0.1 + 1e-9 for a, b in pairwise(after))
    assert [cue.start for cue in after] == [cue.start for cue in before]
    assert any(new.end > old.end for new, old in zip(after, before, strict=True))


def test_a_line_chained_to_the_next_keeps_its_end() -> None:
    reference = [Cue(0.0, 2.0, "How are we all doing today?"), Cue(2.12, 4.0, "Fine, thank you.")]
    lines = [Cue(0.0, 2.0, "Bugün nasılsınız?"), Cue(2.12, 4.0, "İyiyiz, teşekkürler.")]
    result = by_timing(lines, reference).cues(heard((0.0, 4.0)))
    assert [cue.end for cue in result] == [2.0, 4.0]


SENTENCE = [Cue(0.0, 2.0, "and put them in a choir where we sing and dance"), Cue(3.5, 5.0, "to save the forests.")]
SENTENCE_LINES = ["şarkı söyleyip dans ediyoruz ve Yağmur", "Ormanları'nı kurtarıyoruz."]


@pytest.mark.parametrize(
    ("first", "second", "start", "end"),
    [
        ("şarkı söyleyip dans ediyoruz ve Yağmur", "Ormanları'nı kurtarıyoruz.", 3.5, 3.49),
        ("şarkı söyleyip dans ediyoruz.", "Ormanları kurtarıyoruz.", 3.5, 2.0),  # a sentence ends
        ("şarkı söyleyip dans ediyoruz ve", "- Ormanları kurtarıyoruz.", 3.5, 2.0),  # another speaker
        ("şarkı söyleyip dans ediyoruz...", "Tamam.", 3.5, 2.0),  # an ellipsis before a capital: another speaker
        ("şarkı söyleyip dans ediyoruz...", "...ormanları kurtarmak için.", 3.5, 3.49),
        ("şarkı söyleyip dans ediyoruz ve Yağmur", "Ormanları'nı kurtarıyoruz.", 4.5, 2.0),  # too long a gap
    ],
)
def test_a_short_gap_inside_a_sentence_is_closed_with_or_without_a_voice_map(
    first: str, second: str, start: float, end: float
) -> None:
    reference = [SENTENCE[0], Cue(start, start + 1.5, SENTENCE[1].text)]
    layout = by_timing([Cue(0.0, 2.0, first), Cue(start, start + 1.5, second)], reference)
    for voice in (None, heard((0.0, 1.5), (start, start + 1.5))):
        assert layout.cues(voice, Timing(gap=0.01))[0].end == end


@pytest.mark.parametrize("gap", [0.01, 0.08, 0.3])
def test_a_line_whose_voice_goes_on_past_its_cue_is_held_over_the_pause_whatever_the_gap(gap: float) -> None:
    # The cue ends 2.5 s before the next line, but the voice goes on to 3.0 s: the pause heard is 1.5 s.
    reference = [SENTENCE[0], Cue(4.5, 6.0, SENTENCE[1].text)]
    layout = by_timing([Cue(0.0, 2.0, SENTENCE_LINES[0]), Cue(4.5, 6.0, SENTENCE_LINES[1])], reference)
    result = layout.cues(heard((0.0, 3.0), (4.5, 6.0)), Timing(gap=gap))
    assert result[0].end == pytest.approx(4.5 - gap)


@pytest.mark.parametrize("gap", [0.01, 0.08, 0.3])
def test_a_pause_heard_longer_than_the_short_gap_is_not_held_whatever_the_gap(gap: float) -> None:
    reference = [SENTENCE[0], Cue(4.1, 5.6, SENTENCE[1].text)]
    layout = by_timing([Cue(0.0, 2.0, SENTENCE_LINES[0]), Cue(4.1, 5.6, SENTENCE_LINES[1])], reference)
    result = layout.cues(heard((0.0, 2.0), (4.1, 5.6)), Timing(gap=gap))
    assert result[0].end == pytest.approx(2.0 + HOLD)


# Turkish lines cut between their phrases, told by the word lists.


def cut(lines: list[Cue], reference: list[Cue], **more: Any) -> list[Cue]:
    return by_timing(lines, reference, phrases=holds, **more).cues()


def test_a_line_no_cut_fits_goes_over_both_cues_as_a_whole() -> None:
    reference = [Cue(1.0, 2.6, "Now let's get out"), Cue(2.7, 3.7, "of here.")]
    line = Cue(1.0, 3.7, "Şimdi burdan gidelim.")
    assert [cue.text for cue in by_timing([line], reference).cues()] == ["Şimdi burdan", "gidelim."]
    assert cut([line], reference) == [line]


def test_a_long_line_is_cut_where_its_clause_ends_not_where_the_reference_line_does() -> None:
    reference = [
        Cue(1.0, 3.5, "If you don't bring the money by tomorrow,"),
        Cue(3.6, 6.2, "you'll never see your wife again."),
    ]
    line = Cue(1.0, 6.2, "Eğer yarına kadar parayı getirmezsen karını bir daha göremezsin.")
    assert [cue.text for cue in cut([line], reference)] == [
        "Eğer yarına kadar parayı getirmezsen",
        "karını bir daha göremezsin.",
    ]


# One sentence said over three cues, a pause after it, then another line.
_THREE = [Cue(1.0, 2.0, "I came here"), Cue(2.1, 3.0, "just to"), Cue(3.1, 4.4, "talk to you."), Cue(9.0, 10.0, "Go.")]
_TALK = [Cue(1.0, 4.4, "Sadece seninle konuşmak istiyorum."), Cue(9.0, 10.0, "Git.")]


def test_a_line_over_three_cues_stays_until_the_last_one_ends_with_or_without_a_voice_map() -> None:
    silent, spoken = bytes(400), bytes([*[0] * 31, *[1] * 110, *[0] * 259])
    assert cut(_TALK, _THREE) == _TALK
    for voice in (silent, spoken):
        first, _ = by_timing(_TALK, _THREE, phrases=holds).cues(voice)
        assert (first.start, first.text) == (1.0, _TALK[0].text)
        assert first.end >= 4.4


def test_the_timing_fix_after_it_keeps_the_words_and_the_starts() -> None:
    result = cut(_TALK, _THREE)
    after = fixed(result, fix(result, Timing(shortest=1.2, fastest=20.0, cut_back=True)))
    assert [(cue.start, cue.text) for cue in after] == [(cue.start, cue.text) for cue in result]
    assert after[1].end == pytest.approx(10.2)


@pytest.mark.parametrize(
    "reference",
    [
        [Cue(1.0, 2.6, "Now let's go."), Cue(2.7, 3.7, "Out of here.")],  # two sentences
        [Cue(1.0, 2.6, "Now let's get out"), Cue(4.0, 5.0, "of here.")],  # a pause between
        [Cue(1.0, 5.0, "Now let's get out"), Cue(5.1, 9.0, "of here.")],  # too long on screen
        [Cue(1.0, 2.6, "Now let's get out"), Cue(2.7, 3.7, "- Of here?")],  # another speaker
        [Cue(1.0, 2.6, "♪ Now let's get out"), Cue(2.7, 3.7, "of here ♪")],  # sung
        [Cue(1.0, 2.6, "Now let's get out"), Cue(2.7, 3.7, "Hmm mhm")],  # no words
    ],
)
def test_only_cues_of_one_spoken_sentence_close_together_make_a_chain(reference: list[Cue]) -> None:
    line = Cue(reference[0].start, reference[-1].end, "Şimdi burdan gidelim.")
    layout = by_timing([line], reference, phrases=holds)
    assert not any(unit.chained for unit in layout.units)
    assert words(layout.cues()) == words([line])


def test_two_lines_of_the_subtitle_keep_their_own_cues() -> None:
    reference = [Cue(1.0, 2.6, "I went to the station"), Cue(2.7, 4.6, "but you were not there.")]
    lines = [Cue(1.0, 2.6, "İstasyona gittim"), Cue(2.7, 4.6, "ama sen orada yoktun.")]
    assert cut(lines, reference) == lines


def test_a_line_over_a_chain_holds_one_sentence() -> None:
    reference = [Cue(1.0, 2.6, "Wait, let's get out"), Cue(2.7, 3.7, "of here.")]
    line = Cue(1.0, 3.7, "Bekle. Burdan gidelim.")
    layout = by_timing([line], reference, phrases=holds)
    assert not any(unit.chained for unit in layout.units)


def test_an_italic_line_over_a_chain_keeps_its_markup() -> None:
    reference = [Cue(0.0, 2.0, "Once upon"), Cue(2.0, 4.0, "a time.")]
    line = Cue(0.0, 4.0, r"{\an8}{\i1}Bir varmış bir yokmuş{\i0}")
    assert cut([line], reference) == [line]


def test_the_rows_of_a_line_are_cut_between_phrases() -> None:
    reference = [Cue(0.0, 5.0, "I did all I could\nto save the old harbour, you know.")]
    line = Cue(0.0, 5.0, "Eski limanı kurtarmak için siz de bunun bir parçası olabilirsiniz.")
    assert by_timing([line], reference).cues()[0].text == (
        "Eski limanı kurtarmak için siz de\nbunun bir parçası olabilirsiniz."
    )
    assert cut([line], reference)[0].text == "Eski limanı kurtarmak için\nsiz de bunun bir parçası olabilirsiniz."


def test_a_text_that_fits_one_row_stays_on_it_where_a_break_would_tear_it() -> None:
    reference = [Cue(0.0, 3.0, "You can turn\noff the TV.")]
    line = Cue(0.0, 3.0, "Televizyonu kapatabilirsin.")
    assert "\n" in by_timing([line], reference).cues()[0].text
    assert cut([line], reference) == [line]


def test_the_pairs_by_meaning_still_place_a_line_cut_by_phrases() -> None:
    lines, reference = list(_SAID), list(_ASIDE)
    paired = by_timing(lines, reference, embed=meant, phrases=holds).cues()
    assert [cue.text for cue in paired] == [
        "Sen w1 olmalısın.",
        "Hakkında w2 çok şey duydum.",
        "Hiç w3 saygı duymuyorsun.",
    ]


def test_a_subtitle_without_punctuation_is_read_in_pieces_and_loses_no_word() -> None:
    longest = 0

    def told(sentence: Sequence[str]) -> list[float]:
        nonlocal longest
        longest = max(longest, len(sentence))
        return holds(sentence)

    reference = [Cue(2.0 * n, 2.0 * n + 1.9, f"line {n} goes on") for n in range(200)]
    lines = [Cue(4.0 * n, 4.0 * n + 3.9, "sana bir şey söylemem gerek ama") for n in range(100)]
    layout = by_timing(lines, reference, phrases=told)
    assert words(layout.cues()) == words(lines)
    assert len(layout.held) == len(layout.words)
    assert longest < 40


def test_random_turkish_lines_keep_every_word_once_and_in_order() -> None:
    some = random.Random(7)
    said = [
        "gidelim.",
        "burdan,",
        "ve",
        "ama",
        "-",
        "-Evet?",
        "♪",
        "ne...",
        "...mi?",
        "{\\i1}adam{\\i0}",
        "gördüğünde",
        "öldürdüğü",
        "için",
        "bir",
        "mı?",
        "5-6",
    ]
    heard = [
        "let's",
        "get",
        "out",
        "of",
        "here.",
        "No...",
        "...wait,",
        "-",
        "-Yes?",
        "♪",
        "hmm",
        "mhm",
        "[laughs]",
        "man!",
    ]
    for _ in range(200):
        reference, lines, at = [], [], 0.0
        for _ in range(some.randint(1, 8)):
            end = at + some.uniform(0.3, 4.0)
            reference.append(Cue(at, end, " ".join(some.choices(heard, k=some.randint(1, 8)))))
            at = end + some.choice([0.0, 0.1, 2.0])
        start = some.uniform(0.0, 2.0)
        while start < at:
            end = start + some.uniform(0.5, 6.0)
            lines.append(Cue(start, end, " ".join(some.choices(said, k=some.randint(1, 12)))))
            start = end
        voice = bytes(some.choices([0, 1], k=round(at / FRAME) + 9))
        for result in (cut(lines, reference), by_timing(lines, reference, phrases=holds).cues(voice)):
            assert words(result) == words(lines)
            assert all(cue.end > cue.start for cue in result)
