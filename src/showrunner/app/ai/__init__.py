"""The AI backends the app knows, the one in use, what they last said about themselves, and the llama.cpp server the
app started."""

from showrunner.app.ai.server import LlamaServer, ServerState, ServerStatus
from showrunner.app.ai.watch import FRESH_SECONDS, AiStatus, AiWatch, ai_models
from showrunner.app.settings.app_settings import load_settings
from showrunner.tools.ai import LlamaCppBackend, OllamaBackend

# Ollama first: it is the one used when both answer and the user has picked neither.
AI = AiWatch((OllamaBackend(), LlamaCppBackend()), lambda: load_settings().value.ai_backend)
# The one llama.cpp server the app may start; one per process, so the window's close stops whatever it holds.
SERVER = LlamaServer()


def default_model() -> str:
    """The model chosen in Settings for the backend in use; empty while none is chosen there. A llama.cpp server
    serves the one model it was started with, so that one is used, whoever started the server; only one in router
    mode, which lists several, is chosen in Settings."""
    status = AI.status()
    if AI.backend.name == LlamaCppBackend.name and status is not None and status.running and len(status.models) == 1:
        return status.models[0]
    return load_settings().value.ai_models.get(AI.backend.name, "")


__all__ = [
    "AI",
    "FRESH_SECONDS",
    "SERVER",
    "AiStatus",
    "AiWatch",
    "LlamaServer",
    "ServerState",
    "ServerStatus",
    "ai_models",
    "default_model",
]
