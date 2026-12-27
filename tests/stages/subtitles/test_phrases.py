# ruff: noqa: RUF001 (Turkish letters are the point of this data)
"""How tightly the words of a Turkish sentence hold together, by the morphemes zeyrek 1.1.0 gave these sentences and by
word lists alone."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from showrunner.stages.subtitles.phrases import holds

MORPHEMES = {
    "Kardeşimin dün gece öldürdüğü adamı bulmak zorundayız.": [
        "Noun A3sg P1sg Gen",
        "Noun A3sg",
        "Noun A3sg",
        "Verb PastPart Adj P3sg",
        "Noun A3sg Acc",
        "Verb Inf1 Noun A3sg",
        "Noun A3sg P3sg Loc Zero Verb Pres A1pl",
    ],
    "Eğer yarına kadar parayı getirmezsen karını bir daha göremezsin.": [
        "Conj",
        "Noun A3sg Dat",
        "Postp",
        "Noun A3sg Acc",
        "Verb Neg Aor Cond A2sg",
        "Noun A3sg P2sg Acc",
        "Det",
        "Noun A3sg",
        "Verb Unable Aor A2sg",
    ],
    "Bu mektubu okuduğunda ben çoktan gitmiş olacağım.": [
        "Det",
        "Noun A3sg Acc",
        "Verb PastPart Noun A3sg P3sg Loc",
        "Pron A1sg",
        "Adj Zero Noun A3sg Abl",
        "Verb Narr A3sg",
        "Verb Fut A1sg",
    ],
}


def recorded(words: Sequence[str]) -> list[tuple[str, ...]]:
    return [tuple(found.split()) for found in MORPHEMES[" ".join(words)]]


def loosest(sentence: str, analysed: bool) -> str:
    """The sentence cut once, at its best place."""
    words = sentence.split()
    tight = holds(words, recorded if analysed else None)
    at = min(range(1, len(words)), key=tight.__getitem__)
    return f"{' '.join(words[:at])} | {' '.join(words[at:])}"


@pytest.mark.parametrize("analysed", [True, False])
@pytest.mark.parametrize(
    "cut",
    [
        "Eğer yarına kadar | parayı getirmezsen karını bir daha göremezsin.",
        "Bu mektubu okuduğunda | ben çoktan gitmiş olacağım.",
    ],
)
def test_the_best_cut_lies_after_a_clause_or_a_postposition(cut: str, analysed: bool) -> None:
    assert loosest(cut.replace(" | ", " "), analysed) == cut


def test_a_clause_that_describes_a_noun_holds_back_to_its_subject() -> None:
    words = ["Kardeşimin", "dün", "gece", "öldürdüğü", "adamı", "bulmak", "zorundayız."]
    tight = holds(words, recorded)
    assert tight == [0.0, 0.75, 0.75, 0.75, 0.95, 0.5, 0.9]
    # The lists know the participle and the closing word, not how far the clause reaches back.
    assert holds(words) == [0.0, 0.5, 0.45, 0.45, 0.95, 0.45, 0.9]


@pytest.mark.parametrize(
    ("sentence", "at", "least", "most"),
    [
        ("Seni aradım, telefonun kapalıydı.", 2, 0.0, 0.1),  # after a comma
        ("Seni aradım ama telefonun kapalıydı.", 2, 0.0, 0.05),  # before a conjunction
        ("Seni aradım ama telefonun kapalıydı.", 3, 1.0, 1.0),  # never after it
        ("Sen de gelecek misin yarın?", 1, 1.0, 1.0),  # "de" belongs to the word before it
        ("Sen de gelecek misin yarın?", 3, 1.0, 1.0),  # and so does the question
        ("Onu bir adam gördü.", 2, 1.0, 1.0),  # "bir adam"
        ("Senin için buraya geldim.", 1, 1.0, 1.0),  # "senin için"
        ("Neden bu kadar para istiyorsun?", 3, 0.9, 1.0),  # "bu kadar para"
        ("Oğlum bugün okula gitti.", 3, 0.85, 1.0),  # the verb left alone
        ("IŞIKLARI söndürünce UYUDU.", 1, 0.45, 0.5),  # capitals read by Turkish rules
    ],
)
def test_what_the_words_themselves_tell(sentence: str, at: int, least: float, most: float) -> None:
    assert least <= holds(sentence.split())[at] <= most


def test_a_sentence_that_could_not_be_analysed_goes_by_the_lists() -> None:
    words = ["Bu", "mektubu", "okuduğunda", "ben", "çoktan", "gitmiş", "olacağım."]
    assert holds(words, lambda given: None) == holds(words)


@pytest.mark.parametrize("words", [[], ["Evet."], ["-", "♪"], ["5-6", "...", "1.000"]])
def test_any_words_get_one_value_each(words: list[str]) -> None:
    assert len(holds(words)) == len(holds(words, lambda given: [()] * len(given))) == len(words)
