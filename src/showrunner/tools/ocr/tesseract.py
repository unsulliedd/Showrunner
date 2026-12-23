"""Tesseract's language data (which models are installed, and the model a language is read with) and reading the words
of one picture."""

from __future__ import annotations

import os
import tempfile
import threading
from pathlib import Path

from showrunner.core.language import Language
from showrunner.tools.process import TEMP_PREFIX, ProcessError, ProcessTimeoutError, ProgramNotFoundError, run

# The model Tesseract reads with when a track names no language.
DEFAULT_CODE = "eng"
_SCRIPT_CODES = {
    ("aze", "Cyrl"): "aze_cyrl",
    ("srp", "Latn"): "srp_latn",
    ("uzb", "Cyrl"): "uzb_cyrl",
    ("zho", "Hans"): "chi_sim",
    ("zho", "Hant"): "chi_tra",
}
_TRADITIONAL_REGIONS = frozenset({"HK", "MO", "TW"})
# Tesseract's own sub-model that detects the orientation of a page: it reads no language.
_NOT_LANGUAGES = frozenset({"osd"})
_LIST_TIMEOUT = 30.0
_READ_TIMEOUT = 60.0
_ONE_BLOCK = "6"  # Tesseract's page mode for one uniform block of text
_TSV_FIELDS = 12


def tesseract_code(language: Language | None) -> str:
    """The name of the model that reads `language`: its three-letter code, except where Tesseract names a model for
    one script (Chinese is `chi_sim` or `chi_tra`, Serbian in Latin letters `srp_latn`)."""
    if language is None:
        return DEFAULT_CODE
    script = language.script
    if language.alpha3 == "zho" and script is None:
        script = "Hant" if language.region in _TRADITIONAL_REGIONS else "Hans"
    return _SCRIPT_CODES.get((language.alpha3, script or ""), language.alpha3)


def model_stamp(tesseract: Path, language: Language | None) -> str:
    """What the model `language` is read with is now, in the data folder beside the program: its name, size and
    modification time, so another model installed in its place gives another stamp. Empty when it is not there."""
    code = tesseract_code(language)
    try:
        info = (tesseract.parent / "tessdata" / f"{code}.traineddata").stat()
    except OSError:
        return ""
    return f"{code}:{info.st_size}:{info.st_mtime_ns}"


def installed_languages(tesseract: Path, *, cancel: threading.Event | None = None) -> frozenset[str] | None:
    """The models Tesseract finds, or None when it cannot be asked (the program is broken or gone)."""
    try:
        result = run([tesseract, "--list-langs"], timeout=_LIST_TIMEOUT, cancel=cancel)
    except ProcessError:
        return None
    if result.returncode != 0:
        return None
    # The first line names the data folder ("List of available languages in ...").
    lines = (line.strip() for line in result.output.splitlines())
    return frozenset(line for line in lines if line and not line.startswith("List of") and line not in _NOT_LANGUAGES)


class ReadError(Exception):
    """Tesseract could not read the picture."""


def read_words(
    tesseract: Path, image: bytes, code: str, *, cancel: threading.Event | None = None
) -> list[tuple[str, float]]:
    """The words Tesseract reads in `image` (a grey picture as PGM bytes, dark text on light) with the model `code`, as
    one block of text, each with its confidence from 0 to 100, in reading order. Raises `ReadError` where Tesseract
    fails; Cancel ends it with `ProcessCancelledError`."""
    with tempfile.TemporaryDirectory(prefix=TEMP_PREFIX) as folder:
        picture = Path(folder) / "text.pgm"
        picture.write_bytes(image)
        # One thread each, since the caller reads several pictures at once.
        environment = {**os.environ, "OMP_THREAD_LIMIT": "1"}
        try:
            result = run(
                [tesseract, picture, "stdout", "-l", code, "--psm", _ONE_BLOCK, "tsv"],
                timeout=_READ_TIMEOUT,
                cancel=cancel,
                env=environment,
            )
        except (ProgramNotFoundError, ProcessTimeoutError) as error:
            raise ReadError(str(error)) from error
    if result.returncode != 0:
        raise ReadError(result.stderr.strip() or f"Tesseract ended with exit code {result.returncode}")
    return words_of(result.stdout)


def words_of(tsv: str) -> list[tuple[str, float]]:
    """The words of Tesseract's TSV output with their confidence; the rows of pages, blocks and lines carry none."""
    found = []
    for row in tsv.splitlines()[1:]:
        fields = row.split("\t")
        if len(fields) != _TSV_FIELDS or not fields[-1].strip():
            continue
        try:
            confidence = float(fields[-2])
        except ValueError:
            continue
        if confidence >= 0:
            found.append((fields[-1].strip(), confidence))
    return found
