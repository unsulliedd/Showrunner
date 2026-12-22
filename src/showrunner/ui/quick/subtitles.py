"""The Subtitles place: the open place's subtitle settings as rows, each with where its value comes from, and the
batch's files with the finished subtitles each gets. Every edit ends in the open place's own subtitle options.

A row's menu takes the place back to what it receives ("Follow the show again") or makes "as it is" its own value. The
wanted languages, the kept names and the rule sets are marked item by item, since a nearer place adds or cancels
single items of them.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from enum import StrEnum
from typing import Any

from PySide6.QtCore import QObject, Signal, Slot

from showrunner.app.ai import AI, default_model
from showrunner.app.batches.batch import BatchKey
from showrunner.app.batches.choices import TrackGroups, TrackSignature
from showrunner.app.dependencies.service import ffmpeg_from, found_programs, speech_from
from showrunner.app.jobs.hashing import stamp
from showrunner.app.jobs.stages import sync_runners
from showrunner.app.library.loader import BackgroundJob
from showrunner.app.rules import RULES, RuleStore
from showrunner.app.rules.effect import file_effect
from showrunner.app.settings.app_settings import load_settings
from showrunner.core.language import Language
from showrunner.core.media import MediaItem
from showrunner.core.track import Track
from showrunner.stages.subtitles import (
    Approval,
    Lines,
    Output,
    Reference,
    ReferenceKind,
    RuleSetUse,
    Source,
    Step,
    StepKind,
    SubtitlePlan,
    SubtitlesOptions,
    SyncEngine,
    TimingFix,
    Translate,
    Wanted,
    best_fit,
    choose_reference,
    reference_files,
)
from showrunner.stages.subtitles.options import HEARD, HEARD_USE
from showrunner.stages.subtitles.plan import AUDIO
from showrunner.stages.subtitles.resplit import AI as AI_WAY
from showrunner.stages.subtitles.resplit import accepts, resplit_settings
from showrunner.stages.subtitles.starts import starts_settings
from showrunner.stages.subtitles.sync import OFF_SPEECH_BEYOND, speech_settings
from showrunner.stages.subtitles.timing import CUT_BACK, OVERLAPS_KEY, timing_settings
from showrunner.stages.tracks import TrackMatch
from showrunner.tools.cleanit import RuleBook, RuleSet
from showrunner.tools.dependencies.specs import SPEC_BY_ID
from showrunner.tools.sync import ENGINES, IN_SYNC_BELOW, UNSURE_BELOW, Setting, SettingKind
from showrunner.ui.i18n.catalog import tr, tr_plural
from showrunner.ui.quick.languages import LanguagePicker
from showrunner.ui.quick.preview import (
    NEEDS,
    SPEECH_PROGRAM,
    VOICE_PROGRAM,
    ai_flagged,
    ai_model,
    audio_text,
    backend_name,
    flagged,
    group_text,
    held_before,
    kept_meaning,
    kept_quality,
    kept_resplit,
    kept_sync,
    kept_translation,
    left_as_it_was,
    missing_phases,
    model_name,
    quality_found,
    reference_text,
    resplit_found,
    resplit_step,
    set_label,
    speech_unchecked,
    sync_found,
    taken_note,
    translation_found,
    with_get,
    works_against,
    written_earlier,
)
from showrunner.ui.quick.tracks import code, item_number
from showrunner.ui.quick.workspace import Workspace

STAGE = "subtitles"
_EFFECTS_KEPT = 4000  # counted files kept; a season is a few hundred
_FALLBACKS_NAMED = 2  # files without the chosen reference named one by one; more are counted
# The rows in the order of the work, each with the field it shows.
ROWS = (
    ("wanted", "languages"),
    ("translate", "translate"),
    ("reference", "reference"),
    ("names", "names"),
    ("cleanup", "cleanup"),
    ("sync", "sync"),
    ("lines", "lines"),
    ("timing", "timing"),
    ("model", "model"),
    ("approval", "approval"),
    ("output", "output"),
)
# The rows chosen from a few values, drawn as segments.
CHOICES: dict[str, type[StrEnum]] = {
    "translate": Translate,
    "sync": SyncEngine,
    "lines": Lines,
    "timing": TimingFix,
    "approval": Approval,
    "output": Output,
}
# The rows with settings under them, and the field the settings are kept in.
_SETTINGS = {
    "sync": "sync_settings",
    "lines": "lines_settings",
    "reference": "reference_settings",
    "timing": "timing_values",
}
# The value that cancels one received item of a per-item field.
_NOT_HERE: dict[str, StrEnum] = {"languages": Wanted.NOT_HERE, "names": Wanted.NOT_HERE, "cleanup": RuleSetUse.PAUSED}
# The value that sets or takes back one item of a per-item field.
_ON: dict[str, StrEnum] = {"languages": Wanted.WANTED, "names": Wanted.WANTED, "cleanup": RuleSetUse.USED}
_PICKER_TARGET = "wanted"
# The Reference row's menu entries that are no group.
_AUTOMATIC, _AUDIO = "automatic", "audio"
# The Reference row's field that chooses the audio the speech is read from, and the options field it sets.
AUDIO_FIELD, _SPEECH_AUDIO = "audio", "speech_audio"
# The Jobs phases of the work each row asks for, so a row says when its work is not available and is left out.
_ROW_WORK: dict[str, tuple[str, ...]] = {
    "wanted": ("translate",),
    "reference": ("reference", "ocr"),
    "cleanup": ("clean", "read"),
    "sync": ("sync", "audio"),
    "lines": ("resplit",),
    "timing": ("timing",),
    "model": ("ai", "model", "no_model"),
    "approval": ("approval",),
}


def set_languages(rule_set: RuleSet) -> str:
    """The languages a rule set works on, or that it works on every one."""
    return ", ".join(rule_set.languages) if rule_set.languages else tr("cleanup.any_language")


class SubtitleSettings(QObject):
    subtitles_changed = Signal()
    editor_asked = Signal(str)  # the rule editor is wanted, on the set of this name or on none

    def __init__(
        self,
        workspace: Workspace,
        picker: LanguagePicker,
        parent: QObject | None = None,
        *,
        rules: RuleStore = RULES,
    ) -> None:
        super().__init__(parent)
        self._workspace = workspace
        self._picker = picker
        self._rules = rules
        # What cleaning does to each paired file (lines dropped, lines changed), by the file's stamp and the rules that
        # clean it; read in the background, so a season of files never holds the window.
        self._effects: dict[tuple[Any, ...], tuple[int, int] | None] = {}
        self._counting = False
        self._built: dict[str, Any] | None = None
        self._stale = False  # the settings or the plan changed while the place was hidden
        workspace.rebuilt.connect(self.refresh)
        workspace.batch_changed.connect(self.refresh)
        workspace.place_shown.connect(self._on_place_shown)
        picker.applied.connect(self._on_language_picked)

    def _on_place_shown(self) -> None:
        if self._workspace.place == "subtitles" and self._stale:
            self.refresh()

    def refresh(self) -> None:
        """Build what the place shows, and tell QML only when it changed. While the place is hidden nothing is built:
        it is built when read, and QML hears of it on switching to the place."""
        if self._workspace.place != "subtitles":
            self._built, self._stale = None, True
            return
        self._stale = False
        built = self._build() if self._workspace.key is not None else {}
        if built != self._built:
            self._built = built
            self.subtitles_changed.emit()

    @property
    def subtitles(self) -> dict[str, Any]:
        """The box's title and rows and the file list, or empty while no place is open."""
        if self._built is None:
            self._built = self._build() if self._workspace.key is not None else {}
        return self._built

    # Edits

    def _options(self) -> SubtitlesOptions:
        assert self._workspace.key is not None
        return self._workspace.batches.profile(self._workspace.key).for_stage(STAGE)

    def _file_options(self, item: MediaItem) -> SubtitlesOptions:
        """The options of the file's own place, which its season or show may set."""
        assert self._workspace.key is not None
        return self._workspace.batches.profile(BatchKey.file(item).in_show(self._workspace.key)).for_stage(STAGE)

    def _received(self) -> SubtitlesOptions | None:
        assert self._workspace.key is not None
        received = self._workspace.batches.received(self._workspace.key)
        return received.for_stage(STAGE) if received is not None else None

    def _set(self, **changes: Any) -> None:
        if self._workspace.key is not None:
            self._workspace.set_options(STAGE, replace(self._options(), **changes))

    def set_choice(self, row: str, value: str) -> None:
        """A segment picked on a row chosen from a few values (`CHOICES`)."""
        if row not in CHOICES:
            return
        changes: dict[str, Any] = {row: CHOICES[row](value)}
        if row == "timing" and value == TimingFix.FIX:
            # An empty field leaves its part as it is, so choosing the fixes fills in the ones the place has none of.
            values = dict(self._options().timing_values)
            for key, setting in timing_settings():
                values.setdefault(key, setting.default)
            changes["timing_values"] = values
        self._set(**changes)

    def follow(self, row: str) -> None:
        """The row's own value removed, so the place follows its parent there again."""
        received = self._received() if self._workspace.key is not None else None
        if received is not None:
            name = dict(ROWS)[row]
            # A row's settings are the row's too, so following the parent there takes them back as well.
            extra = {_SETTINGS[row]: getattr(received, _SETTINGS[row])} if row in _SETTINGS else {}
            if row == "reference":
                extra[_SPEECH_AUDIO] = received.speech_audio
            self._set(**{name: getattr(received, name)}, **extra)

    def as_it_is(self, row: str) -> None:
        """ "As it is" as the row's own value: the empty value, or every received item cancelled."""
        if self._workspace.key is None:
            return
        name = dict(ROWS)[row]
        received = self._received()
        if name in _NOT_HERE:
            given = getattr(received, name) if received is not None else {}
            self._set(**{name: dict.fromkeys(given, _NOT_HERE[name])})
        else:
            self._set(**{name: getattr(SubtitlesOptions(), name)})

    def toggle_item(self, row: str, item: str) -> None:
        """The remove button of a wanted language or the pause of a rule set: an own item goes, a received one is
        cancelled here, and a cancelled one is taken back."""
        if self._workspace.key is None:
            return
        name = dict(ROWS)[row]
        values = dict(getattr(self._options(), name))
        received = self._received()
        given = getattr(received, name).get(item) if received is not None else None
        on = _ON[name]
        if values.get(item) is _NOT_HERE[name]:
            values[item] = on
        elif given is on:
            values[item] = _NOT_HERE[name]
        else:
            values.pop(item, None)
        self._set(**{name: values})

    def set_setting(self, key: str, text: str) -> None:
        """A field of a row's settings edited: the Sync row's engine settings (`<engine>.<setting>`) or the Lines row's
        (`<way>.<setting>`). A number that is none, below zero or, for Lines, out of its range is not taken, and a
        decimal comma is read as a point. An emptied field gives the place back what it receives there, or the default
        where it receives nothing."""
        if self._workspace.key is None or self._workspace.locked:
            return
        if key == AUDIO_FIELD:
            self._pick_speech_audio(text)
            return
        text = text.strip()
        declared = self._declared(key)
        if declared is None:
            return
        field, kind = declared
        if kind is SettingKind.NUMBER:
            text = text.replace(",", ".")  # a decimal comma, as many systems type it
            if text and not _is_number(text):
                return
        if field == "lines_settings" and not accepts(key, text):
            return
        if field == "timing_values" and key == OVERLAPS_KEY and text not in ("", CUT_BACK):
            return
        values = dict(getattr(self._options(), field))
        received = self._received()
        given = getattr(received, field).get(key) if received is not None else None
        if text:
            values[key] = text
        elif given:
            values[key] = given
        else:
            values.pop(key, None)
        self._set(**{field: values})

    @staticmethod
    def _declared(key: str) -> tuple[str, SettingKind] | None:
        """The options field a setting's key is kept in, and its kind; None for a key no row has."""
        lines = dict(resplit_settings())
        if key in lines:
            return "lines_settings", lines[key].kind
        timing = dict(timing_settings())
        if key in timing:
            return "timing_values", timing[key].kind
        starts = dict(starts_settings())
        if key in starts:
            return "reference_settings", starts[key].kind
        engine, _, name = key.partition(".")
        found = ENGINES.get(engine)
        if found is None:
            return None
        if name in (IN_SYNC_BELOW, UNSURE_BELOW):
            return ("sync_settings", SettingKind.NUMBER) if name in found.defaults else None
        if name == OFF_SPEECH_BEYOND:
            return "sync_settings", SettingKind.NUMBER
        kind = next((s.kind for s in found.settings if s.key == name), None)
        return ("sync_settings", kind) if kind is not None else None

    def _pick_speech_audio(self, key: str) -> None:
        """A group of the batch's audio tracks chosen to read the speech from; empty gives the place back what it
        receives there, or Automatic."""
        groups = self._audio_groups()
        if key.isdigit() and int(key) < len(groups):
            self._set(speech_audio=groups[int(key)][0].match())
        elif not key:
            received = self._received()
            self._set(speech_audio=received.speech_audio if received is not None else TrackMatch())

    def _audio_groups(self) -> list[tuple[TrackSignature, Track, int]]:
        """The groups of the batch's audio tracks that are not commentary, in the order first seen, each with a track
        of it and how many files have one."""
        grouping = TrackGroups.of(self._workspace.items, self._flags_from_names())
        first: dict[TrackSignature, Track] = {}
        files: Counter[TrackSignature] = Counter()
        for item in self._workspace.items:
            seen = {grouping.signature(t): t for t in item.file.audio_tracks}
            spoken = {signature: t for signature, t in seen.items() if not signature.commentary}
            files.update(spoken.keys())
            for signature, track in spoken.items():
                first.setdefault(signature, track)
        return [(signature, track, files[signature]) for signature, track in first.items()]

    def pick_reference(self, key: str) -> None:
        """A choice of the Reference row's menu: Automatic, the audio, or one group of the batch's subtitle tracks."""
        if self._workspace.key is None:
            return
        groups = self._groups()
        if key == _AUTOMATIC:
            self._set(reference=Reference())
        elif key == _AUDIO:
            self._set(reference=Reference(ReferenceKind.AUDIO))
        elif key.isdigit() and int(key) < len(groups):
            self._set(reference=Reference(ReferenceKind.TRACK, groups[int(key)][0].match()))

    def pick_model(self, name: str) -> None:
        """A choice of the Translate with row's menu: an installed model, or empty for the one chosen in Settings."""
        if self._workspace.key is not None:
            self._set(model=name)

    def pick_language(self) -> None:
        """Open the language picker for a wanted language to add."""
        if self._workspace.key is not None and not self._workspace.locked:
            self._picker.begin(_PICKER_TARGET, tr("subtitles.row.wanted"), "")

    def add_name(self, text: str) -> None:
        """A name typed on the Kept names row added to this place's own, on one line."""
        name = " ".join(text.split())
        if name and self._workspace.key is not None and not self._workspace.locked:
            self._set(names={**self._options().names, name: Wanted.WANTED})

    def toggle_title(self) -> None:
        """The show's or movie's title kept as it is in translations, or translated like any other word here."""
        key = self._workspace.key
        if key is None or not key.title or self._workspace.locked:
            return
        names = dict(self._options().names)
        kept = names.get(key.title) is not Wanted.NOT_HERE
        self._set(names={**names, key.title: Wanted.NOT_HERE if kept else Wanted.WANTED})

    def _on_language_picked(self, target: str, tag: str) -> None:
        if target == _PICKER_TARGET and tag and self._workspace.key is not None:
            self._set(languages={**self._options().languages, tag: Wanted.WANTED})

    # What the place shows

    def _build(self) -> dict[str, Any]:
        key = self._workspace.key
        assert key is not None
        options = self._options()
        # Each phase some file misses, with the model the first such subtitle asks for.
        missing: dict[str, str] = {}
        for file in self._workspace.current_files():
            if (stage := file.plan_for(STAGE)) is not None and isinstance(stage.plan, SubtitlePlan):
                for finished in stage.plan.left_out:
                    for phase in missing_phases(finished):
                        missing.setdefault(phase, ai_model(finished))
        # The references the plans work against: whether some file's starts move to the speech, and why some file's stay
        # as they are, though the place moves them.
        references = [
            stage.plan.reference
            for file in self._workspace.current_files()
            if (stage := file.plan_for(STAGE)) is not None
            and isinstance(stage.plan, SubtitlePlan)
            and stage.plan.reference is not None
        ]
        kept_starts = next((r.no_starts for r in references if r.no_starts is not None), None)
        rows = [self._row(key, row, name, options) for row, name in ROWS]
        for shown in rows:
            lacking = [phase for phase in _ROW_WORK.get(shown["key"], ()) if phase in missing]
            shown["note"] = unavailable(lacking[0], missing[lacking[0]]) if lacking else ""
            # Where the AI server is not running, the view offers the llama.cpp server's Start beside the note.
            shown["server"] = bool(lacking) and lacking[0] == "ai"
            if shown["key"] != "reference":
                continue
            if any(r.starts is not None and r.track is not None for r in references) and shown["found"]:
                shown["found"] += f" {tr('status.separator')} {tr('subtitles.reference.starts_at_speech')}"
            if not shown["note"] and kept_starts is not None:
                shown["note"] = tr(f"subtitles.starts.needs.{kept_starts.value}")
        return {
            "title": tr(f"subtitles.box.{key.kind.value}"),
            "rows": rows,
            "hidden": self._step_aside(rows),
            "follow": tr("subtitles.menu.follow", parent=tr(f"discard.parent.{key.parent.kind.value}"))
            if key.parent is not None
            else "",
            "files": self._files(),
        }

    def _step_aside(self, rows: list[dict[str, Any]]) -> str:
        """Hide the rows no file of the place can act on, grey Approval's Translations first where nothing is
        translated, and say why. Each file is judged by its own place's options, so a place whose files differ keeps
        every row some file uses; the hidden rows keep their values, which still reach nearer places."""
        items = self._workspace.items
        every = [self._file_options(item) for item in items] if items else [self._options()]
        audio = all(o.reference.kind is ReferenceKind.AUDIO for o in every)
        untranslated = all(o.reference.kind is ReferenceKind.AUDIO or o.translate is Translate.NEVER for o in every)
        # The model also re-splits with AI, so its row stays while some file does that.
        no_model = untranslated and all(
            o.reference.kind is ReferenceKind.AUDIO or o.lines is not Lines.WITH_AI for o in every
        )
        hidden = {"translate", "names", "lines"} if audio else {"names"} if untranslated else set()
        hidden |= {"model"} if no_model else set()
        for shown in rows:
            shown["hidden"] = shown["key"] in hidden
            if shown["key"] == "approval" and untranslated:
                for choice in shown["choices"]:
                    if choice["key"] == Approval.TRANSLATIONS.value:
                        choice.update(enabled=False, tip=tr("subtitles.approval.translations.untranslated"))
                # With nothing translated, Translations first waits for nothing: the row shows what applies, and the
                # stored choice stays for when translating is turned back on.
                if shown["value"] == Approval.TRANSLATIONS.value:
                    shown["value"] = Approval.NONE.value
        if not hidden:
            return ""
        reason = "audio" if audio else "untranslated" if no_model else "names"
        return tr(f"subtitles.hidden.{reason}")

    def _row(self, key: BatchKey, row: str, name: str, options: SubtitlesOptions) -> dict[str, Any]:
        batches = self._workspace.batches
        origin = batches.field_origin(key, STAGE, name)
        shown: dict[str, Any] = {
            "key": row,
            "label": tr(f"subtitles.row.{row}"),
            # Only a nearer place has a value of its own to take back.
            "own": key.parent is not None and name in batches.own(key).get(STAGE, {}),
            "received": origin is not None and origin != key,
            "help": f"subtitles_{row}",
        }
        value = getattr(options, name)
        if row in CHOICES:
            shown["choices"] = [
                {"key": v.value, "label": tr(f"subtitles.{row}.{v.name.lower()}")} for v in CHOICES[row]
            ]
            for choice, v in zip(shown["choices"], CHOICES[row], strict=True):
                choice["tip"] = tr(f"subtitles.{row}.{v.name.lower()}.tip")
            shown["value"] = value.value
            if row == "sync":
                self._grey_missing_engines(shown["choices"])
                shown["settings"] = self._sync_settings(key, options)
            elif row == "lines":
                shown["settings"] = self._lines_settings(key, options)
            elif row == "timing":
                shown["settings"] = self._timing_settings(key, options)
        elif name in _NOT_HERE:
            shown["items"] = [self._item(key, name, item, state) for item, state in value.items()]
            shown["empty"] = tr("tracks.rule.as_it_is")
            if name == "names":
                # The title is kept with nothing to set, so the row says so in place of "as it is"; it is turned off
                # and on in the names dialog, never shown as a chip.
                shown["items"] = [i for i in shown["items"] if i["key"] != key.title]
                shown["empty"] = ""
                kept = value.get(key.title) is not Wanted.NOT_HERE
                shown["title"] = key.title
                shown["title_kept"] = kept
                if not key.title:
                    shown["kept"] = tr("subtitles.names.titles")
                else:
                    shown["kept"] = tr(
                        "subtitles.names.title" if kept else "subtitles.names.title_off", title=key.title
                    )
            if name == "cleanup":
                shown["add"] = [
                    {
                        "key": rule_set.name,
                        "text": f"{set_label(rule_set.name)} · {set_languages(rule_set)}",
                        "enabled": True,
                    }
                    for rule_set in self._rules.book().chosen()
                    if rule_set.name not in value
                ]
                shown["count"] = self._cleanup_count()
        elif row == "reference":
            shown.update(self._reference(value, options))
            shown["settings"] = self._reference_settings(key, options)
        else:
            shown.update(self._model(value))
        return shown

    @staticmethod
    def _model(value: str) -> dict[str, Any]:
        """The Translate with row: the model in words, the Settings one where the place chooses none, and the menu of
        the installed models. A model is said to be missing only while the server answers and lacks it."""
        status = AI.status()
        installed = status.models if status is not None and status.running else ()
        default = default_model()
        if value:
            missing = status is not None and status.running and value not in installed
            text = tr("subtitles.model.not_installed", model=model_name(value)) if missing else model_name(value)
        elif default:
            text = tr("subtitles.model.settings", model=model_name(default), backend=backend_name())
        else:
            text = tr("subtitles.model.unset")
        pick = [{"key": "", "text": tr("subtitles.model.follow_settings"), "enabled": True}]
        pick += [{"key": name, "text": model_name(name), "enabled": True} for name in installed]
        return {"text": text, "pick": pick}

    def _runnable(self) -> set[str] | None:
        """The sync engines that can run, by the programs last checked, as the pipeline decides it; None before the
        first check."""
        statuses = self._workspace.statuses
        if statuses is None:
            return None
        _runners, support = sync_runners(ffmpeg_from(statuses), found_programs(statuses))
        return {engine.value for engine, _audio in support}

    def _grey_missing_engines(self, choices: list[dict[str, Any]]) -> None:
        """Marks each engine that cannot run; the engine stays in the choice so the user learns it exists, and one that
        is a program the app can get carries its id, so a click opens Programs on it. Before the first check every
        engine is shown as it is. Best fit takes an engine that runs, so it is never greyed."""
        runnable = self._runnable()
        if runnable is None:
            return
        for choice in choices:
            if choice["key"] not in ("", SyncEngine.BEST_FIT) and choice["key"] not in runnable:
                choice["enabled"] = False
                choice["get"] = choice["key"] if choice["key"] in SPEC_BY_ID else ""
                key = "subtitles.sync.not_found_get" if choice["get"] else "subtitles.sync.not_found"
                choice["tip"] = tr(key, engine=choice["label"])

    def _sync_text(self, step: Step, plan: SubtitlePlan, item: MediaItem) -> str:
        """The sync in a file's plan line, by the engine that runs it, and, where the file's place chose Best fit, the
        engine that fits when it is not installed."""
        engine = tr(f"subtitles.sync.{step.engine.value}")
        fit = best_fit(plan.reference is not None and plan.reference.track is None)
        if (
            step.engine is not fit
            and (runnable := self._runnable()) is not None
            and fit.value not in runnable
            and self._file_options(item).sync is SyncEngine.BEST_FIT
        ):
            return tr("subtitles.step.sync_instead", engine=engine, fit=tr(f"subtitles.sync.{fit.value}"))
        return tr("subtitles.step.sync_with", engine=engine)

    def _sync_settings(self, key: BatchKey, options: SubtitlesOptions) -> list[dict[str, Any]]:
        """The fields under the Sync row: the two thresholds and the speech check's, then the chosen engine's own
        settings."""
        engine = ENGINES.get(options.sync.value)
        if engine is None:
            return []
        common = [
            Setting(name, SettingKind.NUMBER, engine.defaults[name])
            for name in (IN_SYNC_BELOW, UNSURE_BELOW)
            if name in engine.defaults
        ] + speech_settings()
        entries = [
            (f"{engine.name}.{s.key}", s, f"subtitles.sync.{s.key if s in common else f'{engine.name}.{s.key}'}")
            for s in (*common, *engine.settings)
        ]
        return self._setting_fields(key, "sync_settings", options.sync_settings, entries)

    def _lines_settings(self, key: BatchKey, options: SubtitlesOptions) -> list[dict[str, Any]]:
        """The fields under the Lines row: the timing's, which either way uses, then the AI way's own for With AI."""
        if options.lines is Lines.AS_THEY_ARE:
            return []
        entries = []
        for full, setting in resplit_settings():
            if full.startswith(f"{AI_WAY}.") and options.lines is not Lines.WITH_AI:
                continue
            if not setting.default:
                # The AI way's window follows translation's in Settings where the place sets none.
                setting = replace(setting, default=str(load_settings().value.translate_window))
            entries.append((full, setting, f"subtitles.lines.{full}"))
        fields = self._setting_fields(key, "lines_settings", options.lines_settings, entries)
        # Use is a value of its own, so a nearer place can take it back over the Don't use it receives.
        heard = next(field for field in fields if field["key"] == HEARD)
        heard["choices"][0]["key"] = HEARD_USE
        heard["current"] = heard["current"] or HEARD_USE
        statuses = self._workspace.statuses
        if statuses is not None and speech_from(statuses) is None:
            # Kept, so the place's choice works once the model comes; Use greyed, with the way to get it.
            missing = tr("subtitles.lines.timing.heard.missing_get")
            heard["choices"][0].update(enabled=False, get=SPEECH_PROGRAM, tip=missing)
            heard["note"] = with_get(tr("subtitles.lines.timing.heard.missing"), SPEECH_PROGRAM)
        return fields

    def _timing_settings(self, key: BatchKey, options: SubtitlesOptions) -> list[dict[str, Any]]:
        """The fields under the Timing row: the limits, the gap kept and the overlaps. An empty one leaves its part as
        it is, so it shows what that means in place of a default."""
        if options.timing is TimingFix.AS_IT_IS:
            return []
        entries = [(name, setting, f"subtitles.timing.{name}") for name, setting in timing_settings()]
        fields = self._setting_fields(key, "timing_values", options.timing_values, entries)
        for shown in fields:
            if shown["number"]:
                shown["placeholder"] = tr(f"subtitles.timing.{shown['key']}.empty")
        return fields

    def _reference_settings(self, key: BatchKey, options: SubtitlesOptions) -> list[dict[str, Any]]:
        """The fields under the Reference row: whether the starts move to the speech, and how far. The audio has no
        cues to move."""
        if options.reference.kind is ReferenceKind.AUDIO:
            return []
        entries = [(full, setting, f"subtitles.starts.{full}") for full, setting in starts_settings()]
        fields = self._setting_fields(key, "reference_settings", options.reference_settings, entries)
        return [*fields, self._audio_field(key, options)]

    def _audio_field(self, key: BatchKey, options: SubtitlesOptions) -> dict[str, Any]:
        """The Speech from field: Automatic or one group of the batch's audio tracks, marked by where the choice comes
        from."""
        batches = self._workspace.batches
        origin = batches.field_origin(key, STAGE, _SPEECH_AUDIO)
        above = batches.field_origin(key.parent, STAGE, _SPEECH_AUDIO) if key.parent is not None else None
        if origin is not None and origin != key:
            mark = {"from": tr(f"place.from.{origin.kind.value}"), "over": ""}
        else:
            mark = {"from": "", "over": tr(f"place.over.{above.kind.value}") if above is not None else ""}
        groups = self._audio_groups()
        choices = [
            {"key": "", "label": tr("subtitles.starts.audio.default"), "tip": tr("subtitles.starts.audio.default.tip")}
        ]
        choices += [
            {
                "key": str(index),
                "label": tr(
                    "subtitles.reference.group", track=audio_text(track), files=tr_plural("cleanup.files", count)
                ),
                "tip": tr("subtitles.starts.audio.track.tip"),
            }
            for index, (_, track, count) in enumerate(groups)
        ]
        current = next(
            (str(index) for index, (signature, _, _) in enumerate(groups) if signature.match() == options.speech_audio),
            "",
        )
        return {
            "key": AUDIO_FIELD,
            "label": tr("subtitles.starts.audio"),
            "tip": tr("subtitles.starts.audio.tip"),
            "number": False,
            "value": "",
            "placeholder": "",
            "own": origin == key,
            "mark": mark,
            "choices": choices,
            "current": current,
        }

    def _setting_fields(
        self, key: BatchKey, field: str, values: dict[str, str], entries: list[tuple[str, Setting, str]]
    ) -> list[dict[str, Any]]:
        """Each setting as a field: its own value, what it receives (or its default) as the placeholder, and where it
        comes from."""
        batches = self._workspace.batches
        fields = []
        for full, setting, label in entries:
            origin = batches.item_origin(key, STAGE, field, full)
            above = batches.item_origin(key.parent, STAGE, field, full) if key.parent is not None else None
            if origin is not None and origin != key:
                mark = {"from": tr(f"place.from.{origin.kind.value}"), "over": ""}
            else:
                mark = {"from": "", "over": tr(f"place.over.{above.kind.value}") if above is not None else ""}
            given = values.get(full, "")
            own = origin == key
            shown: dict[str, Any] = {
                "key": full,
                "label": tr(label),
                "tip": tr(f"{label}.tip"),
                "number": setting.kind is SettingKind.NUMBER,
                "value": given if own else "",
                "placeholder": given or setting.default,
                "own": own,
                "mark": mark,
            }
            if setting.kind is SettingKind.CHOICE:
                shown["choices"] = [
                    {
                        "key": choice,
                        "label": tr(f"{label}.{choice or 'default'}"),
                        "tip": tr(f"{label}.{choice or 'default'}.tip"),
                    }
                    for choice in ("", *setting.choices)
                ]
                shown["current"] = given
            fields.append(shown)
        return fields

    def _flags_from_names(self) -> bool:
        """Whether the flags a track's name implies count, as the place's Tracks choices say."""
        assert self._workspace.key is not None
        return self._workspace.batches.profile(self._workspace.key).for_stage("tracks").flags_from_names

    def _groups(self) -> list[tuple[TrackSignature, Track, int]]:
        """The groups of subtitle tracks the batch's videos hold, in the order first seen: the signature the Tracks
        tab tells them apart by, a track of it, and how many files have one."""
        items = self._workspace.items
        options = self._options()
        grouping = TrackGroups.of(items, self._flags_from_names())
        first: dict[TrackSignature, Track] = {}
        files: Counter[TrackSignature] = Counter()
        for item in items:
            paired = (track for _, track in reference_files(item, options))
            seen = {grouping.signature(track): track for track in (*item.file.subtitle_tracks, *paired)}
            files.update(seen.keys())
            for signature, track in seen.items():
                first.setdefault(signature, track)
        return [(signature, track, files[signature]) for signature, track in first.items()]

    def _reference(self, value: Reference, options: SubtitlesOptions) -> dict[str, Any]:
        """The Reference row: its value in words, the menu of groups to pick from, what each file ends up working
        against, and the files that lack the chosen group."""
        groups = self._groups()
        chosen = next(
            (
                track
                for signature, track, _ in groups
                if value.kind is ReferenceKind.TRACK and signature.match() == value.track
            ),
            None,
        )
        if value.kind is ReferenceKind.TRACK:
            text = group_text(chosen) if chosen is not None else tr("subtitles.reference.track")
        else:
            text = tr(f"subtitles.reference.{value.kind.name.lower()}")
        pick = [{"key": _AUTOMATIC, "text": tr("subtitles.reference.automatic"), "enabled": True}]
        pick += [
            {
                "key": str(index),
                "text": tr(
                    "subtitles.reference.group", track=group_text(track), files=tr_plural("cleanup.files", count)
                ),
                "enabled": True,
            }
            for index, (_, track, count) in enumerate(groups)
        ]
        pick.append({"key": _AUDIO, "text": tr("subtitles.reference.audio"), "enabled": True})
        used: dict[str, list[MediaItem]] = {}
        lacking: list[MediaItem] = []
        flags = self._flags_from_names()
        for item in self._workspace.items:
            reference = choose_reference(item, options, flags_from_names=flags)
            used.setdefault(reference_text(reference), []).append(item)
            if reference.fallback:
                lacking.append(item)
        found = [
            tr("subtitles.reference.found", track=track, files=_files_text(files)) for track, files in used.items()
        ]
        return {
            "text": text,
            "pick": pick,
            "found": f" {tr('status.separator')} ".join(found),
            "fallbacks": f" {tr('status.separator')} ".join(
                text for text in (self._fallbacks(lacking, chosen, options, flags), self._audio_fallbacks()) if text
            ),
        }

    def _audio_fallbacks(self) -> str:
        """The files the chosen group of audio tracks is missing in, each with the track read for the speech
        instead."""
        lacking = []
        for file in self._workspace.current_files():
            stage = file.plan_for(STAGE)
            work = stage.plan if stage is not None and isinstance(stage.plan, SubtitlePlan) else None
            if work is None or work.reference is None or not work.reference.audio_fallback:
                continue
            starts = work.reference.starts
            audio = file.item.file.audio_tracks
            index = int(dict(starts.settings)[AUDIO]) if starts is not None else len(audio)
            other = audio_text(audio[index]) if index < len(audio) else tr("subtitles.starts.audio.default")
            lacking.append((file.item, other))
        if len(lacking) > _FALLBACKS_NAMED:
            return tr_plural("subtitles.starts.audio_fallback_many", len(lacking))
        return f" {tr('status.separator')} ".join(
            tr("subtitles.starts.audio_fallback", file=_file_label(item), other=other) for item, other in lacking
        )

    @staticmethod
    def _fallbacks(lacking: list[MediaItem], chosen: Track | None, options: SubtitlesOptions, flags: bool) -> str:
        """The files the chosen group is missing in, each with the track Automatic used instead."""
        if not lacking:
            return ""
        wanted = group_text(chosen) if chosen is not None else tr("subtitles.reference.track")
        if len(lacking) > _FALLBACKS_NAMED:
            return tr_plural("subtitles.reference.fallback_many", len(lacking), track=wanted)
        return f" {tr('status.separator')} ".join(
            tr(
                "subtitles.reference.fallback",
                file=_file_label(item),
                track=wanted,
                other=reference_text(choose_reference(item, options, flags_from_names=flags)),
            )
            for item in lacking
        )

    def _item(self, key: BatchKey, name: str, item: str, state: StrEnum) -> dict[str, Any]:
        """One wanted language or rule set with its mark: from the place that set it, or over the one it cancels."""
        batches = self._workspace.batches
        origin = batches.item_origin(key, STAGE, name, item)
        above = batches.item_origin(key.parent, STAGE, name, item) if key.parent is not None else None
        if origin is not None and origin != key:
            mark = {"from": tr(f"place.from.{origin.kind.value}"), "over": ""}
        else:
            mark = {"from": "", "over": tr(f"place.over.{above.kind.value}") if above is not None else ""}
        language = Language.parse(item) if name == "languages" else None
        shown: dict[str, Any] = {
            "key": item,
            "label": code(language) if language is not None else item,
            "name": language.name if language is not None else item,
            "off": state is _NOT_HERE[name],
            "own": origin == key,
            "mark": mark,
        }
        if name == "cleanup":
            rule_set = self._rules.book().sets.get(item)
            shown["name"] = set_label(item)
            shown["languages"] = set_languages(rule_set) if rule_set is not None else ""
            # A set that was deleted, or whose file is broken, cleans nothing until it is back.
            shown["missing"] = rule_set is None
        return shown

    def _cleanup_count(self) -> str:
        """What the chosen sets do to the paired files the plan cleans: lines dropped and changed, counted from the
        files as they are now. Empty until every file is counted, and for a plan without a cleaned file."""
        wanted: dict[tuple[Any, ...], tuple[Any, ...]] = {}
        translated = False
        for file in self._workspace.current_files():
            stage = file.plan_for(STAGE)
            if stage is None or not isinstance(stage.plan, SubtitlePlan):
                continue
            for finished in stage.plan.finished:
                clean = next((step for step in finished.steps if step.kind is StepKind.CLEAN), None)
                if clean is None:
                    continue
                if finished.source is not Source.PAIRED or finished.paired is None:
                    translated = translated or finished.source is Source.TRANSLATION
                    continue
                path = finished.paired.path
                try:
                    key = (path, stamp(path), clean.sets, clean.rules, finished.language)
                except OSError:
                    continue
                wanted[key] = (path, finished.language, clean.sets)
        missing = {key: given for key, given in wanted.items() if key not in self._effects}
        if missing:
            self._count(missing)
            return ""
        counted = [found for key in wanted if (found := self._effects[key]) is not None]
        parts = []
        if counted:
            dropped, changed = (sum(c[n] for c in counted) for n in (0, 1))
            parts.append(
                tr(
                    "cleanup.count",
                    dropped=tr_plural("cleanup.lines", dropped),
                    changed=tr_plural("cleanup.lines", changed),
                    files=tr_plural("cleanup.files", len(counted)),
                )
            )
        if translated:
            parts.append(tr("cleanup.after_translation"))
        return tr("common.list_separator").join(parts)

    def _count(self, missing: dict[tuple[Any, ...], tuple[Any, ...]]) -> None:
        if self._counting:
            return
        self._counting = True
        book: RuleBook = self._rules.book()

        def work() -> dict[tuple[Any, ...], tuple[int, int] | None]:
            found: dict[tuple[Any, ...], tuple[int, int] | None] = {}
            for key, (path, language, names) in missing.items():
                effect = file_effect(path, language, names, book)
                found[key] = (effect.dropped, effect.changed) if effect is not None else None
            return found

        job = BackgroundJob(work)
        job.finished.connect(self._on_counted)
        job.failed.connect(self._on_count_failed)
        job.start()

    def _on_counted(self, found: object) -> None:
        self._counting = False
        assert isinstance(found, dict)
        if len(self._effects) > _EFFECTS_KEPT:
            self._effects = {}
        self._effects.update(found)
        self.refresh()

    def _on_count_failed(self, error: object) -> None:
        self._counting = False

    # The Cleanup row's menus

    @Slot(str)
    def add_rule_set(self, name: str) -> None:
        """A rule set added to this place's own."""
        if self._workspace.key is not None and not self._workspace.locked:
            self._set(cleanup={**self._options().cleanup, name: RuleSetUse.USED})

    @Slot(str)
    def edit_rule_sets(self, name: str = "") -> None:
        self.editor_asked.emit(name)

    def _files(self) -> list[dict[str, Any]]:
        """Each file of the batch with its subtitles now and the finished subtitles its plan makes, step by step."""
        planned = {f.item.file.path: f for f in self._workspace.current_files()}
        settings = load_settings().value
        rows = []
        for item in self._workspace.items:
            file = planned.get(item.file.path)
            stage = file.plan_for(STAGE) if file is not None else None
            work = stage.plan if stage is not None and isinstance(stage.plan, SubtitlePlan) else None
            now = [code(t.language) for t in item.file.subtitle_tracks] + [
                f"+{code(s.language)}" for s in item.subtitles
            ]
            plan = []
            for finished in (*work.finished, *work.cannot, *work.left_out) if work is not None else ():
                steps = []
                for step in finished.steps:
                    if step.kind is StepKind.TRANSLATE and step.sets:
                        steps.append(tr("subtitles.step.clean_reference"))
                    if step.kind is StepKind.TRANSLATE and step.model:
                        steps.append(tr("subtitles.step.translate_with", model=model_name(step.model)))
                    elif step.kind is StepKind.RESPLIT and step.uses_ai:
                        steps.append(
                            tr("subtitles.step.resplit_with", model=model_name(step.model))
                            if step.model
                            else tr("subtitles.step.resplit_ai")
                        )
                    elif step.kind is StepKind.RESPLIT:
                        steps.append(tr("subtitles.step.resplit_timing"))
                    elif step.kind is StepKind.SYNC and work is not None:
                        steps.append(self._sync_text(step, work, item))
                    else:
                        steps.append(tr(f"subtitles.step.{step.kind.value}"))
                if finished.waits:
                    steps.append(tr("subtitles.step.approve"))
                if finished.existing:
                    steps.append(tr("subtitles.step.next_to_existing"))
                reasons = [tr(f"subtitles.cannot.{reason.value}") for reason in finished.cannot]
                reasons += [unavailable(phase, ai_model(finished)) for phase in missing_phases(finished)[:1]]
                joined = tr("subtitles.list.steps_separator").join(steps)
                done = work is not None and finished in work.finished
                held = held_before(work, finished) if work is not None and done else None
                if finished.target is not None and held is None and not (done and left_as_it_was(work, finished)):
                    joined = tr("subtitles.list.to_file", steps=joined, file=finished.target.name)
                note = tr("subtitles.list.held_before", file=held.name) if held is not None else ""
                note = note or (taken_note(work, finished) if work is not None else "")
                joined = f"{joined} {tr('status.separator')} {note}" if note else joined
                report = kept_sync(work, finished) if done else None
                translated = kept_translation(work, finished) if done else None
                found = [sync_found(report, short=True)] if report is not None else []
                found += [text] if translated is not None and (text := translation_found(translated)) else []
                resplit = kept_resplit(work, finished) if done else None
                if resplit is not None and resplit.finished and (step := resplit_step(finished)) is not None:
                    found.append(resplit_found(step, resplit))
                quality = kept_quality(work, finished) if done else None
                found += [text] if quality is not None and (text := quality_found(quality)) else []
                # Last, so the link that gets voice detection ends the line.
                syncs = work is not None and any(s.kind is StepKind.SYNC for s in finished.steps)
                unchecked = speech_unchecked(work) if work is not None and syncs else ""
                found += [unchecked] if unchecked else []
                found_text = f" {tr('status.separator')} ".join(found)
                meaning, tone = kept_meaning(work, finished, short=True) if done else ("", "")
                plan.append(
                    {
                        "code": code(finished.language),
                        "steps": joined,
                        "cannot": tr("common.list_separator").join(reasons),
                        "found": found_text,
                        "rich": with_get(found_text, VOICE_PROGRAM) if unchecked else "",
                        "meaning": meaning,
                        "meaningTone": tone,
                        "review": (report is not None and report.needs_look)
                        or ai_flagged(translated, resplit, settings)
                        or flagged(quality, settings),
                    }
                )
            for finished in work.written_earlier if work is not None else ():
                plan.append(
                    {
                        "code": code(finished.language),
                        "steps": written_earlier(finished),
                        "cannot": "",
                        "muted": True,
                    }
                )
            for subtitle in work.not_added if work is not None and not plan else ():
                plan.append({"code": code(subtitle.language), "steps": "", "cannot": tr("subtitles.not_added")})
            rows.append(
                {
                    "path": str(item.file.path),
                    "number": item_number(item),
                    "file": item.file.path.name,
                    "now": now,
                    "plan": plan,
                    "reference": tr("subtitles.list.reference", reference=works_against(work))
                    if work is not None and work.reference is not None
                    else "",
                }
            )
        return rows


def _is_number(text: str) -> bool:
    try:
        return float(text) >= 0
    except ValueError:
        return False


def _file_label(item: MediaItem) -> str:
    return item_number(item) or item.file.path.name


def _files_text(files: list[MediaItem]) -> str:
    """One file by its number, several by their count."""
    return _file_label(files[0]) if len(files) == 1 else tr_plural("cleanup.files", len(files))


def unavailable(phase: str, model: str = "") -> str:
    """ "Sync is not available in this version yet." A phase that needs a program, the AI server or a model says
    which."""
    if phase in NEEDS:
        return tr(f"subtitles.needs.{phase}", backend=backend_name(), model=model_name(model))
    return tr("subtitles.unavailable", step=tr(f"jobs.phase.{phase}"))
