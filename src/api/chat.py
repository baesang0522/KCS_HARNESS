from uuid import UUID

from fastapi import APIRouter, Request

from api.sessions import Session
from api.schemas import ChatRequest, ChatResponse
from repositories.conversation_repository import to_messages
from services.chat.service import process_chat, workflow_snapshot
from services.debug_log import started_at, diagnostics, log_event as log_chat
from services.recommendation.schemas import AdviceRequest
from services.recommendation.service import process_recommendation

router = APIRouter()


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.post("/conversations")
async def create_conversation(session: Session):
    return {"conversation_id": await session.conversations.create()}


@router.get("/conversations/{conversation_id}")
async def read_conversation(conversation_id: UUID, session: Session):
    cid = str(conversation_id)
    async with session.conversations.edit(cid) as conversation:
        return {
            "conversation_id": cid,
            "messages": to_messages(conversation.turns),
            "workflow": workflow_snapshot(
                conversation.workflow, session.formula_jobs,
            ),
        }


@router.post("/chat", response_model=ChatResponse)
@diagnostics()
async def chat(payload: ChatRequest, request: Request, session: Session):
    ids = {
        "conversation_id": str(payload.conversation_id),
        "request_id": str(payload.request_id),
    }
    workspace = (
        payload.workspace.model_dump(mode="json")
        if payload.workspace else None
    )
    started = started_at()

    log_chat(
        "chat.received",
        **ids,
        row_count=workspace.get("row_count") if workspace else None,
        task_type=workspace.get("task_type") if workspace else None,
    )

    try:
        async with session.conversations.request(
            ids["conversation_id"], ids["request_id"]
        ):
            result = await process_chat(
                runtime=request.app.state.runtime,
                repository=session.conversations,
                formula_jobs=session.formula_jobs,
                operation_jobs=session.operation_jobs,
                conversation_id=ids["conversation_id"],
                request_id=ids["request_id"],
                message=payload.message,
                workspace=workspace,
                review_sheets=[item.model_dump(mode="json") for item in payload.review_sheets],
                advice_requested=payload.advice_requested,
                formula_question=payload.formula_question.model_dump() if payload.formula_question else None,
            )
    except Exception as error:
        log_chat(
            "chat.failed",
            level="ERROR",
            **ids,
            error=error,
            started=started,
        )
        raise

    log_chat(
        "chat.completed",
        **ids,
        started=started,
    )
    return result


@router.get("/conversations/{conversation_id}/requests/{request_id}/recommendation-progress")
async def recommendation_progress(conversation_id: UUID, request_id: UUID, session: Session):
    return {"message": session.conversations.recommendation_progress(
        str(conversation_id), str(request_id),
    )}


@router.post("/chat/recommendation", response_model=ChatResponse)
@diagnostics()
async def recommendation(payload: AdviceRequest, request: Request, session: Session):
    ids = {
        "conversation_id": str(payload.conversation_id),
        "request_id": str(payload.request_id),
    }
    started = started_at()

    log_chat(
        "recommendation.received",
        **ids,
        column_count=len(payload.column_ids),
        row_count=len(payload.rows),
    )

    try:
        async with session.conversations.request(
            ids["conversation_id"], ids["request_id"]
        ):
            result = await process_recommendation(
                runtime=request.app.state.runtime,
                repository=session.conversations,
                payload=payload,
            )
    except Exception as error:
        log_chat(
            "recommendation.failed",
            level="ERROR",
            **ids,
            error=error,
            started=started,
        )
        raise

    log_chat(
        "recommendation.completed",
        **ids,
        started=started,
    )
    return result


@router.post("/conversations/{conversation_id}/requests/{request_id}/cancel")
async def cancel_chat(conversation_id: UUID, request_id: UUID, session: Session):
    result = session.conversations.cancel_request(
        str(conversation_id), str(request_id)
    )
    job = session.formula_jobs.get(str(request_id))
    if (
        job is not None and job.source.conversation_id == conversation_id
        and job.approved_preview_id is None
        and job.status in {"CREATED", "PLANNING", "PREVIEW_READY", "NEEDS_INPUT"}
    ):
        job.status = "FAILED"
        job.error = "사용자가 수식 계획 생성을 중지했습니다."
        job.preview = None
    return result
