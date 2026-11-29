"""Local AI backends behind one interface (`Backend`): Ollama and a llama.cpp server."""

from showrunner.tools.ai.base import AiError, Backend, ChatAnswer, ChatRequest, ErrorKind, Message, Role
from showrunner.tools.ai.llamacpp import LlamaCppBackend
from showrunner.tools.ai.ollama import OllamaBackend

__all__ = [
    "AiError",
    "Backend",
    "ChatAnswer",
    "ChatRequest",
    "ErrorKind",
    "LlamaCppBackend",
    "Message",
    "OllamaBackend",
    "Role",
]
