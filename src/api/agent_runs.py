from uuid import UUID
from api.sessions import Session
from services.debug_log import started_at, diagnostics, log_event
from fastapi import APIRouter, Request
from services.agent_runs import service
from services.agent_runs.schemas import Advance, BindJob, PauseRun

router = APIRouter(prefix="/conversations/{conversation_id}/agent-runs", tags=["Agent"])


@router.get("")
async def current_run(conversation_id: UUID, session: Session):
    async with session.conversations.edit(str(conversation_id)) as conversation:
        run = conversation.agent_runs.get(conversation.active_agent_run_id)
        return {"run": service.public(run) if run else None}


@router.post("/{run_id}/advance")
@diagnostics()
async def advance(conversation_id: UUID, run_id: UUID, payload: Advance, request: Request, session: Session):
    cid = str(conversation_id)
    ids = {"conversation_id": cid, "request_id": str(payload.request_id), "run_id": str(run_id)}
    started = started_at()
    log_event("agent.advance.received", **ids, prepare=lambda: dict(
        step_id=payload.receipt.step_id, row_count=len(payload.receipt.rows or []),
        status=payload.receipt.status) if payload.receipt else {})
    try:
        async with session.conversations.request(cid, str(payload.request_id)):
            async with session.conversations.edit(cid) as conversation:
                result = await service.advance(conversation=conversation, conversation_id=cid, run_id=run_id,
                    payload=payload, runtime=request.app.state.runtime, operation_jobs=session.operation_jobs, formula_jobs=session.formula_jobs)
    except Exception as error:
        log_event("agent.advance.failed", level="ERROR", **ids,
                  error=error,
                  started=started)
        raise
    log_event("agent.advance.failed" if result["status"] == "FAILED" else "agent.advance.completed",
              level={"UNKNOWN": "WARNING", "FAILED": "ERROR"}.get(result["status"], "INFO"),
              **ids, origin_request_id=result.get("origin_request_id"), status=result["status"],
              prepare=lambda: dict(group_count=len((result.get("observation") or {}).get("groups") or []),
                                   step_id=(result.get("step") or {}).get("step_id")),
              started=started)
    return result


@router.post("/{run_id}/bind")
async def bind(conversation_id: UUID, run_id: UUID, payload: BindJob, session: Session):
    async with session.conversations.edit(str(conversation_id)) as conversation:
        result = service.bind_job(conversation, run_id, payload, session.operation_jobs, session.formula_jobs, str(conversation_id))
        log_event("agent.job_bound", conversation_id=str(conversation_id), origin_request_id=result.get("origin_request_id"),
                  run_id=str(run_id), step_id=str(payload.step_id), job_id=str(payload.job_id), job_kind=payload.kind)
        return result


@router.post("/{run_id}/pause")
async def pause(conversation_id: UUID, run_id: UUID, session: Session, payload: PauseRun | None = None):
    async with session.conversations.edit(str(conversation_id)) as conversation:
        service.find_run(conversation, run_id)
        if conversation.active_agent_run_id == str(run_id):
            run = service.find_run(conversation, run_id)
            if run.status not in {"UNKNOWN", "CANCELLED", "COMPLETED", "FAILED"}:
                run.status = "PAUSED"
                run.answer = payload.message if payload and payload.message else "실행을 보류했습니다. 최신 값을 확인하고 채팅으로 이어가세요."
        return service.public(service.find_run(conversation, run_id))
