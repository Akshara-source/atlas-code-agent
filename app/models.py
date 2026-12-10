from __future__ import annotations
 
from typing import List, Literal
 
from pydantic import BaseModel, Field
 
Role = Literal["user", "assistant"] 


class ChatMessage(BaseModel):
    role: Role = Field(..., description="user/assistant")
    content: str = Field(..., description="message text")
 
 
class AskRequest(BaseModel):
    question: str = Field(..., description="latest user question")
    history: List[ChatMessage] = Field(default_factory=list, description="prior messages, oldest -> newest")
 
 
class AskResponse(BaseModel):
    answer: str = Field(..., description="final assistant answer")
    sources: List[str] = Field(default_factory=list, description="code files/methods the agent read")
    tool_calls: int = Field(0, description="number of tool calls used")
    question_id: str = Field("", description="id in logs/questions.jsonl, for /feedback")
    input_tokens: int = Field(0, description="tokens sent to Azure, all calls together")
    cached_tokens: int = Field(0, description="part of input_tokens served from the prompt cache (cheaper)")
    output_tokens: int = Field(0, description="tokens Azure wrote, including reasoning")
    reasoning_tokens: int = Field(0, description="part of output_tokens used for hidden reasoning")
    total_tokens: int = Field(0, description="input_tokens + output_tokens")
    cost_usd: float = Field(0.0, description="estimated USD for this question (prices from .env)")
 
 
class FeedbackRequest(BaseModel):
    question_id: str
    helpful: bool
    comment: str = Field("", max_length=500, description="optional reason, mainly for a thumbs down")