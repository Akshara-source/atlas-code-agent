"""LangChain code agent: answers questions by searching the read-only Atlas CMMS snapshot"""
from __future__ import annotations
 
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
 
from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.chat_models import init_chat_model
from langchain_core.messages import AIMessage, HumanMessage
from langchain.tools import tool
 
from app import code_access
 
load_dotenv()
 
# ---------------- config ----------------
MAX_TOOL_CALLS = int(os.getenv("MAX_TOOL_CALLS", 12))
MAX_STALLED_CALLS = int(os.getenv("MAX_STALLED_CALLS", 3))
MAX_FREE_ERRORS = int(os.getenv("MAX_FREE_ERRORS", 3))
PROJECT_DIR = Path(__file__).resolve().parents[2]
 
 
def load_system_prompt() -> str:
    """System prompt file + every feature map in map/ (the _files.md files from SKB)."""
    prompt_file = PROJECT_DIR / os.getenv("SYSTEM_PROMPT_FILE", "prompts/system_prompt.md")
    prompt = prompt_file.read_text(encoding="utf-8")
    for m in sorted((PROJECT_DIR / "map").glob("*.md")):
        prompt += f"\n\n# Feature map: {m.stem}\n\n" + m.read_text(encoding="utf-8")
    return prompt
 
 
SYSTEM_PROMPT = load_system_prompt()
 
 
@dataclass
class ToolSessionState:
    tool_calls_made: int = 0
    stalled_calls: int = 0
    free_errors: int = 0
    seen_calls: set[str] = field(default_factory=set)
    sources: list[str] = field(default_factory=list)
    model_id: str = ""
    lock: Any = field(default_factory=threading.Lock, repr=False)
 
 
def build_agent(model: Optional[str] = None):
    model_id = model or os.getenv("LLM_MODEL", "openai:gpt-5-mini")
    if ":" not in model_id:
        model_id = f"openai:{model_id}"
 
    state = ToolSessionState(model_id=model_id)
 
    def _guard(call_key: str) -> Optional[str]:
        if state.tool_calls_made >= MAX_TOOL_CALLS:
            return ("TOOL_LIMIT_REACHED: no more tool calls are allowed for this question. "
                    "Answer using what you have already read, and say what you could not check.")
        if state.stalled_calls >= MAX_STALLED_CALLS:
            return ("TOOLS_SATURATED: recent calls repeated earlier ones. "
                    "Answer using what you have already read.")
        if call_key in state.seen_calls:
            # repeated call: does not use the tool budget, only counts as stalled
            state.stalled_calls += 1
            return "ALREADY_DONE: you already made this exact call. Use the earlier result."
        state.tool_calls_made += 1
        state.seen_calls.add(call_key)
        state.stalled_calls = 0
        return None
 
    def _run(call_key: str, source: Optional[str], fn, *args) -> str:
        with state.lock:
            stop = _guard(call_key)
            if stop:
                return stop
            try:
                result = fn(*args)
                if source and source not in state.sources:
                    state.sources.append(source)
                return result
            except Exception as e:
                # failed call (e.g. wrong path): refund the budget, but only up to MAX_FREE_ERRORS per question
                if state.free_errors < MAX_FREE_ERRORS:
                    state.free_errors += 1
                    state.tool_calls_made -= 1
                    state.seen_calls.discard(call_key)
                return f"TOOL_ERROR: {e}"
 
    @tool
    def find_files(name_part: str) -> str:
        """Find files whose file name contains name_part (case-insensitive),
        e.g. 'WorkOrderController' or 'workOrder.ts'. Returns paths relative to the project root."""
        return _run(f"find:{name_part.lower()}", None, code_access.find_files, name_part)
 
    @tool
    def search_code(text: str, path_contains: str = "") -> str:
        """Search all source files for a literal text (case-insensitive).
        Returns 'path:line:code' lines. Use path_contains to limit to paths containing that text,
        e.g. path_contains='frontend/src' or 'grash/service'."""
        return _run(f"search:{text.lower()}|{path_contains.lower()}", None,
                    code_access.search_code, text, path_contains or None)
 
    @tool
    def read_method(path: str, method_name: str) -> str:
        """Read one method or class (with its annotations such as @PostMapping and @PreAuthorize)
        from a file. Use this for big files such as 'WorkOrderService.java'."""
        return _run(f"method:{path.lower()}|{method_name}", f"{path} | {method_name}",
                    code_access.read_method, path, method_name)
 
    @tool
    def read_file(path: str, from_line: int = 1, to_line: int = 200) -> str:
        """Read lines from_line..to_line of a file (with line numbers). Read small files whole;
        for big files read only the part you need. Max 120 lines per call."""
        # normalise to the range that is really returned, so equal reads give the same call key
        from_line = max(1, from_line)
        to_line = min(max(from_line, to_line), from_line + code_access.MAX_READ_LINES - 1)
        return _run(f"read:{path.lower()}|{from_line}|{to_line}", f"{path} | lines {from_line}-{to_line}",
                    code_access.read_file, path, from_line, to_line)
 
    llm = init_chat_model(model_id, reasoning_effort=os.getenv("REASONING_EFFORT", "medium"))
    agent = create_agent(
        llm,
        tools=[find_files, search_code, read_method, read_file],
        system_prompt=SYSTEM_PROMPT,
    )
    return agent, state
 
 
FINAL_ANSWER_PROMPT = (
    "STOP: the tool limit for this question is reached and no more tools are available. "
    "Write the final answer now, using only what you have already read, in the required structure. "
    "Put everything you could not check under \"Not confirmed\"."
)
 
 
def final_answer(messages: list, model_id: str) -> str:
    """When the agent hits the step limit: one last LLM call, without tools, on what was already read."""
    msgs = list(messages)
    # drop a trailing tool request that never got its tool results (the API rejects it)
    while msgs and isinstance(msgs[-1], AIMessage) and msgs[-1].tool_calls:
        msgs.pop()
    msgs = [{"role": "system", "content": SYSTEM_PROMPT}] + msgs + [HumanMessage(FINAL_ANSWER_PROMPT)]
    reply = init_chat_model(model_id, reasoning_effort=os.getenv("REASONING_EFFORT", "medium")).invoke(msgs)
    text = reply.content
    if isinstance(text, list):
        text = "".join(b.get("text", "") for b in text if isinstance(b, dict))
    return str(text) or "[no content]"