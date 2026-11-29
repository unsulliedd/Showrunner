"""What the rule editor asks of the rules: where a rule matches, an import merged into a set, and examples written."""

from __future__ import annotations

from showrunner.tools.cleanit import Example, RuleDef, RuleKind, RuleSet, dump_set, matcher, parse_file


def test_the_matches_of_a_rule_are_found_in_the_text_the_rules_see() -> None:
    rule = RuleDef("r", ("a+", "ab", "x*"), flags=("ignorecase",))
    shown, spans = matcher(rule)("{\\i1}Aab{\\i0} cab")
    assert shown == "<i>Aab</i> cab"  # italics as the rules see them
    assert spans == [(3, 6), (12, 14)]  # overlapping matches joined, empty ones left out


def test_an_import_takes_the_place_of_rules_of_the_same_names_and_adds_the_rest() -> None:
    own = RuleSet(
        "mine",
        (
            RuleDef("keep", ("k",), priority=3),
            RuleDef("fix", ("old",), priority=2),
            RuleDef("last", ("l",), priority=1),
        ),
    )
    merged, replaced = own.merged([RuleDef("fix", ("new",)), RuleDef("added", ("a",))])
    assert replaced == 1
    assert [(r.name, r.patterns, r.priority) for r in merged.rules] == [
        ("keep", ("k",), 3),
        ("fix", ("new",), 2),  # in the place the old one ran in
        ("last", ("l",), 1),
        ("added", ("a",), 0),
    ]


def test_examples_are_written_once_they_have_text_and_tags_from_the_picker_read_back() -> None:
    rules = (
        RuleDef(
            "swap",
            ("cat",),
            RuleKind.TEXT,
            replacement="dog",
            languages=("tr", "pt-BR", "sr-Latn", "fil"),
            examples=(Example("a cat", "a dog"), Example("  ", "x")),
        ),
        RuleDef("ads", ("ad",), RuleKind.TEXT, examples=(Example("an ad", "left"),)),
    )
    text = dump_set(RuleSet("mine", rules))
    read = parse_file(text).rules
    assert read[0].examples == (Example("a cat", "a dog"),)  # the blank one waits for its text
    assert read[0].languages == ("tr", "pt-BR", "sr-Latn", "fil")
    assert read[1].examples == (Example("an ad", None),)  # a drop rule leaves nothing after
