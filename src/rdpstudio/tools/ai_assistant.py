"""Pure-Python AI Terminal Assistant client (OpenAI-compatible HTTP API).

Uses only the Python standard library so it adds zero mandatory dependencies
and can be unit-tested headlessly without Qt.
"""

from __future__ import annotations

import ipaddress
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

DEFAULT_ENDPOINT = "https://api.openai.com/v1/chat/completions"
DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_SYSTEM_PROMPT = (
    "You are a concise Linux/Windows/networking terminal assistant. "
    "Provide safe, accurate shell commands and brief explanations."
)
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class AIAssistantError(RuntimeError):
    """Raised when an AI assistant request cannot be completed."""


def _is_loopback_http(endpoint: str) -> bool:
    """True for ``http://`` URLs that stay on this machine (local models)."""
    try:
        parsed = urllib.parse.urlparse(endpoint)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    if parsed.scheme != "http" or not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _validate_endpoint(endpoint: str, api_key: str) -> None:
    """Refuse cleartext endpoints: they would expose the API key (sent as a
    Bearer token), the terminal context (which can contain secrets), and
    would let a network attacker rewrite the suggested commands. The only
    exception is a loopback ``http://`` endpoint for local model servers.
    """
    if not endpoint.startswith(("https://", "http://")):
        raise AIAssistantError("AI endpoint URL must use http:// or https://.")
    if endpoint.startswith("https://"):
        return
    if _is_loopback_http(endpoint):
        return
    if api_key.strip():
        raise AIAssistantError(
            "Refusing to send your API key over cleartext http://. "
            "Use an https:// endpoint (http:// is only allowed for "
            "loopback local models)."
        )
    raise AIAssistantError(
        "Refusing cleartext http:// AI endpoint: terminal context and "
        "command suggestions would travel unencrypted. Use https:// "
        "(http:// is only allowed for loopback local models)."
    )


@dataclass
class AIProviderConfig:
    endpoint: str = DEFAULT_ENDPOINT
    model: str = DEFAULT_MODEL
    api_key: str = ""
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    timeout: float = 30.0

    @classmethod
    def from_env(cls) -> AIProviderConfig:
        return cls(
            endpoint=os.environ.get("KB_REMOTE_AI_ENDPOINT", DEFAULT_ENDPOINT),
            model=os.environ.get("KB_REMOTE_AI_MODEL", DEFAULT_MODEL),
            api_key=(
                os.environ.get("KB_REMOTE_AI_KEY")
                or os.environ.get("OPENAI_API_KEY")
                or ""
            ),
        )


def build_terminal_messages(
    query: str,
    *,
    terminal_context: str = "",
    system_prompt: str = DEFAULT_SYSTEM_PROMPT,
) -> list[dict[str, str]]:
    """Build chat messages for an OpenAI-compatible completions request."""
    clean_query = query.strip()
    if not clean_query:
        raise AIAssistantError("Prompt cannot be empty.")

    messages: list[dict[str, str]] = []
    if system_prompt.strip():
        messages.append({"role": "system", "content": system_prompt.strip()})

    if terminal_context.strip():
        user_content = (
            f"Terminal context:\n```\n{terminal_context.strip()}\n```\n\n"
            f"Request: {clean_query}"
        )
    else:
        user_content = clean_query

    messages.append({"role": "user", "content": user_content})
    return messages


def ask_ai(
    query: str,
    config: AIProviderConfig | None = None,
    *,
    terminal_context: str = "",
) -> str:
    """Send a synchronous chat completion request and return the assistant reply."""
    cfg = config or AIProviderConfig.from_env()
    endpoint = cfg.endpoint.strip()
    if not endpoint:
        raise AIAssistantError("AI endpoint URL is not configured.")
    _validate_endpoint(endpoint, cfg.api_key)
    if not cfg.model.strip():
        raise AIAssistantError("AI model name is not configured.")

    messages = build_terminal_messages(
        query,
        terminal_context=terminal_context,
        system_prompt=cfg.system_prompt,
    )
    payload = json.dumps(
        {
            "model": cfg.model.strip(),
            "messages": messages,
        }
    ).encode("utf-8")

    headers = {"Content-Type": "application/json"}
    if cfg.api_key.strip():
        headers["Authorization"] = f"Bearer {cfg.api_key.strip()}"

    req = urllib.request.Request(
        cfg.endpoint.strip(),
        data=payload,
        headers=headers,
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=cfg.timeout) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        # Cap the read: a hostile/buggy endpoint must not be able to stream
        # an unbounded error body into memory (only 300 chars are shown).
        detail = exc.read(8192).decode("utf-8", errors="replace")[:300]
        raise AIAssistantError(f"HTTP {exc.code}: {detail or exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise AIAssistantError(f"Connection failed: {exc.reason}") from exc
    except Exception as exc:  # noqa: BLE001
        raise AIAssistantError(f"AI request failed: {exc}") from exc

    try:
        data = json.loads(raw)
        return str(data["choices"][0]["message"]["content"]).strip()
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
        raise AIAssistantError("Unexpected response format from AI endpoint.") from exc
