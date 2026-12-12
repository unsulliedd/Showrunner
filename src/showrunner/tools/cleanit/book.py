"""The rule sets there are: cleanit's own, read only, and the user's, one YAML file each in a folder."""

from __future__ import annotations

import pkgutil
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path

from showrunner.core.language import Language
from showrunner.tools.cleanit.engine import (
    CleanitUnavailableError,
    CompiledRules,
    check_rule,
    cleanit_module,
    compile_sets,
)
from showrunner.tools.cleanit.files import (
    FILE_PREFIX,
    FILE_SUFFIX,
    NAME_PATTERN,
    ParsedFile,
    RulesFileError,
    parse_file,
    set_name_of,
)
from showrunner.tools.cleanit.model import Example, RuleDef, RuleSet

# Cleanit's sets in the order a person looks for them.
BUILTIN_ORDER = ("no-sdh", "no-lyrics", "no-spam", "no-style", "tidy", "ocr")
# The set picture subtitles read by OCR always get, and the user's own additions to it, which run with it.
OCR_SET = "ocr"
OCR_EXTRA = "ocr-fixes"
# The set that takes out sound descriptions, left off the reference the syncs see where a place keeps them.
SDH_SET = "no-sdh"
# The set that takes out sung lines, always left off the reference the syncs see: a subtitle often translates a song
# without marking it, and its lines need the sung cues to land on.
LYRICS_SET = "no-lyrics"
# A speaker's name as a hearing-impaired subtitle writes it: up to three capitalised words, such as "Mr. Parker".
# Cleanit's upper-case range stops at Latin-1, so the Turkish capitals are added.
_NAME = r"[[:upper:]ĞİŞ][^\W\d_]*(?:['\u2019-][^\W\d_]+)?\.?"
_LABEL = rf"(?:-\s*)?{_NAME}(?: {_NAME}){{0,2}}:\s"
# Rules the app adds to cleanit's OCR set. Tesseract's models have no music note, so it reads ♪ as one of these signs;
# alone at the start or end of a line, or right after a speaker's name, it is never a word.
OCR_ADDED = (
    RuleDef(
        "music-note",
        (r"^[f~£J](?= )", r"(?<= )[f~£J]$"),
        replacement="♪",
        flags=("multiline",),
        examples=(Example("f I'm going down to the river ~", "♪ I'm going down to the river ♪"),),
    ),
    RuleDef(
        "music-note-after-name",
        (rf"^(?P<x>{_LABEL})[f~£J!](?= )",),
        replacement=r"\g<x>♪",
        flags=("multiline",),
        examples=(Example("Boys: f There's a place", "Boys: ♪ There's a place"),),
    ),
)
# Rules the app adds to cleanit's hearing-impaired set. Cleanit's own takes a speaker's name in capitals only.
# shortcut: a capitalised word before a colon that is no name ("Listen: ...") loses it too; a rule of names would not.
NO_SDH_ADDED = (
    RuleDef(
        "replace-speaker-name-with-dash",
        (rf"^{_LABEL}\s*(?:-\s*)?(?P<y>\S.*)$",),
        replacement=r"- \g<y>",
        flags=("multiline",),
        examples=(
            Example("Mr. Parker: I am tired", "- I am tired"),
            Example("Bayan Demir: Oturun!", "- Oturun!"),
        ),
    ),
)
# Rules the app adds to cleanit's ads and credits set, whose credit rules cover English, German and Portuguese only.
# A Turkish credit word is also a common verb stem ("çeviriyorsun"), so only a line that opens with one and a colon is
# a credit. Python folds "i" and "İ" under ignorecase but not the dotless i and "I", hence the class.
SPAM_SET = "no-spam"
_TR_CREDIT = r"(?:çeviri|çeviren|çevirmen|tercüme|alt ?yaz[ıi](?:lar)?|senkron(?:izasyon)?|ripper|rip|encode)"  # noqa: RUF001
NO_SPAM_ADDED = (
    RuleDef(
        "drop-credits-tr",
        (rf"^(?:-\s*)?(?:(?:türkçe|ingilizce)\s+)?{_TR_CREDIT}(?:\s*(?:ve|&|/|,)\s*{_TR_CREDIT})*\s*:",),
        languages=("tr",),
        priority=1000,
        flags=("ignorecase", "multiline"),
        examples=(
            Example("Çeviri ve senkronizasyon: rumuz (@gmail.com)"),
            Example("Türkçe Altyazı: rumuz"),  # noqa: RUF001
            Example("ALTYAZI: rumuz"),
            Example("Ripper: rumuz"),
            Example("Bu şeyi yerde çeviriyorsun,", "Bu şeyi yerde çeviriyorsun,"),
            Example("Ripley: Kapıyı aç!", "Ripley: Kapıyı aç!"),  # noqa: RUF001
        ),
    ),
    # A subtitle tool's tag, "made using <tool>", which a translation carries over from the file it was made in.
    RuleDef(
        "drop-made-with-tr",
        (r"kullan[ıiIİ]larak\s+olu[şŞ]turul(?:mu[şŞ]tur|du)",),  # noqa: RUF001
        languages=("tr",),
        priority=1000,
        flags=("ignorecase",),
        examples=(
            Example("ESE 4 .0 .0 BETA Kullanılarak Oluşturulmuştur\nRipper: rumuz"),  # noqa: RUF001
            Example("SUBTITLE WORKSHOP KULLANILARAK OLUŞTURULDU"),
            Example("Bu ev taştan oluşturuldu.", "Bu ev taştan oluşturuldu."),
        ),
    ),
)
# The file that pauses built-in rules by name; it is no set of its own.
PAUSES = "pauses"
# Sets that are applied by the app itself, not chosen on a place.
NOT_CHOSEN = (OCR_SET, OCR_EXTRA)


@dataclass(frozen=True, slots=True)
class Problem:
    """A file of the user's rules that was not read, with why; its set is left out until the file is fixed."""

    file: str
    message: str


@dataclass(frozen=True, slots=True)
class RuleBook:
    """Every rule set at one moment: the built-in ones first, then the user's in name order."""

    sets: Mapping[str, RuleSet] = field(default_factory=dict)
    problems: tuple[Problem, ...] = ()

    def own(self) -> tuple[RuleSet, ...]:
        return tuple(rule_set for rule_set in self.sets.values() if not rule_set.builtin)

    def chosen(self) -> tuple[RuleSet, ...]:
        """The sets a place can choose for cleanup."""
        return tuple(rule_set for name, rule_set in self.sets.items() if name not in NOT_CHOSEN)

    def known(self, names: Iterable[str]) -> tuple[RuleSet, ...]:
        """The sets of `names` that exist, in the order given: a set that was deleted or whose file is broken is
        left out."""
        return tuple(self.sets[name] for name in names if name in self.sets)

    def compile(self, names: Iterable[str], language: Language | None) -> CompiledRules:
        return compile_sets(self.known(names), language)

    def ocr(self, language: Language | None) -> CompiledRules:
        """The OCR fixes for a language: cleanit's set and the user's additions to it."""
        return self.compile((OCR_SET, OCR_EXTRA), language)


def valid_name(name: str) -> str:
    """Why `name` cannot be an own set's, or an empty string."""
    if not NAME_PATTERN.fullmatch(name):
        return "characters"
    # File names are not case sensitive on Windows, so `Tidy` and `tidy` would be one file.
    if name.casefold() in {*BUILTIN_ORDER, PAUSES}:
        return "taken"
    return ""


@lru_cache(maxsize=1)
def builtin_sets() -> dict[str, RuleSet]:
    """Cleanit's own sets, by name, with every rule on. Raises `CleanitUnavailableError`."""
    files = cleanit_module("data").default_config_resources
    rules: dict[str, list[ParsedFile]] = {}
    for file in files:
        if not file.startswith(FILE_PREFIX):
            continue  # the base file holds the words for character ranges only
        name = file.removeprefix(FILE_PREFIX).removesuffix(FILE_SUFFIX).split(".")[0]
        data = pkgutil.get_data("cleanit", f"data/{file}")
        if data is not None:
            rules.setdefault(name, []).append(parse_file(data.decode("utf-8")))
    added = {OCR_SET: OCR_ADDED, SDH_SET: NO_SDH_ADDED, SPAM_SET: NO_SPAM_ADDED}
    return {
        name: RuleSet(
            name, (*(rule for parsed in rules[name] for rule in parsed.rules), *added.get(name, ())), builtin=True
        )
        for name in BUILTIN_ORDER
        if name in rules
    }


type _Read = RuleSet | Problem | frozenset[str]  # an own set, the file's problem, or the rules a pauses file pauses
type Cache = dict[tuple[str, int, int], _Read]


def load_book(folder: Path | None, cache: Cache | None = None) -> RuleBook:
    """The built-in sets and the sets of the YAML files in `folder`, which may be missing. `cache` keeps what each file
    read as, by its name, time and size, so a long set is checked once and not at every change of a file beside it."""
    cache = {} if cache is None else cache
    try:
        sets = dict(builtin_sets())
    except (CleanitUnavailableError, RulesFileError) as error:
        return RuleBook({}, (Problem("cleanit", str(error)),))
    problems: list[Problem] = []
    paused: frozenset[str] = frozenset()
    own: dict[str, RuleSet] = {}
    keys = signature(folder) if folder is not None else ()
    for key in keys:
        if key not in cache and folder is not None:
            cache[key] = _read_own(folder / key[0])
        found = cache[key]
        if isinstance(found, Problem):
            problems.append(found)
        elif isinstance(found, frozenset):
            paused = found
        else:
            own[found.name] = found
    for stale in set(cache) - set(keys):
        del cache[stale]  # a file that changed or went
    for name, rule_set in sets.items():
        sets[name] = replace(rule_set, rules=tuple(replace(r, paused=r.name in paused) for r in rule_set.rules))
    return RuleBook({**sets, **own}, tuple(problems))


def _read_own(path: Path) -> _Read:
    name = set_name_of(path.name) or ""
    try:
        parsed = parse_file(path.read_text(encoding="utf-8"))
        if name == PAUSES:
            return parsed.paused
        if message := valid_name(name):
            raise RulesFileError(message)
        for rule in parsed.rules:
            if error := check_rule(rule, parsed.aliases):
                raise RulesFileError(f"{rule.name}: {error}")
    except (OSError, UnicodeDecodeError, RulesFileError) as error:
        return Problem(path.name, str(error))
    return RuleSet(name, parsed.rules, aliases=parsed.aliases)


def signature(folder: Path) -> tuple[tuple[str, int, int], ...]:
    """What the folder's rule files are now: when it changes, the book is read again."""
    found = []
    try:
        for path in sorted(folder.iterdir()):
            if set_name_of(path.name) is not None:
                info = path.stat()
                found.append((path.name, info.st_mtime_ns, info.st_size))
    except OSError:
        pass
    return tuple(found)
