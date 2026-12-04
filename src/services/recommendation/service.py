import asyncio
import hashlib

from services.errors import ConflictError, NotFoundError, processing_error
from services.recommendation.analysis import generate_advice
from services.debug_log import error_details, log_event
from models.structured import dumps
from services.recommendation.schemas import AdviceRequest
from services.workspace import resolve_columns


def resolve_advice_columns(workspace: dict | None, ids: list[str] | None) -> list[str]:
    if not workspace:
        return resolve_columns(workspace, ids)
    columns = [column for column in workspace["columns"]
               if workspace.get("source_row_column_id") is None or
               str(column["column_id"]) != str(workspace["source_row_column_id"])]
    known = {str(column["column_id"]) for column in columns}
    if ids is not None:
        invalid = [key for key in ids if key not in known]
        if invalid:
            raise ValueError(f"다음 열을 현재 작업 시트에서 찾을 수 없습니다: {', '.join(invalid)}. 해당 열의 이름을 확인해 주세요.")
    return list(resolve_columns({**workspace, "columns": columns}, ids))


async def process_recommendation(
    *,
    runtime,
    repository,
    payload: AdviceRequest,
) -> dict:
    cid = str(payload.conversation_id)
    rid = str(payload.request_id)
    digest = hashlib.sha256(
        dumps(payload.model_dump(mode="json")).encode("utf-8")
    ).hexdigest()

    async with repository.edit(cid) as conversation:
        turn = next(
            (item for item in conversation.turns if item.request_id == rid),
            None,
        )
        if turn is None:
            raise NotFoundError("원래 조언 요청을 찾을 수 없습니다.")
        if turn.failure_type:
            raise turn.failure_type(turn.answer)

        previous = conversation.recommendation_hashes.get(rid)
        if previous is not None:
            if previous != digest:
                raise ConflictError(
                    "같은 요청 ID에 다른 분석 데이터가 전달됐습니다. "
                    "새 요청을 보내세요."
                )
        else:
            action = turn.ui_action or {}
            workspace = turn.request_context

            if action.get("type") != "analyze_data" or not workspace:
                raise ConflictError("전체 데이터 분석을 요청한 대화가 아닙니다.")
            if payload.column_ids != action["column_ids"]:
                raise ConflictError("요청한 분석 대상과 전달된 열이 다릅니다.")
            if (
                payload.worksheet_id != workspace["worksheet_id"]
                or payload.table_id != str(workspace["table_id"])
            ):
                raise ConflictError(
                    "요청한 작업 표와 전달된 작업 표가 다릅니다."
                )

            if workspace.get("row_start") is not None and (
                payload.row_start != workspace["row_start"] or
                (payload.range_row_count if payload.sparse else payload.row_count) != workspace["row_count"]
            ):
                raise ConflictError("요청한 분석 행 범위와 전달된 범위가 다릅니다.")

            try:
                answer = await generate_advice(
                    runtime,
                    turn.question,
                    workspace,
                    payload,
                    progress=lambda message: setattr(turn, "recommendation_progress", message),
                )
            except asyncio.CancelledError:
                turn.recommendation_progress = "요청을 중지했습니다."
                raise
            except Exception as error:
                failure = processing_error(error)
                turn.recommendation_progress = "정제 의견 생성에 실패했습니다."
                turn.answer = str(failure) + " 이번 분석에서는 셀을 변경하지 않았어."
                turn.failure_type = type(failure)
                turn.ui_action = None
                log_event("recommendation.processing_failed", level="ERROR", conversation_id=cid,
                          request_id=rid, stage="analysis", error_type=type(error).__name__,
                          cause_type=type(error.__cause__).__name__ if error.__cause__ else None,
                          error_message=str(failure), **error_details(error))
                raise type(failure)(turn.answer) from error

            turn.answer = answer
            turn.reasoning = []
            turn.ui_action = None
            conversation.recommendation_hashes[rid] = digest
            turn.recommendation_progress = "정제 의견 작성이 완료됐습니다."

        return {
            "conversation_id": cid,
            "request_id": rid,
            "answer": turn.answer,
            "reasoning": turn.reasoning,
            "ui_action": turn.ui_action,
        }
