"""Pick the model for a question before the agent is built.

One quick, cheap call to a small "judge" model asks: is this question easy or hard?
- easy -> EASY_MODEL (default Claude Haiku 5.5)
- hard -> HARD_MODEL (default Claude Sonnet 5.5)
If the judge fails, times out, or answers anything else, we use HARD_MODEL (the safe choice).

Turn it off with MODEL_ROUTING=off in .env; then every question uses LLM_MODEL as before.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from functools import lru_cache
from typing import List

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model

from app.models import ChatMessage

load_dotenv()
logger = logging.getLogger("code_agent_api")

JUDGE_PROMPT = """You decide how hard a question about the Atlas CMMS maintenance software is to answer.
An assistant will answer it by searching the software's source code.

Reply "easy" when the answer is one simple fact, for example:
- what a term, field or screen means ("what is a work order?", "what does primary worker mean?")
- where a single option or page is ("where do I turn on auto-assign?")
- simple steps for one action ("how do I add a meter?")
- a follow-up that only rewrites an earlier answer ("make it shorter", "say it in steps")
- a greeting, or a question that is not about Atlas CMMS at all

Reply "hard" when the answer needs reasoning across several parts of the software, for example:
- why something fails or is blocked ("why can't I create a work order?", an error message)
- what happens when / what triggers something, rules, permissions, plan limits
- the difference between two things, or a question with several parts
- a question about more than one feature

When unsure, reply "hard".
Reply with exactly one word: easy or hard."""


@dataclass
class ModelChoice:
    model: str        # model id passed to build_agent, e.g. "anthropic:claude-haiku-5-5"
    difficulty: str   # "easy", "hard", or "default" when routing is off
    judge_reply: str  # what the judge said (or the error), for the log


DEFAULT_MODEL = "anthropic:claude-haiku-5-5"


def resolve_model_id(name: str | None) -> str:
    """Turn a model name from .env into a LangChain model id. This agent only runs on Anthropic:
    a bare name like "claude-haiku-5-5" becomes "anthropic:claude-haiku-5-5", empty means
    DEFAULT_MODEL, and any other provider ("openai:...") is refused with a clear error."""
    name = (name or "").strip() or DEFAULT_MODEL
    if ":" not in name:
        name = f"anthropic:{name}"
    provider, model = name.split(":", 1)
    if provider.lower() != "anthropic" or not model.startswith("claude-"):
        raise ValueError(f"Only Anthropic models are supported, got '{name}'. "
                         "Use a name like anthropic:claude-haiku-5-5 in .env.")
    return name


def routing_enabled() -> bool:
    return os.getenv("MODEL_ROUTING", "on").strip().lower() in ("on", "true", "1", "yes")


@lru_cache(maxsize=1)
def _judge():
    return init_chat_model(
        resolve_model_id(os.getenv("JUDGE_MODEL", DEFAULT_MODEL)),
        reasoning_effort="low",   # a one-word answer needs little thinking
        max_tokens=1024,          # room for a short thought plus the word
        timeout=float(os.getenv("JUDGE_TIMEOUT_SECONDS", 10)),
        max_retries=1,
    )


def _text(content) -> str:
    if isinstance(content, list):  # content blocks (thinking + text)
        return "".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return str(content or "")


def _judge_input(question: str, history: List[ChatMessage]) -> str:
    previous = next((m.content for m in reversed(history) if m.role == "user"), "")
    if previous:  # follow-ups like "and for assets?" need the earlier question
        return f"Earlier question: {previous[:500]}\nNew question: {question}"
    return f"Question: {question}"


def parse_difficulty(reply: str) -> str:
    """'easy' only when the judge clearly said easy; anything else counts as hard."""
    word = reply.strip().strip(".!\"'`*").lower()
    return "easy" if word == "easy" else "hard"


def choose_model(question: str, history: List[ChatMessage] | None = None) -> ModelChoice:
    if not routing_enabled():
        return ModelChoice(resolve_model_id(os.getenv("LLM_MODEL")), "default", "")

    easy_model = resolve_model_id(os.getenv("EASY_MODEL", "anthropic:claude-haiku-5-5"))
    hard_model = resolve_model_id(os.getenv("HARD_MODEL", "anthropic:claude-sonnet-5-5"))
    try:
        reply = _text(_judge().invoke([
            {"role": "system", "content": JUDGE_PROMPT},
            {"role": "user", "content": _judge_input(question, history or [])},
        ]).content)
    except Exception as e:  # judge down or slow: use the stronger model
        logger.warning("Difficulty judge failed, using the hard model: %s", e)
        return ModelChoice(hard_model, "hard", f"judge error: {type(e).__name__}")

    difficulty = parse_difficulty(reply)
    return ModelChoice(easy_model if difficulty == "easy" else hard_model, difficulty, reply.strip()[:40])
