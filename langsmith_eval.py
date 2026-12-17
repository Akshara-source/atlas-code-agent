import os

from dotenv import load_dotenv

load_dotenv()  # load .env (API keys, SNAPSHOT_DIR, LANGSMITH_*) before importing the agent

from langgraph.errors import GraphRecursionError
from langsmith import Client

from app.agent_handler import extract_last_assistant
from app.codeagent import build_agent, choose_model, final_answer

client = Client()


def target(inputs: dict) -> dict:
    # Same flow as /ask in main.py: a fresh agent per question, so the tool budget resets each time.
    choice = choose_model(inputs["question"])  # same model routing as /ask
    agent, state = build_agent(model=choice.model)
    last = {"messages": [{"role": "user", "content": inputs["question"]}]}
    try:
        for last in agent.stream(last, stream_mode="values",
                                 config={"recursion_limit": int(os.getenv("RECURSION_LIMIT", 55))}):
            pass
        answer = extract_last_assistant(last)
    except GraphRecursionError:
        answer = final_answer(last["messages"], state.model_id)
    return {"answer": answer, "sources": state.sources, "tool_calls": state.tool_calls_made,
            "model": choice.model, "difficulty": choice.difficulty}


if __name__ == "__main__":
    client.evaluate(
        target,
        data="atlas-hard-questions-langsmith",
        experiment_prefix="atlas-agent-baseline",
        max_concurrency=2,
    )
