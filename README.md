# Atlas CMMS Code Agent

A small web service that answers questions about how [Atlas CMMS](https://github.com/Grashjs/cmms) (an open-source maintenance management system) works. It reads a read-only copy of the Atlas CMMS source code, finds the relevant files, and replies in plain language.

## How it works

1. You ask a question (through the chat page or the API).
2. The agent searches and reads the code using four tools: find files, search text, read a file, and read a method.
3. It writes a short answer and lists the files it used.

The number of tool calls per question is limited, so answers stay fast and cheap.

## Setup

1. Install Python 3.12 or newer.
2. Install the packages: `pip install -r requirements.txt`
3. Copy `.env.example` to `.env` and fill in your keys. Never commit `.env`.
4. Set `SNAPSHOT_DIR` to the folder with your clone of the Atlas CMMS code.

## Run

```
uvicorn main:app --port 8000
```

Open http://localhost:8000 for the chat page.

## API

All calls need the header `x-key-api` with the `API_KEY` from your `.env`.

- `POST /ask` – ask a question. Returns the answer, the files used, and token cost.
- `POST /feedback` – send a thumbs up or down for an answer, with an optional comment. On the chat page, a thumbs down opens a small box to say what was wrong. Feedback is saved in `logs/questions.jsonl` so weak answers can be reviewed.
- `GET /validate` – check that the code copy can be read.

## Settings

The main ones in `.env`:

- `MAX_TOOL_CALLS` – most tool calls allowed per question.
- `RECURSION_LIMIT` – hard stop on agent steps, how many steps agent can take before langgraph stops, if its 40 langgraph stop execution at 40 and LLM answer with collected information.
- `REASONING_EFFORT` – how much the model thinks (low, medium, high).
- `SYSTEM_PROMPT_FILE` – the instructions the agent follows.

Every question and answer is saved in `logs/questions.jsonl`, with time, tool calls and cost.

