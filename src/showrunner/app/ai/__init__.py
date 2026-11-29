"""The AI backends the app knows, the one in use, and what they last said about themselves."""

from showrunner.app.ai.watch import FRESH_SECONDS, AiStatus, AiWatch, ai_models
from showrunner.app.settings.app_settings import load_settings
from showrunner.tools.ai import LlamaCppBackend, OllamaBackend

# Ollama first: it is the one used when both answer and the user has picked neither.
AI = AiWatch((OllamaBackend(), LlamaCppBackend()), lambda: load_settings().value.ai_backend)


def default_model() -> str:
    """The model chosen in Settings for the backend in use; empty while none is chosen there."""
    return load_settings().value.ai_models.get(AI.backend.name, "")


__all__ = ["AI", "FRESH_SECONDS", "AiStatus", "AiWatch", "ai_models", "default_model"]
