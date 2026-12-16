from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Query
from api.sessions import Session
from services.debug_log import job_event
from services import write_recovery as service

router = APIRouter(prefix="/write-recovery", tags=["write-recovery"])
Kind = Literal["operation", "formula"]


@router.get("")
async def pending(conversation_id: UUID, session: Session, worksheet_id: str | None = None, table_id: str | None = None, job_id: list[UUID] = Query(default=[]), all_workspaces: bool = False):
    async with session.conversations.edit(str(conversation_id)):
        result = []
        for kind, jobs in (("operation", session.operation_jobs), ("formula", session.formula_jobs)):
            for job in jobs.values():
                requested = getattr(job.source, kind + "_job_id") in job_id
                same_table = worksheet_id is not None and job.source.worksheet_id == worksheet_id and job.source.table_id == table_id
                if job.status in {"APPLYING", "UNKNOWN"}:
                    if all_workspaces or requested or same_table or job.source.conversation_id == conversation_id:
                        result.append(service.public(job, kind))
                elif requested and job.status in {"APPLIED", "NOT_APPLIED"}:
                    result.append(service.public(job, kind))
        return result


@router.put("/{kind}/{job_id}/evidence")
async def evidence(kind: Kind, job_id: UUID, conversation_id: UUID, payload: service.WriteEvidence, session: Session):
    async with session.conversations.edit(str(conversation_id)):
        job = service.find(session, kind, job_id, conversation_id)
        with job_event("write_recovery.evidence", job.source, kind, block_count=len(payload.blocks)) as event:
            service.save_evidence(job, kind, payload)
            event["status"] = job.status
            return service.public(job, kind)


@router.post("/{kind}/{job_id}/check")
async def check(kind: Kind, job_id: UUID, conversation_id: UUID, payload: service.WriteObservation, session: Session):
    async with session.conversations.edit(str(conversation_id)):
        job = service.find(session, kind, job_id, conversation_id)
        with job_event("write_recovery.check", job.source, kind, previous_status=job.status,
                       method="user" if payload.conclusion else "comparison") as event:
            result = service.recover(job, kind, payload)
            event.update(status=job.status, conclusion=job.write_checks[-1]["result"] if job.write_checks else None)
            return result
