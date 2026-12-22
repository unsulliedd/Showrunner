"""The llama.cpp models the app brings: GGUF files pinned to a commit, their size and their SHA-256.

They are bartowski's GGUF conversions of Qwen's Qwen3.5 models (Apache-2.0), at the quantization the translations were
measured with; Qwen publishes none that can be downloaded without an account.
"""

from __future__ import annotations

from dataclasses import dataclass

from showrunner.tools.dependencies.specs import PinnedFile

_HUB = "https://huggingface.co"


@dataclass(frozen=True, slots=True)
class AppModel:
    id: str  # names it in the strings
    file: PinnedFile


def _pinned(repo: str, commit: str, name: str, size: int, sha256: str) -> PinnedFile:
    return PinnedFile(f"{_HUB}/{repo}/resolve/{commit}/{name}", name, size, sha256)


QWEN_9B = AppModel(
    "qwen3_5_9b",
    _pinned(
        "bartowski/Qwen_Qwen3.5-9B-GGUF",
        "182be2fd6c7bc44887d88a91cb03ff009cc9f549",
        "Qwen_Qwen3.5-9B-Q4_K_M.gguf",
        6_169_341_984,
        "d784ce9eda1a5a7b51e8f705a9e6310844bf4f173654d115823c775fdea56d43",
    ),
)
QWEN_4B = AppModel(
    "qwen3_5_4b",
    _pinned(
        "bartowski/Qwen_Qwen3.5-4B-GGUF",
        "4168f45a16a1290d65a4ec0fa312ae917a4c15d6",
        "Qwen_Qwen3.5-4B-Q4_K_M.gguf",
        3_013_027_808,
        "13c16f426047e2de38cd075bdade4a7bcbc8c774384876f677740cda65f8a983",
    ),
)
# In the order the menu lists them; the first is the one meant while none is chosen.
APP_MODELS: tuple[AppModel, ...] = (QWEN_9B, QWEN_4B)
