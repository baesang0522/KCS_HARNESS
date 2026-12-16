from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from repositories.session_records import total_records
from services.errors import ConflictError, NotFoundError
from services.operations.schemas import (
    ColumnId,
    Operation,
    OperationRequest,
    Row,
    StrictModel,
    TaskType, RowScope,
)
from services.operations.service import execute

EXECUTION_HISTORY_LIMIT = 10

JobStatus = Literal[
    "CREATED",
    "PREVIEW_READY",
    "APPLYING",
    "APPLIED",
    "NO_CHANGE",
    "CANCELLED",
    "FAILED",
    "UNKNOWN",
    "NOT_APPLIED",
]


class CreateOperationJob(StrictModel):
    operation_job_id: UUID
    conversation_id: UUID
    origin_request_id: UUID | None = None
    workspace_id: UUID
    worksheet_id: ColumnId
    table_id: ColumnId
    task_type: TaskType
    row_start: int = Field(ge=0, lt=1048576)
    row_count: int = Field(ge=1, le=400000)
    operation: Operation
    model_spec_column_id: ColumnId | None = None
    row_filter: RowScope | None = None

    @model_validator(mode="after")
    def validate_scope(self):
        self.operation.validate_ready()
        if (self.operation.condition or self.operation.kind == "dimensions") and self.operation.condition_scope == "all" and self.row_filter is not None:
            raise ValueError("전체 범위 요청에는 기존 행 필터를 적용하지 않습니다.")
        if self.row_start + self.row_count > 1048576:
            raise ValueError("처리 범위가 Excel 행 경계를 벗어납니다.")
        if len(self.model_dump_json().encode("utf-8")) > 262144:
            # 작업의 설정 용량. 현재는 메모리에 저장하기 때문에 너무 커지면 금방참 ㅇㅇ
            raise ValueError(
                "실행 설정은 최대 256KiB 입니다. 매핑을 나누어 실행하세요. "
            )
        return self


class OutputPlacement(StrictModel):
    score_column_id: ColumnId | None = None
    mode: Literal["new", "existing"] = "new"
    column_id: ColumnId | None = None
    anchor: ColumnId | None = None
    side: Literal["before", "after"] = "after"
    name: str = Field(default="결과", min_length=1, max_length=200)

    @model_validator(mode="after")
    def validate_destination(self):
        if self.score_column_id and (self.mode != "existing" or self.score_column_id == self.column_id):
            raise ValueError("유사도 점수는 그룹명과 다른 기존 열이어야 합니다.")
        if self.mode == "existing":
            if not self.column_id:
                raise ValueError("결과를 반영할 기존 열을 선택하세요.")
        elif not self.anchor or self.column_id is not None:
            raise ValueError("새 결과 열의 위치를 선택하세요.")
        return self


class JobUpdate(StrictModel):
    error_message: str | None = None
    status: Literal[
        "PREVIEW_READY",
        "APPLIED",
        "NO_CHANGE",
        "CANCELLED",
        "FAILED",
        "UNKNOWN",
    ]
    result_column_ids: list[ColumnId] = Field(default_factory=list, max_length=100,)

    @model_validator(mode="after")
    def validate_result(self):
        if (self.status == "APPLIED") != bool(self.result_column_ids):
            raise ValueError("적용 완료일 때만 결과 열 ID가 필요합니다.")
        if len(set(self.result_column_ids)) != len(self.result_column_ids):
            raise ValueError("결과 열 ID가 중복되었습니다.")
        return self


class JobPreview(StrictModel):
    selected_count: int | None = Field(default=None, ge=1, le=400000)
    rows: list[Row] = Field(min_length=1, max_length=400000)


class OperationJob(StrictModel):
    model_references: list[dict] | None = None
    supplier_references: list[dict] | None = None
    write_evidence: dict | None = None
    write_checks: list[dict] = Field(default_factory=list)
    source: CreateOperationJob
    selected_count: int | None = Field(default=None, ge=1, le=400000)
    status: JobStatus = "CREATED"
    output: OutputPlacement | None = None
    result_column_ids: list[ColumnId] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


def find_job(jobs: dict, job_id:UUID, conversation_id: UUID) -> OperationJob:
    job = jobs.get(str(job_id))

    if job is None or job.source.conversation_id != conversation_id:
        raise NotFoundError(
            "정제 실행 기록이 없습니다. "
            "현재는 서버 재시작 후에 새로 작업을 시작하셔야 합니다."
        )
    return job


def create_job(source: CreateOperationJob, jobs: dict, supplier_references=None, model_references=None) -> OperationJob:
    if source.operation.extraction_mode == "pdf" and not model_references:
        raise ConflictError("확인한 PDF 모델명 목록이 필요합니다.")
    if source.operation.kind == "match_suppliers" and not supplier_references:
        raise ConflictError("확인한 기준 거래처 목록이 필요합니다.")
    key = str(source.operation_job_id)
    if key in jobs:
        if jobs[key].source != source or jobs[key].supplier_references != supplier_references or jobs[key].model_references != model_references:
            raise ConflictError("같은 실행 ID에 다른 설정이 전달됐습니다.")
        return jobs[key]

    if total_records(jobs) >= 100:
        raise ConflictError("서버의 정제 실행 기록 100개 제한에 도달했습니다.")

    jobs[key] = OperationJob(source=source.model_copy(deep=True), supplier_references=supplier_references, model_references=model_references)
    return jobs[key]


def preview_job(job: OperationJob, payload: JobPreview):
    if job.status != "CREATED":
        raise ConflictError(
            "현재 상태에서는 미리보기를 계산할 수 없습니다."
        )
    request = OperationRequest(operation=job.source.operation, rows=payload.rows)
    if payload.selected_count is not None and (payload.selected_count > job.source.row_count or len(request.rows) > payload.selected_count):
        raise ValueError("분석 대상 행 수가 올바르지 않습니다.")
    start = job.source.row_start + 1
    stop = job.source.row_start + job.source.row_count

    if any(
        row.excel_row < start or row.excel_row > stop
        for row in request.rows
    ):
        raise ValueError("등록된 실행 범위 밖의 행입니다.")

    if (
        request.operation.kind == "group"
        and len(request.rows) != (payload.selected_count if job.source.row_filter else job.source.row_count)
    ):
        raise ValueError("그룹 작업은 등록한 범위 전체를 한번에 전달하세요.")
    if job.selected_count is not None and payload.selected_count != job.selected_count:
        raise ValueError("분석 대상 행 수가 바뀌었습니다. 새 미리보기를 만드세요.")
    if request.operation.kind == "match_suppliers":
        from services.operations.supplier_matching import compare
        result = compare(request.rows, job.supplier_references, request.operation.similarity_method or "auto",
                         threshold=request.operation.similarity_threshold if request.operation.similarity_threshold is not None else 90)
    elif request.operation.extraction_mode == "pdf":
        from services.operations.model_matching import compare
        result = compare(request.rows, job.model_references)
    else:
        result = execute(request)
    job.selected_count = payload.selected_count
    return result


def begin_apply(job: OperationJob, output: OutputPlacement) -> OperationJob:
    if job.status != "PREVIEW_READY":
        raise ConflictError(
            "새 미리보기만 적용할 수 있습니다. "
            "이미 시작한 실행은 다시 쓰지 않습니다."
        )
    if output.score_column_id and job.source.operation.kind != "match_suppliers":
        raise ConflictError("점수 열은 거래처 매칭에서만 반영합니다.")
    if job.source.operation.kind == "set" and job.source.operation.condition and (
        output.mode != "existing" or output.column_id != job.source.operation.destination_column_id
    ):
        raise ConflictError("요청한 기존 열에만 조건부 변경을 반영할 수 있습니다.")
    if job.source.operation.extraction_mode == "pdf" and output.mode == "existing":
        raise ConflictError("모델명과 종류를 함께 저장할 새 결과 열을 사용하세요.")
    if job.source.operation.kind == "dimensions" and output.mode == "existing":
        if len(job.source.operation.dimensions.selected_fields) != 1 or output.column_id in job.source.operation.input_column_ids:
            raise ConflictError("치수 항목 하나를 원본·조건과 다른 기존 열에 반영하세요.")
        if not job.source.operation.output or job.source.operation.output.mode != "existing":
            raise ConflictError("기존 결과 열의 현재 값을 포함해 새 미리보기를 준비하세요.")
    planned = job.source.operation.output
    if job.source.operation.kind == "match_suppliers" and output.mode == "existing" and (not planned or planned.mode != "existing"):
        raise ConflictError("기존 그룹 열의 미분류 조건으로 새 미리보기를 준비하세요.")
    if planned:
        keys = ["mode", "column_id", "score_column_id"] if planned.mode == "existing" else ["mode", "name", "anchor", "side"]
        if planned.score_column_id != output.score_column_id or any(getattr(planned, key) is not None and getattr(planned, key) != getattr(output, key) for key in keys):
            raise ConflictError("미리보기의 저장 위치와 다릅니다. 새 미리보기를 확인하세요.")
    job.output = output.model_copy(deep=True)
    job.status = "APPLYING"
    return job


def update_job(job: OperationJob, update: JobUpdate) -> OperationJob:
    if job.status == update.status:
        if job.result_column_ids != update.result_column_ids:
            raise ConflictError("이미 기록된 결과 열과 다릅니다.")
        return job

    allowed = {
        "CREATED": {
            "PREVIEW_READY",
            "NO_CHANGE",
            "CANCELLED",
            "FAILED",
        },
        "PREVIEW_READY": {
            "CANCELLED",
            "FAILED",
        },
        "APPLYING": {
            "APPLIED",
            "UNKNOWN",
        },
    }

    if update.status not in allowed.get(job.status, set()):
        raise ConflictError("허용되지 않는 실행 상태 변경입니다.")

    if job.output and job.output.mode == "existing":
        if update.status == "APPLIED" and update.result_column_ids != [job.output.column_id] + ([job.output.score_column_id] if job.output.score_column_id else []):
            raise ConflictError("승인한 기존 결과 열과 다릅니다.")
    elif set(update.result_column_ids) & set(job.source.operation.input_column_ids):
        raise ConflictError("결과는 입력과 다른 새 열이어야 합니다.")

    job.status = update.status
    job.result_column_ids = list(update.result_column_ids)
    return job


def operation_history_context(
    jobs: dict, *, conversation_id: str, workspace: dict | None
) -> dict:
    if not workspace:
        return {"records": [], "omitted_count": 0}

    columns = {
        str(column["column_id"]): column
        for column in workspace["columns"]
    }
    matched = [
        job for job in jobs.values()
        if str(job.source.conversation_id) == conversation_id
        and str(job.source.workspace_id) == str(workspace["workspace_id"])
        and job.source.worksheet_id == workspace["worksheet_id"]
        and str(job.source.table_id) == str(workspace["table_id"])
        and job.source.task_type == workspace["task_type"]
    ]
    matched.sort(key=lambda job: job.created_at, reverse=True)

    def column_info(column_id: str) -> dict:
        column = columns.get(str(column_id))
        return {
            "column_id": str(column_id),
            "current_header": column["header"] if column else None,
            "exists": column is not None,
        }

    dimension_rules = {}
    for job in matched:
        if job.status == "APPLIED" and job.source.operation.kind == "dimensions":
            column_id = job.source.operation.column_ids[0]
            if column_id in columns:
                dimension_rules.setdefault(column_id, job.source.operation.dimensions.model_dump())

    records = []
    # shortcut: 현재 작업공간의 최근 10건만 제공한다. 더 오래된 결과는 사용자가 대상 열을 명시해야 한다.
    for job in matched[:EXECUTION_HISTORY_LIMIT]:
        operation = job.source.operation
        settings = operation.model_dump_json(exclude_defaults=True)
        results = []

        for index, column_id in enumerate(job.result_column_ids):
            result = column_info(column_id)
            result["purpose"] = (
                "change_status"
                if (operation.kind in {"group", "extract"} and operation.extraction_mode != "pdf" and index == 1)
                or (operation.kind == "dimensions" and index == len(operation.dimensions.selected_fields))
                else "data"
            )
            result["can_continue"] = (
                job.status == "APPLIED" and result["exists"]
            )
            results.append(result)

        records.append({
            "job_id": str(job.source.operation_job_id),
            "created_at": job.created_at.isoformat(),
            "status": job.status,
            "kind": operation.kind,
            "input_columns": [
                column_info(column_id)
                for column_id in operation.input_column_ids
            ],
            "settings_excerpt": settings[:1600],
            "settings_truncated": len(settings) > 1600,
            "output_name": job.output.name if job.output else None,
            "result_columns": results,
            "executed_range": {
                "first_excel_row": job.source.row_start + 1,
                "row_count": job.source.row_count,
                **({"row_filter": job.source.row_filter.model_dump()} if job.source.row_filter else {}),
                **({"condition": operation.condition.model_dump(), "condition_scope": operation.condition_scope}
                   if operation.condition else {}),
                **({"matching_row_count": job.selected_count} if job.source.row_filter or operation.condition else {}),
            },
        })

    return {
        "records": records,
        "omitted_count": max(0, len(matched) - len(records)),
        "dimension_rules": dimension_rules,
    }
