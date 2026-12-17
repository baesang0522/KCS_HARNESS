from uuid import UUID

from fastapi import APIRouter, Request

from api.sessions import Session
from services.documents.schemas import DocumentWorkspace
from services.investigation.schemas import ExtractConditions, SaveInvestigation, SaveReview
from services.investigation.service import bind_investigation, public_investigation, save_investigation, save_review
from services.investigation.extraction import extract_conditions
from services.debug_log import started_at, diagnostics, log_event, remember

router = APIRouter(prefix="/conversations/{conversation_id}/investigation", tags=["investigation"])


@router.get("")
async def read_investigation(conversation_id: UUID, session: Session):
    state = session.conversations.investigation_snapshot(str(conversation_id))
    return public_investigation(state)


@router.put("")
async def update_investigation(conversation_id: UUID, payload: SaveInvestigation, session: Session):
    async with session.conversations.edit(str(conversation_id)) as conversation:
        return public_investigation(save_investigation(conversation, payload))


@router.post("/extractions/{request_id}")
@diagnostics()
async def read_conditions(conversation_id: UUID, request_id: UUID, payload: ExtractConditions, request: Request, session: Session):
    repository = session.conversations
    cid, rid = str(conversation_id), str(request_id)
    ids = dict(conversation_id=cid, request_id=rid, document_id=str(payload.document_id))
    started = started_at()
    remember(ids=ids)
    log_event("pdf.extraction.received", **ids)
    try:
        async with repository.request(cid, rid):
            async with repository.edit(cid) as conversation:
                result = public_investigation(await extract_conditions(conversation, payload, request.app.state.runtime, rid))
    except Exception as error:
        log_event("pdf.extraction.failed", level="ERROR", **ids, error=error,
                  started=started)
        raise
    log_event("pdf.extraction.completed", **ids, started=started,
              prepare=lambda: dict(conditions=len(result["conditions"])))
    return result


@router.put("/workspace")
async def bind_workspace(conversation_id: UUID, payload: DocumentWorkspace, session: Session):
    async with session.conversations.edit(str(conversation_id)) as conversation:
        return public_investigation(bind_investigation(conversation, payload))


@router.put("/reviews/{document_id}")
async def update_review(conversation_id: UUID, document_id: UUID, payload: SaveReview, session: Session):
    async with session.conversations.edit(str(conversation_id)) as conversation:
        return public_investigation(save_review(conversation, str(document_id), payload))
