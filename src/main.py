import asyncio
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from api.router import router
from api.sessions import SessionActivityMiddleware, TaskpaneSessions
from api.errors import service_error_response, request_validation_response, internal_error_response
from fastapi.exceptions import RequestValidationError
from repositories.conversation_repository import ConversationNotFound
from services.errors import ServiceError
from runtime import create_runtime


class TaskpaneApp(FastAPI):
    def build_middleware_stack(self):
        # 기본 ServerErrorMiddleware가 500 응답을 보내는 동안에도 세션을 보호한다.
        return SessionActivityMiddleware(super().build_middleware_stack())


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.runtime = create_runtime()
    # PoC 상태는 이 API 프로세스의 수명 동안만 유지한다.
    app.state.sessions = TaskpaneSessions()
    app.state.document_slots = asyncio.Semaphore(2)

    yield


app = TaskpaneApp(
    title="KCS Harness",
    version="0.0.1",
    lifespan=lifespan,
)

app.include_router(router)
app.mount(
    "/static",
    StaticFiles(directory=Path(__file__).resolve().parent / "static"),
    name="static",
)

app.add_exception_handler(ServiceError, service_error_response)
app.add_exception_handler(ConversationNotFound, service_error_response)

app.add_exception_handler(RequestValidationError, request_validation_response)
app.add_exception_handler(Exception, internal_error_response)
