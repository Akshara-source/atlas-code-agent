import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
 
from app.models import ChatMessage
 
LOG_FILE = Path(__file__).resolve().parents[1] / os.getenv("QUESTION_LOG", "logs/questions.jsonl")
 
 
def history_plus_question(history: List[ChatMessage], question: str) -> List[Dict[str, str]]:
    msgs: List[Dict[str, str]] = [{"role": m.role, "content": m.content} for m in history]
    max_q = int(os.getenv("MAX_QUESTIONS_HISTORY", "4"))
    max_q = 8 if max_q == 0 else max_q * 2
    if len(msgs) > max_q:
        msgs = msgs[-max_q:]
    msgs.append({"role": "user", "content": question})
    return msgs
 
 
def extract_last_assistant(result: dict) -> str:
    try:
        last = result["messages"][-1]
        text = last.content
        if isinstance(text, list):  # some models return content blocks
            text = "".join(b.get("text", "") for b in text if isinstance(b, dict))
        return str(text) if text else "[no content]"
    except Exception:
        return "[no content]"
 
 
def sum_token_usage(usage_by_model: Dict[str, Any]) -> Dict[str, int]:
    
    t = dict(input_tokens=0, cached_tokens=0, output_tokens=0, reasoning_tokens=0, total_tokens=0)
    for u in usage_by_model.values():
        t["input_tokens"] += u.get("input_tokens", 0)
        t["output_tokens"] += u.get("output_tokens", 0)
        t["total_tokens"] += u.get("total_tokens", 0)
        t["cached_tokens"] += (u.get("input_token_details") or {}).get("cache_read", 0)
        t["reasoning_tokens"] += (u.get("output_token_details") or {}).get("reasoning", 0)
    return t
 
 
def log_question(question: str, answer: str, sources: List[str], tool_calls: int, seconds: float,
                 tokens: Dict[str, Any], extra: Optional[Dict[str, Any]] = None) -> str:
    """Append one line per question to logs/questions.jsonl; returns the question id."""
    qid = uuid.uuid4().hex[:12]
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps({
            "id": qid, "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "question": question, "answer": answer, "sources": sources,
            "tool_calls": tool_calls, "seconds": round(seconds, 1), **tokens, **(extra or {}),
        }, ensure_ascii=False) + "\n")
    return qid
 
 
def log_feedback(question_id: str, helpful: bool, comment: str) -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"feedback_for": question_id, "helpful": helpful, "comment": comment},
                           ensure_ascii=False) + "\n")

# USD per 1M tokens: (input, cached input, output). Used when a question touches several models.
MODEL_PRICES = {
    "claude-haiku-5-5": (0.10, 0.01, 0.50),
    "claude-sonnet-5-5": (2.00, 0.10, 10.00),
    "claude-opus-5-5": (4.00, 0.20, 20.00),
}


def _env_prices() -> tuple:
    return (float(os.getenv("PRICE_INPUT_PER_M", "0")), float(os.getenv("PRICE_CACHED_PER_M", "0")),
            float(os.getenv("PRICE_OUTPUT_PER_M", "0")))


def _cost(t: Dict[str, int], prices: tuple) -> float:
    p_in, p_cached, p_out = prices
    uncached = t["input_tokens"] - t["cached_tokens"]   # input_tokens already includes cached tokens
    return (uncached * p_in + t["cached_tokens"] * p_cached + t["output_tokens"] * p_out) / 1_000_000


def estimate_cost(t: Dict[str, int], usage_by_model: Optional[Dict[str, Any]] = None) -> float:
    """USD for one question. Known Claude models use MODEL_PRICES; any other model uses the
    PRICE_*_PER_M values from .env. Cache writes are counted as normal input (a small undercount)."""
    if not usage_by_model:
        return round(_cost(t, _env_prices()), 5)
    total = 0.0
    for model_name, usage in usage_by_model.items():
        prices = next((p for name, p in MODEL_PRICES.items() if name in model_name), _env_prices())
        total += _cost(sum_token_usage({model_name: usage}), prices)
    return round(total, 5)
 

def token_breakdown(messages: list) -> Dict[str, Any]:
    
    return {
        "input_per_call": [m.usage_metadata.get("input_tokens", 0)
                           for m in messages if getattr(m, "usage_metadata", None)],
        "tool_output_chars": sum(len(str(m.content)) for m in messages if getattr(m, "type", "") == "tool"),
    }