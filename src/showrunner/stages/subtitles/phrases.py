# ruff: noqa: RUF001, RUF003 (Turkish letters are the point of this data)
"""How tightly each word of a Turkish sentence holds to the word before it, so re-split cuts between phrases and not
inside one: 0 is a good place to cut, 1 one where a cut never reads right.

Turkish puts the verb last, and what belongs to a word before it: "burdan gidelim", "dün gece öldürdüğü adam". A cut
where the English line ends falls inside such a phrase more often than not. The holds come from the morphemes of the
words, by the word analysis `analyse` gives, or from word lists and endings alone where there is none.

The numbers were set on 18 invented sentences and checked on 74 others. Pure and offline.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from itertools import pairwise

# The morphemes of each word of a sentence, from its root on, by Zemberek's names (`Noun`, `Acc`, `PastPart`); empty
# for a word it does not know. None where the sentence could not be analysed.
type Analyse = Callable[[Sequence[str]], Sequence[tuple[str, ...]] | None]


def _set(words: str) -> frozenset[str]:
    return frozenset(words.split())


# Belong to the word before them.
_CLITICS = _set("de da ki mı mi mu mü değil bile ise")
_QUESTION = re.compile(r"m[ıiuü]y?[ıiuü]?(m|z|s[ıiuü]n([ıiuü]z)?|y[ıiuü][mz]|yd[ıiuü])?")
_POSTPOSITIONS = _set(
    "için gibi kadar önce sonra beri göre doğru karşı rağmen diye dolayı ile üzere dair itibaren başka dek değin "
    "tarafından hakkında yüzünden sayesinde üzerinde boyunca"
)
# A cut goes before one, never after it.
_CONJUNCTIONS = _set("ama fakat çünkü ve veya ya yoksa ancak oysa hem sadece yani")
# Belong to the word after them.
_DETERMINERS = _set(
    "bir bu şu o her hiç hiçbir bütün tüm bazı birkaç kaç hangi çok en daha pek böyle öyle tek iki üç dört beş on yüz "
    "bin ne kimin benim senin onun bizim sizin onların"
)
# Close the sentence of the word before them ("gitmem lazım", "söylemek istedim").
_CLOSERS = _set(
    "lazım gerek gerekiyor gerekir gerekli zorunda zorundayız zorundayım zorundasın şart var yok vardı yoktu istiyorum "
    "istemiyorum istiyorsun istedim"
)
# Endings, for the word lists. An adverbial clause ends on one of these ("gelince", "gördüğünde", "gidersen").
_CLAUSE_END = re.compile(
    r".+(ınca|ince|unca|ünce|ıp|ip|up|üp|arak|erek|ken|[dt][ıiuü]kç[ae]|m[ae]d[ae]n|"
    r"[dt][ıiuü](ğ[ıiuü]([mn][ıiuü]z|[mn])?|kları|kleri)n?d[ae]|s[ae](m|n|k|nız|niz|lar|ler)?)"
)
# A verb form that describes the noun after it ("öldürdüğü", "çalışan", "gidecek").
_PARTICIPLE = re.compile(r".{2,}([dt][ıiuü](ğ[ıiuü]([mn][ıiuü]z|[mn])?|kları|kleri)|[ae]c[ae](ğ[ıiuü][mn]?|k)|[ae]n)")
_GENITIVE = re.compile(r".*[ıiuü]n")
_POSSESSED = re.compile(r".*[ıiuü](n[ıiuü]|nda|nde|ndan|nden|na|ne)?")
_INFINITIVE = re.compile(r".*m[ae]k")

# The morphemes of the word analysis.
_CLASSES = _set("Noun Adj Adv Verb Det Pron Num Postp Conj Ques Interj")
_INFLECTED = _set("Noun Adj Adv Verb Pron Num")
_CASES = _set("Acc Dat Loc Abl")
_FINITE = _set("Past Narr Prog1 Prog2 Aor Fut Imp Opt Neces Pres")
_POSSESSIVE = _set("P1sg P2sg P3sg P1pl P2pl P3pl")
_ADVERBIAL = _set(
    "ByDoingSo AfterDoingSo When While WithoutHavingDoneSo AsLongAs SinceDoingSo WithoutBeingAbleToHaveDoneSo NotState "
    "Adamantly AsIf"
)

_CLOSED = (",", ";", ":")
_QUOTES = "\"'”’)"
_LOWER = str.maketrans({"I": "ı", "İ": "i"})
_EDGES = re.compile(r"^\W+|\W+$")
# Two words nothing is known of, by the lists and by the analysis.
_UNKNOWN, _PLAIN = 0.45, 0.4
_PHRASE_END = 0.15  # the most a word holds by where another phrase ends before it
_LONE_FIRST, _LONE_LAST = 0.5, 0.85  # a word left alone at the start, and at the end, where the verb is


def holds(words: Sequence[str], analyse: Analyse | None = None) -> list[float]:
    """How tightly each word of a Turkish sentence, given without markup, holds to the one before; 0 for the first."""
    if len(words) < 2:
        return [0.0] * len(words)
    low = [_plain(word) for word in words]
    found = analyse(words) if analyse is not None else None
    tight = _by_analysis(words, low, found) if found is not None else _by_lists(low)
    for at in range(1, len(words)):
        before, word = low[at - 1], low[at]
        if words[at - 1].rstrip(_QUOTES).endswith(_CLOSED):
            tight[at] = min(tight[at], 0.1)
        elif before in _CONJUNCTIONS:
            tight[at] = 1.0
        elif word in _CONJUNCTIONS and word != "sadece":
            tight[at] = min(tight[at], 0.05)
        if before == "kadar" and at > 1 and low[at - 2] in ("bu", "şu", "o", "ne"):  # "bu kadar para"
            tight[at] = max(tight[at], 0.9)
        if word in _CLITICS or word in _POSTPOSITIONS or _QUESTION.fullmatch(word):
            tight[at] = 1.0
    if low[0] not in _CONJUNCTIONS:
        tight[1] = max(tight[1], _LONE_FIRST)
    tight[-1] = max(tight[-1], _LONE_LAST)
    return tight


def _plain(word: str) -> str:
    """The word in small letters, by Turkish rules, without punctuation or what follows an apostrophe."""
    return re.split("['’]", _EDGES.sub("", word.translate(_LOWER).lower()))[0]


def _by_lists(low: Sequence[str]) -> list[float]:
    tight = [0.0]
    for before, word in pairwise(low):
        if before in _DETERMINERS:
            value = 1.0
        elif before in _POSTPOSITIONS or _CLAUSE_END.fullmatch(before):
            value = 0.1
        elif _PARTICIPLE.fullmatch(before):
            value = 0.95
        elif word in _CLOSERS:
            value = 0.9
        elif (_GENITIVE.fullmatch(before) and _POSSESSED.fullmatch(word)) or _INFINITIVE.fullmatch(before):
            value = 0.8
        else:
            value = _UNKNOWN
        tight.append(value)
    return tight


def _by_analysis(words: Sequence[str], low: Sequence[str], found: Sequence[tuple[str, ...]]) -> list[float]:
    tight = [0.0]
    for at in range(1, len(words)):
        value = _pair(low[at - 1], found[at - 1], found[at])
        tight.append(0.9 if low[at] in _CLOSERS and "Verb" in found[at - 1] else value)
    # A clause that describes a noun ("dün gece öldürdüğü adam"), or stands as one ("hastanın iyiye gittiğini"), holds
    # together back to its genitive subject, or else to the last place that ends another phrase.
    for at in range(1, len(words)):
        last = _class(found[at])
        describes = last == "Adj" and "Verb" in found[at]
        stands = last == "Noun" and {"PastPart", "FutPart", "Inf2"} & set(found[at]) and "Loc" not in _tail(found[at])
        if not (describes or stands):
            continue
        first, subject = at, None
        while first > 0 and tight[first] > _PHRASE_END and not words[first - 1].endswith(_CLOSED):
            first -= 1
            if "Gen" in _tail(found[first]):
                subject = first
        least = 0.75 if describes else 0.65 if subject is not None else 0.55
        for inside in range((first if subject is None else subject) + 1, at + 1):
            tight[inside] = max(tight[inside], least)
    return tight


def _pair(before: str, first: tuple[str, ...], second: tuple[str, ...]) -> float:
    """How tightly the word of `second` holds to the word `before`, of `first`, by their morphemes."""
    kind, after = _class(first), _class(second)
    ending, verb = _tail(first), "Verb" in second
    bare = not _CASES & ending and "Ins" not in ending
    if kind in ("Det", "Num"):
        return 1.0
    if kind == "Postp" or before in _POSTPOSITIONS:
        return 0.5 if after == "Verb" and _FINITE & set(second) else 0.1
    if (kind == "Adv" and "Verb" in first and _ADVERBIAL & set(first)) or "Cond" in first:
        return 0.1
    if {"PastPart", "FutPart"} & set(first) and "Loc" in ending:  # "gördüğünde"
        return 0.1
    if kind == "Adj":
        return 0.95 if "Verb" in first else 0.9
    if "Gen" in ending:
        return 0.8 if _POSSESSIVE & set(second) and not verb else 0.5
    if "Inf1" in first and not {"Abl", "Dat"} & ending:
        return 0.85
    if kind == "Noun" and verb and bare and not {"Gen", "P1sg", "P2sg", "P3sg"} & ending:  # "yardım etmek"
        return 0.75
    if kind == "Adv":
        return 0.75 if verb else 0.6
    if kind == "Noun" and after == "Noun" and bare and "P3sg" in second and not verb:  # "polis arabası"
        return 0.85
    if verb and _CASES & ending:
        return 0.5
    if kind == "Verb" and _FINITE & set(first):
        return 0.15
    return _PLAIN


def _class(morphemes: tuple[str, ...]) -> str:
    """What the word is in the end, after its last derivation; empty where it is not known."""
    return next((name for name in reversed(morphemes) if name in _CLASSES), "")


def _tail(morphemes: tuple[str, ...]) -> set[str]:
    """The morphemes from the word's last derivation on."""
    return set(morphemes[max((at for at, name in enumerate(morphemes) if name in _INFLECTED), default=0) :])
