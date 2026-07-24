"""Shared OpenAI chat client for agents / voice (gpt-4o-mini)."""

from __future__ import annotations

import json
import logging
from typing import Any, TypeVar

from pydantic import BaseModel

from config.settings import get_settings

logger = logging.getLogger("leadforge.llm")

T = TypeVar("T", bound=BaseModel)


def get_chat_llm(*, temperature: float = 0, max_tokens: int = 1024):
    """Build the app-wide ChatOpenAI client (model from settings)."""
    from langchain_openai import ChatOpenAI

    settings = get_settings()
    return ChatOpenAI(
        model=settings.OPENAI_MODEL,
        api_key=settings.OPENAI_API_KEY,
        temperature=temperature,
        max_tokens=max_tokens,
    )


async def invoke_llm_text(
    system: str,
    user: str,
    *,
    temperature: float = 0,
    max_tokens: int = 1024,
) -> str:
    """Plain text completion from OpenAI."""
    from langchain_core.messages import HumanMessage, SystemMessage

    llm = get_chat_llm(temperature=temperature, max_tokens=max_tokens)
    response = await llm.ainvoke(
        [SystemMessage(content=system), HumanMessage(content=user)]
    )
    content = response.content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
            else:
                parts.append(str(block))
        return "".join(parts)
    return str(content)


async def invoke_llm_structured(
    system: str,
    user: str,
    schema: type[T],
    *,
    temperature: float = 0,
    max_tokens: int = 1024,
) -> str:
    """
    Prefer structured JSON via the schema; fall back to raw text on failure
    so caller-side parsers can still recover.
    """
    from langchain_core.messages import HumanMessage, SystemMessage

    llm = get_chat_llm(temperature=temperature, max_tokens=max_tokens)
    messages = [SystemMessage(content=system), HumanMessage(content=user)]
    structured = llm.with_structured_output(schema)
    try:
        result: Any = await structured.ainvoke(messages)
        if isinstance(result, schema):
            return result.model_dump_json()
        if isinstance(result, dict):
            return json.dumps(result)
        if result is not None:
            return json.dumps(result)
    except Exception as exc:  # noqa: BLE001
        logger.info("structured output unavailable, using raw text: %s", exc)

    return await invoke_llm_text(
        system, user, temperature=temperature, max_tokens=max_tokens
    )
