from dataclasses import dataclass, field
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response

from repositories.conversation_repository import MemoryConversationRepository

router = APIRouter()


@dataclass
class TaskpaneSession:
    conversations: MemoryConversationRepository = field(default_factory=MemoryConversationRepository)
    operation_jobs: dict = field(default_factory=dict)
    formula_jobs: dict = field(default_factory=dict)


@router.post("/sessions")
async def create_session(request: Request, response: Response):
    session_id = str(uuid4())
    request.app.state.sessions[session_id] = TaskpaneSession()
    response.headers["Cache-Control"] = "no-store"
    return {"session_id": session_id}


async def current_session(request: Request, response: Response, x_session_id: Annotated[str | None, Header()] = None):
    session = request.app.state.sessions.get(x_session_id)
    if session is None:
        raise HTTPException(401, "작업창 세션을 확인할 수 없습니다. 작업창을 새로고침하세요.")
    response.headers["Cache-Control"] = "no-store"
    return session


Session = Annotated[TaskpaneSession, Depends(current_session)]
