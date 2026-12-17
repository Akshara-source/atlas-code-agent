import logging
import os
import time
from contextlib import asynccontextmanager
 
from dotenv import load_dotenv
 
load_dotenv() # load env variables, before other import
 
from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import APIKeyHeader
from langgraph.errors import GraphRecursionError
from starlette.concurrency import run_in_threadpool
 
from langchain_core.callbacks import get_usage_metadata_callback

from app.agent_handler import (estimate_cost, extract_last_assistant, history_plus_question, log_feedback,
                               log_question, sum_token_usage, token_breakdown)
from app.code_access import can_access_snapshot
from app.codeagent import build_agent, choose_model, final_answer
from app.models import AskRequest, AskResponse, FeedbackRequest
from pathlib import Path
from fastapi.responses import FileResponse
 
logger = logging.getLogger("code_agent_api") #python logger
logging.basicConfig(level=logging.INFO)
 
API_KEY = os.getenv("API_KEY")
if not API_KEY:
    raise RuntimeError("API_KEY is not set in .env")
 
 
@asynccontextmanager
async def lifespan(app: FastAPI):
    ok, err = can_access_snapshot()
    if not ok:
        raise RuntimeError(err)
    logger.info("API ready.")
    yield
 
app = FastAPI(title="Atlas CMMS Code Agent API", version="0.1.0", lifespan=lifespan)
header_scheme = APIKeyHeader(name="x-key-api")
 
 
def check_key(key: str = Depends(header_scheme)) -> None:
    if key != API_KEY:
        raise HTTPException(status_code=401, detail="Unauthorized")
 
 
#  Validate endpoint 
@app.get("/validate", dependencies=[Depends(check_key)])
def validate_connection():
    ok, err = can_access_snapshot()
    if not ok:
        raise HTTPException(status_code=500, detail={"snapshot": "failed", "error": err})
    return {"connection": "successful"}
 
 
#  ask endpoint 
@app.post("/ask", response_model=AskResponse, dependencies=[Depends(check_key)])
async def ask(req: AskRequest) -> AskResponse:
    if len(req.question.strip()) > int(os.getenv("MAX_QUESTION_LENGTH", 5000)):
        raise HTTPException(status_code=400, detail="Question too long")
 
    messages = history_plus_question(req.history, req.question)

 
    usage_cb = None
    final_msgs: list = []  
    state = None
    choice = None
 
    def _invoke() -> str:
        nonlocal usage_cb, final_msgs, state, choice
        with get_usage_metadata_callback() as cb: # callback to collect token usage (judge + agent)
            usage_cb = cb
            # Model routing: a quick judge call decides easy (small model) or hard (bigger model)
            choice = choose_model(req.question, req.history)
            agent, state = build_agent(model=choice.model)
            last = {"messages": messages} # {role: "user", content: req.question}
            try:
                #execute agent.wait for final result with recurssion limit
                for last in agent.stream({"messages": messages}, stream_mode="values",
                                         config={"recursion_limit": int(os.getenv("RECURSION_LIMIT", 40))}):
                    pass
                final_msgs = last["messages"]
                return extract_last_assistant(last)
            except GraphRecursionError:
                logger.warning("Step limit reached; writing the answer from what was already read")
                final_msgs = last["messages"]
                return final_answer(last["messages"], state.model_id)
 
    started = time.time()
    try:
        answer = await run_in_threadpool(_invoke)
    except Exception as e:
        logger.exception("Agent invoke failed")
        raise HTTPException(status_code=500, detail=f"Agent failed: {e}")
 
    usage_by_model = usage_cb.usage_metadata if usage_cb else {}
    tokens = sum_token_usage(usage_by_model)
    tokens["cost_usd"] = estimate_cost(tokens, usage_by_model)
    route = {"model": choice.model, "difficulty": choice.difficulty, "judge_reply": choice.judge_reply}
    logger.info("Model routing: %s -> %s", choice.difficulty, choice.model)
    qid = log_question(req.question, answer, state.sources, state.tool_calls_made, time.time() - started,
                       tokens, extra={**token_breakdown(final_msgs), **route})
    return AskResponse(answer=answer, sources=state.sources, tool_calls=state.tool_calls_made,
                       question_id=qid, model=choice.model, difficulty=choice.difficulty, **tokens)

 
 
#  Feedback (thumbs up/down)
@app.post("/feedback", dependencies=[Depends(check_key)])
def feedback(req: FeedbackRequest):
    log_feedback(req.question_id, req.helpful, req.comment)
    return {"status": "saved"}


#  Chat page 
STATIC_DIR = Path(__file__).resolve().parent / "static"
 
 
@app.get("/", include_in_schema=False)
def chat_page():
    return FileResponse(STATIC_DIR / "index.html")


