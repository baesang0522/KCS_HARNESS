from dataclasses import dataclass, field
from time import monotonic
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from repositories.conversation_repository import MemoryConversationRepository
from services.debug_log import diagnostics

router = APIRouter()
IDLE_SECONDS = 24 * 60 * 60


@dataclass
class TaskpaneSession:
    conversations: MemoryConversationRepository = field(default_factory=MemoryConversationRepository)
    operation_jobs: dict = field(default_factory=dict)
    formula_jobs: dict = field(default_factory=dict)
    last_activity: float = field(default_factory=monotonic)
    active_requests: int = 0


class TaskpaneSessions:
    def __init__(self):
        self._sessions: dict[str, TaskpaneSession] = {}

    def create(self):
        now = monotonic()
        for key, session in list(self._sessions.items()):
            if not session.active_requests and now - session.last_activity >= IDLE_SECONDS:
                del self._sessions[key]
        session_id = str(uuid4())
        self._sessions[session_id] = TaskpaneSession(last_activity=now)
        return session_id

    def get(self, session_id):
        return self._sessions.get(session_id)


class SessionActivityMiddleware:
    """FastAPI가 current_session 호출 전에 요청 본문을 읽는 동안에도 세션을 보존한다."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        session_id = request.headers.get("x-session-id")
        session = request.app.state.sessions.get(session_id) if session_id else None
        if session is None:
            return await self.app(scope, receive, send)

        session.active_requests += 1
        try:
            async with diagnostics():
                await self.app(scope, receive, send)
        finally:
            session.active_requests -= 1
            session.last_activity = monotonic()


@router.post("/sessions")
async def create_session(request: Request, response: Response):
    session_id = request.app.state.sessions.create()
    response.headers["Cache-Control"] = "no-store"
    return {"session_id": session_id}


async def current_session(request: Request, response: Response, x_session_id: Annotated[str | None, Header()] = None):
    session = request.app.state.sessions.get(x_session_id)
    if session is None:
        raise HTTPException(401, "작업창 세션을 확인할 수 없습니다. 작업창을 새로고침하세요.")
    response.headers["Cache-Control"] = "no-store"
    return session


Session = Annotated[TaskpaneSession, Depends(current_session)]
