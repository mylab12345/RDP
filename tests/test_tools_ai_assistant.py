"""Unit tests for the pure-Python AI Terminal Assistant client."""

from __future__ import annotations

import json
from io import BytesIO
from unittest.mock import patch

import pytest

from rdpstudio.tools.ai_assistant import (
    AIAssistantError,
    AIProviderConfig,
    ask_ai,
    build_terminal_messages,
)

pytestmark = pytest.mark.unit


def test_build_terminal_messages_requires_non_empty_query():
    with pytest.raises(AIAssistantError):
        build_terminal_messages("   ")


def test_build_terminal_messages_includes_context():
    msgs = build_terminal_messages("list ports", terminal_context="user@host:~$ ")
    assert msgs[0]["role"] == "system"
    assert "Terminal context:" in msgs[1]["content"]
    assert "list ports" in msgs[1]["content"]


def test_ask_ai_parses_openai_compatible_response():
    body = json.dumps({"choices": [{"message": {"content": "ss -tulpn"}}]}).encode("utf-8")

    class _FakeResp(BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    cfg = AIProviderConfig(endpoint="http://localhost:11434/v1/chat/completions", model="llama3")
    with patch("urllib.request.urlopen", return_value=_FakeResp(body)):
        reply = ask_ai("show listening ports", cfg)
    assert reply == "ss -tulpn"


def test_ask_ai_rejects_non_http_scheme():
    cfg = AIProviderConfig(endpoint="file:///etc/passwd", model="llama3")
    with pytest.raises(AIAssistantError, match="http:// or https://"):
        ask_ai("hello", cfg)
