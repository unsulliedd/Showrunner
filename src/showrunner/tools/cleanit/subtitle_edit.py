"""Rules read from Subtitle Edit's files, as cleanit rules.

Three kinds of file hold the rules a person has built up there:

- Multiple replace as XML: groups of rules, in the user's `Settings.xml` (`<MultipleSearchAndReplaceGroups>` with a
  `<Group>` or `<MultipleSearchAndReplaceGroup>` per group: `<Name>`, `<Enabled>` or `<IsActive>`, and its rules,
  directly or inside `<Rules>`, as `<Rule>` or `<MultipleSearchAndReplaceSetting>` with `<Enabled>` or `<Active>`,
  `<FindWhat>`, `<ReplaceWith>`, `<SearchType>`, `<Description>` and `<WholeWord>`) or a file exported from the dialog
  with the same elements; the older single list of `<MultipleSearchAndReplaceItem>` is read as one group.
- Multiple replace as the newer exports: a `.template` (JSON: `categories`, each with a `name` and `rules` of `find`,
  `replaceWith`, `description`, `isActive`, `type` and `wholeWord`) or a CSV with the columns `Category`, `Find`,
  `ReplaceWith`, `Description`, `Active`, `Type` and an optional `WholeWord`, a category per group.
- OCR fix lists, `<language>_OCRFixReplaceList.xml` in its Dictionaries folder: sections of `from`/`to` pairs.

Each group becomes an own set, and the OCR pairs become rules for the user's additions to the OCR fixes. What cannot be
carried over (rules that work only with Subtitle Edit's spelling dictionaries, regular expressions in the .NET dialect
that Python does not read) is listed with its reason. Subtitle Edit runs regular expressions with `^` and `$` at every
line of a subtitle, and an OCR fix for whole lines, line starts or line ends on each line; so do the rules made here.
"""

from __future__ import annotations

import codecs
import csv
import io
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePath
from typing import Any
from xml.etree import ElementTree

from showrunner.core.language import Language
from showrunner.tools.cleanit.book import valid_name
from showrunner.tools.cleanit.engine import check_rule
from showrunner.tools.cleanit.files import NAME_PATTERN
from showrunner.tools.cleanit.model import Match, RuleDef, RuleKind, RuleSet

_ELEMENTS = {"MultipleSearchAndReplaceGroups", "MultipleSearchAndReplaceList"}
_RULES = {"Rule", "MultipleSearchAndReplaceItem", "MultipleSearchAndReplaceSetting"}
_GROUP_NAME = re.compile(r"[^\w-]+")
_DOTNET_NAME = re.compile(r"\(\?<([A-Za-z_]\w*)>")
_DOTNET_BACKREF = re.compile(r"\\k<([A-Za-z_]\w*)>")
_TEMPLATE = re.compile(r"\$(\$|\d+|\{(\w+)\})")
_NAME_LENGTH = 70
_LINES = ("multiline",)  # `^` and `$` at every line of a cue, not only at its start and end
_REGEX = "regularexpression"
# Subtitle Edit's search types by their folded names: the newer exports say CaseInsensitive for Normal.
_LITERAL = {"normal": ("ignorecase",), "caseinsensitive": ("ignorecase",), "casesensitive": ()}
_CSV_COLUMNS = ("category", "find", "replacewith", "description", "active", "type", "wholeword")
_TRUE = {"true", "1", "yes"}


@dataclass(frozen=True, slots=True)
class Skipped:
    """Something in a file that was not carried over."""

    where: str  # the group or section it was in
    text: str  # the pattern or word, as the file has it
    reason: str  # `dotnet-regex`, `spelling`, `empty`, `unknown-type`


@dataclass(frozen=True, slots=True)
class Imported:
    sets: tuple[RuleSet, ...] = ()  # one per group of a Multiple replace file
    ocr: tuple[RuleDef, ...] = ()  # to join the user's additions to the OCR fixes
    skipped: tuple[Skipped, ...] = ()

    @property
    def rules(self) -> int:
        return sum(len(s.rules) for s in self.sets) + len(self.ocr)


@dataclass(frozen=True, slots=True)
class _Raw:
    """One Multiple replace rule, as any of the files has it."""

    find: str
    replace: str
    kind: str  # Subtitle Edit's search type
    description: str = ""
    whole_word: bool = False
    enabled: bool = True


type _Group = tuple[str, bool, list[_Raw]]  # the title, whether the group is on, its rules


class NotSubtitleEditError(ValueError):
    """The file is no Multiple replace or OCR fix file of Subtitle Edit."""


def read_file(content: bytes, language: str = "", file: str = "") -> Imported:
    """The rules of a Subtitle Edit file: Multiple replace groups, or an OCR fix list (then `language`, an IETF tag
    from the file's name, is the language of its rules). `file` is the file's name, whose extension tells a
    `.template` or a CSV; without one the content decides. A group keeps its own name even when an own set has it, so
    that the import can take the place of that set's rules of the same names."""
    suffix = PurePath(file).suffix.casefold()
    # Subtitle Edit offers `.template` and `.xml` together, so a file that starts as XML is XML whatever its name.
    if not content.removeprefix(codecs.BOM_UTF8).lstrip().startswith(b"<"):
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise NotSubtitleEditError(str(error)) from error
        if suffix in (".template", ".json") or (suffix != ".csv" and text.lstrip().startswith("{")):
            return _groups(_json(text))
        return _groups(_csv(text, named=suffix == ".csv"))
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError as error:
        raise NotSubtitleEditError(str(error)) from error
    if root.tag == "OCRFixReplaceList":
        return _ocr(root, language)
    holders = [e for e in root.iter() if e.tag in _ELEMENTS]
    if not holders:
        raise NotSubtitleEditError("no rules")
    return _groups(_xml(holders[0]))


def language_of(file_name: str) -> str:
    """`en` for `eng_OCRFixReplaceList.xml`: the language an OCR fix list's name gives, or an empty string."""
    language = Language.parse(file_name.split("_")[0]) if "_" in file_name else None
    return language.ietf if language is not None else ""


def _xml(holder: ElementTree.Element) -> list[_Group]:
    groups = holder.findall("Group") + holder.findall("MultipleSearchAndReplaceGroup")
    if not groups:  # the older list of items without groups
        groups = [holder]
    found: list[_Group] = []
    for index, group in enumerate(groups, 1):
        items = [e for e in group.iter() if e.tag in _RULES]
        rules = [
            _Raw(
                _raw(item, "FindWhat"),
                _raw(item, "ReplaceWith"),
                _text(item, "SearchType") or "Normal",
                _text(item, "Description"),
                _text(item, "WholeWord").casefold() == "true",
                _enabled(item),
            )
            for item in items
        ]
        found.append((_text(group, "Name") or f"Subtitle Edit {index}", _enabled(group), rules))
    return found


def _json(text: str) -> list[_Group]:
    """The categories of a `.template`. Subtitle Edit reads its keys in any case, and so does this."""
    try:
        data = _folded(json.loads(text))
    except json.JSONDecodeError as error:
        raise NotSubtitleEditError(str(error)) from error
    categories = data.get("categories") if isinstance(data, dict) else None
    if not isinstance(categories, list):
        raise NotSubtitleEditError("no categories")
    found: list[_Group] = []
    for index, category in enumerate((c for c in categories if isinstance(c, dict)), 1):
        rules = [
            _Raw(
                str(rule.get("find") or ""),
                str(rule.get("replacewith") or ""),
                str(rule.get("type") or "Normal"),
                str(rule.get("description") or "").strip(),
                rule.get("wholeword") is True,
                rule.get("isactive") is True,
            )
            for rule in category.get("rules") or []
            if isinstance(rule, dict)
        ]
        found.append((str(category.get("name") or "").strip() or f"Subtitle Edit {index}", True, rules))
    return found


def _folded(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k).casefold(): _folded(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_folded(v) for v in value]
    return value


def _csv(text: str, *, named: bool) -> list[_Group]:
    """The rows of a CSV export, a group per category in the order first seen. A file not named `.csv` must start with
    Subtitle Edit's header, so that no other text file is taken for rules."""
    rows = list(csv.reader(io.StringIO(text, newline="")))
    header = [cell.strip().casefold() for cell in rows[0]] if rows else []
    has_header = "find" in header
    if not has_header and not named:
        raise NotSubtitleEditError("no rules")
    if has_header:
        columns = {name: header.index(name) if name in header else -1 for name in _CSV_COLUMNS}
        # Subtitle Edit's own places for a header that leaves a column out; WholeWord is newer and may be missing.
        columns.update({n: at for at, n in enumerate(_CSV_COLUMNS[:6]) if columns[n] < 0})
    else:
        columns = {name: at for at, name in enumerate(_CSV_COLUMNS)}

    def cell(row: Sequence[str], name: str) -> str:
        at = columns[name]
        return row[at] if 0 <= at < len(row) else ""

    groups: dict[str, list[_Raw]] = {}
    for row in rows[1:] if has_header else rows:
        if not any(row) or not cell(row, "find"):
            continue
        groups.setdefault(cell(row, "category").strip() or "Default", []).append(
            _Raw(
                cell(row, "find"),
                cell(row, "replacewith"),
                cell(row, "type").strip() or "Normal",
                cell(row, "description").strip(),
                cell(row, "wholeword").strip().casefold() in _TRUE,
                cell(row, "active").strip().casefold() in _TRUE,
            )
        )
    if not groups:
        raise NotSubtitleEditError("no rules")
    return [(title, True, rules) for title, rules in groups.items()]


def _groups(groups: list[_Group]) -> Imported:
    sets: list[RuleSet] = []
    skipped: list[Skipped] = []
    taken: set[str] = set()
    for title, group_on, raws in groups:
        rules: list[RuleDef] = []
        for raw in raws:
            rule, problem = _rule(raw, title, {r.name for r in rules}, not group_on)
            if rule is not None:
                rules.append(rule)
            elif problem is not None:
                skipped.append(problem)
        if rules:
            name = _free_name(title, taken)
            taken.add(name)
            sets.append(RuleSet(name, tuple(rules)))
    return Imported(tuple(sets), (), tuple(skipped))


def _rule(raw: _Raw, group: str, names: set[str], group_off: bool) -> tuple[RuleDef | None, Skipped | None]:
    find, replace, kind = raw.find, raw.replace, raw.kind.casefold()
    if not find:
        return None, Skipped(group, "", "empty")
    if kind != _REGEX and kind not in _LITERAL:
        return None, Skipped(group, find, "unknown-type")
    paused = group_off or not raw.enabled
    name = _unique(raw.description or find, names)
    if kind == _REGEX:
        pattern, template = _python_regex(find), _python_template(replace)
        if pattern is None or template is None:
            return None, Skipped(group, find, "dotnet-regex")
        return _checked(RuleDef(name, (pattern,), replacement=template, flags=_LINES, paused=paused), group, find)
    flags = _LITERAL[kind]
    text = _literal(_newlines(replace))
    if raw.whole_word:
        # Text has no word edges in cleanit, so the word is a pattern with them.
        pattern = rf"(?<!\w){re.escape(_newlines(find))}(?!\w)"
        return _checked(RuleDef(name, (pattern,), flags=flags, replacement=text, paused=paused), group, find)
    return _checked(
        RuleDef(name, (_newlines(find),), RuleKind.TEXT, flags=flags, replacement=text, paused=paused), group, find
    )


def _checked(rule: RuleDef, group: str, find: str) -> tuple[RuleDef | None, Skipped | None]:
    return (rule, None) if not check_rule(rule) else (None, Skipped(group, find, "dotnet-regex"))


def _ocr(root: ElementTree.Element, language: str) -> Imported:
    # The sections that replace without asking the dictionary: whole words, parts of words and lines, line ends.
    rules: list[RuleDef] = []
    skipped: list[Skipped] = []
    names: set[str] = set()
    tags = (language,) if language else ()
    for section in root:
        for entry in section.findall("*"):
            find, replace = (
                entry.get("from") or entry.get("find") or "",
                entry.get("to") or entry.get("replaceWith") or "",
            )
            if section.tag in {"PartialWords", "PartialLines", "RegularExpressionsIfSpelledCorrectly"}:
                skipped.append(Skipped(section.tag, find, "spelling"))
                continue
            if not find:
                continue
            name = _unique(f"{section.tag}: {find}", names)
            rule = _ocr_rule(section.tag, name, find, replace, tags)
            if rule is None:
                skipped.append(
                    Skipped(
                        section.tag, find, "dotnet-regex" if section.tag == "RegularExpressions" else "unknown-type"
                    )
                )
            elif check_rule(rule):
                skipped.append(Skipped(section.tag, find, "dotnet-regex"))
            else:
                rules.append(rule)
    return Imported((), tuple(rules), tuple(skipped))


def _ocr_rule(section: str, name: str, find: str, replace: str, languages: tuple[str, ...]) -> RuleDef | None:
    text = _literal(replace)
    if section == "WholeWords":
        return RuleDef(name, (rf"(?<!\w){re.escape(find)}(?!\w)",), replacement=text, languages=languages)
    if section == "RegularExpressions":
        pattern, template = _python_regex(find), _python_template(replace)
        if pattern is None or template is None:
            return None
        return RuleDef(name, (pattern,), replacement=template, languages=languages)
    kinds = {
        "PartialWordsAlways": Match.CONTAINS,
        "PartialLinesAlways": Match.CONTAINS,
        "WholeLines": Match.EXACT,
        "BeginLines": Match.STARTSWITH,
        "EndLines": Match.ENDSWITH,
    }
    if section not in kinds:
        return None
    flags = _LINES if kinds[section] is not Match.CONTAINS else ()
    return RuleDef(name, (find,), RuleKind.TEXT, kinds[section], text, languages, flags=flags)


def _python_regex(pattern: str) -> str | None:
    """A .NET regular expression as Python's, for the parts that differ in spelling; None when it still does not
    compile there (constructs only .NET has)."""
    converted = _DOTNET_BACKREF.sub(r"(?P=\1)", _DOTNET_NAME.sub(r"(?P<\1>", pattern)).replace(r"\z", r"\Z")
    return converted if not check_rule(RuleDef("check", (converted,))) else None


def _python_template(replacement: str) -> str | None:
    """A .NET replacement (`$1`, `${name}`, `$$`) as Python's (`\\g<1>`, `\\g<name>`, `$`)."""

    def group(match: re.Match[str]) -> str:
        token = match.group(1)
        return "$" if token == "$" else rf"\g<{match.group(2) or token}>"

    return _TEMPLATE.sub(group, _newlines(replacement).replace("\\", "\\\\"))


def _literal(text: str) -> str:
    """Text as a replacement that is taken literally: cleanit reads backslashes in it."""
    return text.replace("\\", "\\\\")


def _newlines(text: str) -> str:
    return text.replace("\\r\\n", "\n").replace("\\n", "\n")


def _free_name(title: str, taken: set[str]) -> str:
    """A set name for a group: its title as a file name can hold it, numbered when it is a built-in set's or another
    group of the file has it."""
    base = _GROUP_NAME.sub("-", title).strip("-")[:30] or "subtitle-edit"
    name, number = base, 1
    folded = {existing.casefold() for existing in taken}
    while valid_name(name) or name.casefold() in folded or not NAME_PATTERN.fullmatch(name):
        number += 1
        name = f"{base}-{number}"
    return name


def _unique(text: str, names: set[str]) -> str:
    base = " ".join(text.split())[:_NAME_LENGTH] or "rule"
    name, number = base, 1
    while name in names:
        number += 1
        name = f"{base} ({number})"
    names.add(name)
    return name


def _raw(element: ElementTree.Element, tag: str) -> str:
    found = element.find(tag)
    return found.text or "" if found is not None else ""


def _text(element: ElementTree.Element, tag: str) -> str:
    return _raw(element, tag).strip()


def _enabled(element: ElementTree.Element) -> bool:
    """Whether an element is switched on: its `Enabled`, `Active` or `IsActive` child, on when it has none."""
    for name in ("Enabled", "Active", "IsActive"):
        value = element.find(name)
        if value is not None and value.text is not None:
            return value.text.strip().casefold() == "true"
    return True
