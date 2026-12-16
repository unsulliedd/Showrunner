"""Speech to text with Whisper on CTranslate2, both from the bundle the app installs (`SpeechModel`)."""

from showrunner.tools.speech.whisper import (
    FILES,
    MODEL,
    RATE,
    Sentence,
    SpeechError,
    SpeechModel,
    Word,
    libraries,
    load,
)

__all__ = ["FILES", "MODEL", "RATE", "Sentence", "SpeechError", "SpeechModel", "Word", "libraries", "load"]
