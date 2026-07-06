import os
import time
from collections import defaultdict, deque

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.templating import Jinja2Templates
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator
from typing import List, Dict

from ai_engine import analyze_mcq_results, chat_with_maa, generate_insights

app = FastAPI(title="Maa - Mental Wellness Companion")

# ----------------------------------------------------------------------------
# Abuse caps (the app is intentionally public / no-login, so these bound the
# blast radius rather than gate access).
# ----------------------------------------------------------------------------
RATE_LIMIT = int(os.getenv("RATE_LIMIT", "20"))        # requests per window, per IP
RATE_WINDOW = int(os.getenv("RATE_WINDOW", "60"))      # seconds
MAX_BODY = int(os.getenv("MAX_BODY_BYTES", str(256 * 1024)))  # 256 KB request cap

# In-memory per-IP counters. Correct on Render's free tier because it runs a
# single instance (no horizontal scaling); state resets on cold-start, which is
# acceptable for a demo.
_hits: Dict[str, deque] = defaultdict(deque)


def _client_ip(request: Request) -> str:
    # Behind Render's proxy the real client IP is in X-Forwarded-For; request.client
    # would be the proxy (i.e. everyone shares one IP -> a global limit).
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


@app.middleware("http")
async def guard(request: Request, call_next):
    if request.url.path.startswith("/api/"):
        # 1) Reject oversized bodies before they are parsed into memory.
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > MAX_BODY:
            return JSONResponse(status_code=413, content={"detail": "Request too large."})

        # 2) Per-IP sliding-window rate limit.
        ip = _client_ip(request)
        now = time.time()
        dq = _hits[ip]
        while dq and dq[0] <= now - RATE_WINDOW:
            dq.popleft()
        if len(dq) >= RATE_LIMIT:
            retry = int(RATE_WINDOW - (now - dq[0])) + 1
            return JSONResponse(
                status_code=429,
                content={"detail": "Beta, slow down a little — too many requests. Try again in a moment."},
                headers={"Retry-After": str(retry)},
            )
        dq.append(now)

        # Cheap memory hygiene: drop emptied buckets if the table grows large.
        if len(_hits) > 5000:
            for k in [k for k, v in list(_hits.items()) if not v]:
                _hits.pop(k, None)

    return await call_next(request)


# CORS: no cookies/auth are used, so credentials are off. Origins are configurable;
# default is open ("*") because this is a public demo.
_origins = os.getenv("ALLOWED_ORIGINS", "*")
allow_origins = ["*"] if _origins.strip() == "*" else [o.strip() for o in _origins.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=allow_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

templates = Jinja2Templates(directory="templates")

# ----------------------------------------------------------------------------
# Input caps / sanitisation
# ----------------------------------------------------------------------------
MAX_HISTORY = 80            # most-recent kept; far above a normal session, so no quality decay
MAX_MSG_CONTENT = 4000      # per-message char cap


def _sanitize_history(v: List[Dict[str, str]]) -> List[Dict[str, str]]:
    v = v[-MAX_HISTORY:]    # keep the most recent turns -> preserves context, bounds tokens
    out = []
    for item in v:
        if not isinstance(item, dict):
            continue
        out.append({
            "role": str(item.get("role", ""))[:20],
            "content": str(item.get("content", ""))[:MAX_MSG_CONTENT],
        })
    return out


def _sanitize_profile(v: Dict[str, str]) -> Dict[str, str]:
    return {str(k)[:20]: str(val)[:40] for k, val in list((v or {}).items())[:8]}


class MCQRequest(BaseModel):
    answers: List[str] = Field(..., max_length=8)
    profile: Dict[str, str] = Field(default_factory=dict)

    @field_validator("answers")
    @classmethod
    def _cap_answers(cls, v):
        return [str(a)[:200] for a in v]

    @field_validator("profile")
    @classmethod
    def _cap_profile(cls, v):
        return _sanitize_profile(v)


class MCQResponse(BaseModel):
    mood: str
    maa_initial_message: str


class ChatRequest(BaseModel):
    message: str = Field(..., max_length=1000)
    context: str = Field(..., max_length=50)
    profile: Dict[str, str] = Field(default_factory=dict)
    history: List[Dict[str, str]] = Field(default_factory=list)

    @field_validator("history")
    @classmethod
    def _cap_history(cls, v):
        return _sanitize_history(v)

    @field_validator("profile")
    @classmethod
    def _cap_profile(cls, v):
        return _sanitize_profile(v)


class ChatResponse(BaseModel):
    reply: str


class InsightsRequest(BaseModel):
    history: List[Dict[str, str]] = Field(default_factory=list)
    profile: Dict[str, str] = Field(default_factory=dict)

    @field_validator("history")
    @classmethod
    def _cap_history(cls, v):
        return _sanitize_history(v)

    @field_validator("profile")
    @classmethod
    def _cap_profile(cls, v):
        return _sanitize_profile(v)


class InsightsResponse(BaseModel):
    hidden_triggers: List[str]
    cognitive_distortions: List[str]
    emotional_pattern: str
    wellness_score: int
    action_plan: List[str]


@app.get("/", response_class=HTMLResponse)
async def serve_index(request: Request) -> HTMLResponse:
    """Serves the main frontend index.html template."""
    return templates.TemplateResponse(request=request, name="index.html", context={"request": request})


@app.post("/api/mcq-submit", response_model=MCQResponse)
async def submit_mcq(request_data: MCQRequest) -> MCQResponse:
    """Analyzes MCQ answers to determine initial mood and get the companion's reaction."""
    mood, maa_initial_message = await analyze_mcq_results(request_data.answers, request_data.profile)
    return MCQResponse(mood=mood, maa_initial_message=maa_initial_message)


@app.post("/api/chat", response_model=ChatResponse)
async def chat(request_data: ChatRequest) -> ChatResponse:
    """Chats with the user as their chosen companion, maintaining emotional context."""
    reply = await chat_with_maa(request_data.message, request_data.context, request_data.history, request_data.profile)
    return ChatResponse(reply=reply)


@app.post("/api/insights", response_model=InsightsResponse)
async def insights(request_data: InsightsRequest) -> InsightsResponse:
    """Analyzes the chat history to uncover hidden stress triggers and emotional patterns."""
    result = await generate_insights(request_data.history, request_data.profile)
    return InsightsResponse(**result)
