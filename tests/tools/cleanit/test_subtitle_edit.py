"""Rules read from small hand-made files in the shapes Subtitle Edit writes."""

from __future__ import annotations

import json

import pytest

from showrunner.core.language import Language
from showrunner.tools.cleanit import (
    NotSubtitleEditError,
    RuleKind,
    clean_text,
    language_of,
    read_file,
)
from showrunner.tools.cleanit.engine import compile_sets

MULTIPLE = r"""<?xml version="1.0" encoding="utf-8"?>
<Settings>
  <Tools><Other>1</Other></Tools>
  <MultipleSearchAndReplaceGroups>
    <Group>
      <Name>My fixes</Name>
      <Enabled>true</Enabled>
      <Rule>
        <Enabled>true</Enabled>
        <FindWhat>colour</FindWhat>
        <ReplaceWith>color</ReplaceWith>
        <SearchType>Normal</SearchType>
        <Description>US spelling</Description>
      </Rule>
      <Rule>
        <Enabled>false</Enabled>
        <FindWhat>Cat</FindWhat>
        <ReplaceWith>Dog</ReplaceWith>
        <SearchType>CaseSensitive</SearchType>
        <WholeWord>true</WholeWord>
      </Rule>
      <Rule>
        <Enabled>true</Enabled>
        <FindWhat>(?&lt;first&gt;\w+)-(?&lt;second&gt;\w+)</FindWhat>
        <ReplaceWith>${second} $1 $$</ReplaceWith>
        <SearchType>RegularExpression</SearchType>
      </Rule>
      <Rule>
        <Enabled>true</Enabled>
        <FindWhat>\p{L}+</FindWhat>
        <ReplaceWith>x</ReplaceWith>
        <SearchType>RegularExpression</SearchType>
      </Rule>
      <Rule><Enabled>true</Enabled><FindWhat>a</FindWhat><ReplaceWith>b</ReplaceWith><SearchType>Fuzzy</SearchType></Rule>
      <Rule><Enabled>true</Enabled><FindWhat></FindWhat></Rule>
    </Group>
    <Group><Name>Off</Name><Enabled>false</Enabled>
      <Rule><FindWhat>x</FindWhat><ReplaceWith>y</ReplaceWith></Rule>
    </Group>
  </MultipleSearchAndReplaceGroups>
</Settings>
"""
OCR = """<?xml version="1.0" encoding="utf-8"?>
<OCRFixReplaceList>
  <WholeWords><Word from="l'm" to="I'm" /><Word from="" to="x" /></WholeWords>
  <PartialWordsAlways><WordPart from="¤" to="o" /></PartialWordsAlways>
  <PartialWords><WordPart from="IVI" to="M" /></PartialWords>
  <WholeLines><Line from="H ey." to="Hey." /></WholeLines>
  <PartialLinesAlways><LinePart from="forbest" to="for best" /></PartialLinesAlways>
  <PartialLines><LinePart from=" /be " to=" I be " /></PartialLines>
  <BeginLines><Beginning from="lgot" to="I got" /></BeginLines>
  <EndLines><Ending from=", sin" to=", sir." /></EndLines>
  <RegularExpressions><RegEx find="([a-z]) Won't " replaceWith="$1 won't " /></RegularExpressions>
  <RegularExpressionsIfSpelledCorrectly>
    <RegEx find="a" replaceWith="b" spellCheck="$1" />
  </RegularExpressionsIfSpelledCorrectly>
</OCRFixReplaceList>
"""
ENGLISH = Language("eng")


def clean(rule_set, text: str) -> str | None:
    return clean_text(text, compile_sets([rule_set], ENGLISH))[0]


def test_a_group_becomes_a_set_and_what_cannot_be_carried_over_is_listed() -> None:
    imported = read_file(MULTIPLE.encode())
    names = [s.name for s in imported.sets]
    assert names == ["My-fixes", "Off"]  # a name an own set has is kept: the import joins that set
    assert [r.paused for r in imported.sets[1].rules] == [True]  # a group that is off pauses its rules
    rules = imported.sets[0].rules
    assert [r.name for r in rules] == ["US spelling", "Cat", r"(?<first>\w+)-(?<second>\w+)"]
    assert [r.paused for r in rules] == [False, True, False]
    assert {(s.where, s.reason) for s in imported.skipped} >= {
        ("My fixes", "dotnet-regex"),
        ("My fixes", "unknown-type"),
        ("My fixes", "empty"),
    }
    assert len(imported.skipped) == 3


def test_the_imported_rules_do_what_subtitle_edit_would() -> None:
    imported = read_file(MULTIPLE.encode())
    rule_set = imported.sets[0]
    assert clean(rule_set, "A COLOUR test") == "A color test"  # Normal ignores case
    assert rule_set.rules[0].kind is RuleKind.TEXT
    assert clean(rule_set, "hello-world") == "world hello $"  # $1, ${name} and $$


def test_an_older_list_without_groups_is_one_group() -> None:
    text = (
        "<Settings><MultipleSearchAndReplaceList><MultipleSearchAndReplaceItem><Enabled>True</Enabled>"
        r"<FindWhat>a\nb</FindWhat><ReplaceWith>c\d</ReplaceWith><SearchType>CaseSensitive</SearchType>"
        "</MultipleSearchAndReplaceItem></MultipleSearchAndReplaceList></Settings>"
    )
    (rule_set,) = read_file(text.encode()).sets
    assert rule_set.name == "Subtitle-Edit-1"
    assert clean(rule_set, "x a\nb y") == r"x c\d y"  # a backslash in the replacement is literal


def test_ocr_lists_become_rules_for_the_language_of_the_file() -> None:
    imported = read_file(OCR.encode(), language="en")
    assert imported.sets == ()
    assert {r.languages for r in imported.ocr} == {("en",)}
    assert {s.reason for s in imported.skipped} == {"spelling"}
    assert len(imported.skipped) == 3  # PartialWords, PartialLines, the spelled-correctly expressions
    book = {r.name.split(":")[0]: r for r in imported.ocr}
    assert set(book) == {
        "WholeWords",
        "PartialWordsAlways",
        "WholeLines",
        "PartialLinesAlways",
        "BeginLines",
        "EndLines",
        "RegularExpressions",
    }
    from showrunner.tools.cleanit import RuleSet  # the rules run together, as the OCR fixes do

    fixes = RuleSet("ocr-fixes", imported.ocr)
    assert clean(fixes, "l'm here") == "I'm here"
    assert clean(fixes, "l'mhere") == "l'mhere"  # whole words only
    assert clean(fixes, "H ey.") == "Hey."
    assert clean(fixes, "lgot it") == "I got it"
    assert clean(fixes, "yes, sin") == "yes, sir."
    assert clean(fixes, "a Won't ") == "a won't"


def test_a_file_that_is_not_subtitle_edits_is_refused() -> None:
    for text in ("<Settings/>", "not xml", "<a><b/></a>"):
        with pytest.raises(NotSubtitleEditError):
            read_file(text.encode())


def test_the_language_comes_from_the_file_name() -> None:
    assert language_of("eng_OCRFixReplaceList.xml") == "en"
    assert language_of("por_OCRFixReplaceList_User.xml") == "pt"
    assert language_of("Settings.xml") == ""


# The three shapes Subtitle Edit's newer Multiple replace writes, with the same four rules.
NEWER_XML = r"""<?xml version="1.0" encoding="utf-8"?>
<MultipleSearchAndReplaceGroups>
  <Group>
    <Name>Demo</Name>
    <IsActive>true</IsActive>
    <Rules>
      <Rule><Active>true</Active><FindWhat>colour</FindWhat><ReplaceWith>color</ReplaceWith><SearchType>Normal</SearchType></Rule>
      <Rule><Active>true</Active><FindWhat>\bteh\b</FindWhat><ReplaceWith>the</ReplaceWith><SearchType>RegularExpression</SearchType></Rule>
      <Rule><Active>true</Active><FindWhat>HELLO</FindWhat><ReplaceWith>Hi</ReplaceWith><SearchType>CaseSensitive</SearchType></Rule>
      <Rule><Active>false</Active><FindWhat>sky</FindWhat><ReplaceWith>SKY</ReplaceWith><SearchType>Normal</SearchType></Rule>
    </Rules>
  </Group>
</MultipleSearchAndReplaceGroups>
"""
CSV = (
    "Category,Find,ReplaceWith,Description,Active,Type\r\n"
    "Demo,colour,color,,true,CaseInsensitive\r\n"
    'Demo,"\\bteh\\b",the,,true,RegularExpression\r\n'
    "Demo,HELLO,Hi,,true,CaseSensitive\r\n"
    "Demo,sky,SKY,,false,CaseInsensitive\r\n"
)
TEMPLATE = r"""{
  "categories": [
    { "name": "Demo", "rules": [
      { "find": "colour", "replaceWith": "color", "description": "", "isActive": true, "type": "CaseInsensitive" },
      { "find": "\\bteh\\b", "replaceWith": "the", "description": "", "isActive": true, "type": "RegularExpression" },
      { "find": "HELLO", "replaceWith": "Hi", "description": "", "isActive": true, "type": "CaseSensitive" },
      { "find": "sky", "replaceWith": "SKY", "description": "", "isActive": false, "type": "CaseInsensitive" }
    ]}
  ]
}
"""


@pytest.mark.parametrize(
    ("content", "file"),
    [
        (NEWER_XML, "rules.xml"),
        (CSV, "rules.csv"),
        (TEMPLATE, "rules.template"),
        (CSV, ""),  # the header tells a CSV
        (TEMPLATE, ""),  # the brace tells JSON
    ],
)
def test_the_newer_exports_make_the_same_set(content: str, file: str) -> None:
    (rule_set,) = read_file(("﻿" + content).encode("utf-8"), file=file).sets
    assert rule_set.name == "Demo"
    assert [r.paused for r in rule_set.rules] == [False, False, False, True]
    assert clean(rule_set, "A COLOUR teh sky HELLO hello") == "A color the sky Hi hello"


def test_a_csv_row_keeps_its_quotes_whole_words_and_categories() -> None:
    text = (
        "Category,Find,ReplaceWith,Description,Active,Type,WholeWord\n"
        'Names,cat,"dog, big",Pets,true,CaseInsensitive,true\n'
        ",x,y,,true,CaseSensitive,false\n"
    )
    names, default = read_file(text.encode(), file="r.csv").sets
    assert (names.name, default.name) == ("Names", "Default")  # a row without a category goes to Default
    assert names.rules[0].name == "Pets"
    assert clean(names, "Cat catalog") == "dog, big catalog"  # whole word only, any case


def test_a_text_file_that_is_no_export_is_refused() -> None:
    for content, file in (("just some text", ""), ("a,b\n", ""), ('{"other": 1}', ""), ("", "r.csv"), ("{", "")):
        with pytest.raises(NotSubtitleEditError):
            read_file(content.encode(), file=file)


def test_regular_expressions_and_line_rules_work_on_each_line_of_a_cue() -> None:
    ocr = r"""<OCRFixReplaceList>
  <WholeLines><Line from="H ey." to="Hey." /></WholeLines>
  <BeginLines><Beginning from="lgot" to="I got" /></BeginLines>
  <EndLines><Ending from=", sin" to=", sir." /></EndLines>
</OCRFixReplaceList>"""
    from showrunner.tools.cleanit import RuleSet

    fixes = RuleSet("ocr-fixes", read_file(ocr.encode(), language="en").ocr)
    assert clean(fixes, "Who?\nH ey.") == "Who?\nHey."
    assert clean(fixes, "- Run.\nlgot it") == "- Run.\nI got it"
    assert clean(fixes, "yes, sin\nGo.") == "yes, sir.\nGo."
    assert clean(fixes, "Say H ey. now") == "Say H ey. now"  # a whole line, not a part of one
    rule = {"find": "^- ", "replaceWith": "", "isActive": True, "type": "RegularExpression"}
    (dashes,) = read_file(json.dumps({"categories": [{"name": "D", "rules": [rule]}]}).encode()).sets
    assert clean(dashes, "- One.\n- Two.") == "One.\nTwo."


def test_older_settings_and_a_template_that_holds_xml_are_read() -> None:
    settings = (
        "<Settings><MultipleSearchAndReplaceGroups><MultipleSearchAndReplaceGroup><Name>Fix</Name>"
        "<Enabled>true</Enabled><Rules><MultipleSearchAndReplaceSetting><Enabled>true</Enabled>"
        "<FindWhat>teh</FindWhat><ReplaceWith>the</ReplaceWith><SearchType>Normal</SearchType>"
        "</MultipleSearchAndReplaceSetting></Rules></MultipleSearchAndReplaceGroup>"
        "</MultipleSearchAndReplaceGroups></Settings>"
    )
    for file in ("Settings.xml", "saved.template"):
        (rule_set,) = read_file(settings.encode(), file=file).sets
        assert clean(rule_set, "teh end") == "the end"
