from collections.abc import MutableMapping
from dataclasses import dataclass
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response

from repositories.conversation_repository import MemoryConversationRepository
from repositories.session_records import SessionRecords

router = APIRouter()


@dataclass
class TaskpaneSession:
    conversations: MemoryConversationRepository
    operation_jobs: MutableMapping
    formula_jobs: MutableMapping


class TaskpaneSessions:
    def __init__(self):
        self.ids = set()
        self.conversations = {}
        self.operation_jobs = {}
        self.formula_jobs = {}

    def create(self):
        session_id = str(uuid4())
        self.ids.add(session_id)
        return session_id

    def get(self, session_id):
        if session_id in self.ids:
            return TaskpaneSession(
                MemoryConversationRepository(SessionRecords(self.conversations, session_id)),
                SessionRecords(self.operation_jobs, session_id),
                SessionRecords(self.formula_jobs, session_id),
            )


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
