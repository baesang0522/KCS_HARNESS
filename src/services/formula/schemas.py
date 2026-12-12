import re
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from services.operations.schemas import OperationOutput


CellText = Annotated[str, Field(max_length=1000)]
CELL = re.compile(r"^\$?([A-Z]{1,3})\$?([1-9]\d*)$")
RANGE = re.compile(
    r"^\$?[A-Z]{1,3}\$?[1-9]\d*(?::\$?[A-Z]{1,3}\$?[1-9]\d*)?$"
)
BLOCKED_FORMULA = re.compile(
    r"(?:https?://|\b(?:WEBSERVICE|HYPERLINK|RTD|CALL|EXEC|REGISTER\.ID)\s*\()",
    re.IGNORECASE,
)
EMPTY_SINGLE_TEXT = re.compile(r"(?<![A-Za-z0-9_])''(?=$|[,;)])")
TEXT_ARGUMENT_END = re.compile(r"\s*[,;)]")
# Match each Excel quoted token as a whole, including doubled quote escapes.
FORMULA_TOKEN = re.compile(r'''"(?:[^"]|"")*"|'(?:[^']|'')*'|[()'"]''')


def _validate_formula_tokens(value: str) -> str:
    depth = 0

    def check(match: re.Match[str]) -> str:
        nonlocal depth
        token = match[0]
        if token == "(":
            depth += 1
        elif token == ")":
            if depth == 0:
                raise ValueError("수식에 여는 괄호 없이 닫는 괄호가 있습니다.")
            depth -= 1
        elif token in ('"', "'"):
            raise ValueError("수식에 닫히지 않은 따옴표가 있습니다.")
        elif token == "''":
            if EMPTY_SINGLE_TEXT.match(value, match.start()):
                return '""'
        elif token.startswith("'") and TEXT_ARGUMENT_END.match(value, match.end()):
            # Repair single-quoted text arguments without editing sheet names
            # or the contents of double-quoted strings.
            text = token[1:-1].replace("''", "'").replace('"', '""')
            return f'"{text}"'
        return token

    value = FORMULA_TOKEN.sub(check, value)
    if depth:
        raise ValueError("수식에 닫히지 않은 괄호가 있습니다.")
    return value


def _cell_parts(address: str) -> tuple[int, int]:
    match = CELL.fullmatch(address.replace("$", ""))
    if not match:
        raise ValueError("셀 주소가 올바르지 않습니다.")
    column = 0
    for character in match.group(1):
        column = column * 26 + ord(character) - 64
    row = int(match.group(2))
    if column > 16384 or row > 1048576:
        raise ValueError("셀 주소가 Excel 범위를 벗어납니다.")
    return row, column


def range_bounds(address: str) -> tuple[int, int, int, int]:
    start, _, end = address.replace("$", "").partition(":")
    start_row, start_column = _cell_parts(start)
    end_row, end_column = _cell_parts(end or start)
    if end_row < start_row or end_column < start_column:
        raise ValueError("대상 범위의 시작과 끝을 확인하세요.")
    return start_row, start_column, end_row, end_column


class FormulaSampleRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    cells: tuple[CellText, ...] = Field(min_length=1, max_length=20)


class FormulaSheetContext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    address: str = Field(min_length=1, max_length=512)
    row_start: int = Field(ge=0, lt=1048576)
    column_start: int = Field(ge=0, lt=16384)
    row_count: int = Field(ge=1, le=1048576)
    column_count: int = Field(ge=1, le=16384)
    samples: tuple[FormulaSampleRow, ...] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def validate_samples(self):
        sampled_columns = min(self.column_count, 20)
        if any(len(row.cells) != sampled_columns for row in self.samples):
            raise ValueError("시트 표본의 열 수가 사용 영역과 다릅니다.")
        return self


class FormulaReferenceTable(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    table_id: str
    address: str
    data_address: str
    headers: tuple[str, ...]


class FormulaReferenceSheet(FormulaSheetContext):
    worksheet_id: str = Field(min_length=1, max_length=256)
    sheet_name: str = Field(min_length=1, max_length=256)
    tables: tuple[FormulaReferenceTable, ...] = ()


class FormulaInputColumn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    column_id: str = Field(min_length=1, max_length=256)
    column_index: int = Field(ge=0, lt=16384)
    header: str = Field(max_length=256)
    role: str = Field(max_length=50)
    description: str = Field(default="", max_length=1000)


class CreateFormulaJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    task_type: Literal["formula"]
    conversation_id: UUID
    origin_request_id: UUID | None = None
    formula_job_id: UUID
    instruction: str = Field(min_length=1, max_length=8000)
    worksheet_id: str = Field(min_length=1, max_length=256)
    sheet_name: str = Field(min_length=1, max_length=256)
    address: str = Field(min_length=1, max_length=512)
    row_start: int = Field(ge=0, lt=1048576)
    column_start: int = Field(ge=0, lt=16384)
    row_count: int = Field(ge=1, le=1048576)
    column_count: int = Field(ge=1, le=16384)
    workspace_id: UUID | None = None
    table_id: str | None = Field(default=None, min_length=1, max_length=256)
    workspace_task_type: Literal["investigation", "model_normalization", "counterparty_cleanup"] | None = None
    input_columns: tuple[FormulaInputColumn, ...] = Field(default=(), max_length=20)
    samples: tuple[FormulaSampleRow, ...] = Field(min_length=1, max_length=20)
    sheet_context: FormulaSheetContext | None = None
    reference_sheets: tuple[FormulaReferenceSheet, ...] = ()

    @model_validator(mode="after")
    def validate_selection(self):
        if len({sheet.worksheet_id for sheet in self.reference_sheets}) != len(self.reference_sheets):
            raise ValueError("수식 참조 시트가 중복되었습니다.")
        if self.row_start + self.row_count > 1048576:
            raise ValueError("선택 범위가 Excel 행 경계를 벗어납니다.")
        if self.column_start + self.column_count > 16384:
            raise ValueError("선택 범위가 Excel 열 경계를 벗어납니다.")
        linked = (self.workspace_id is not None, self.table_id is not None,
                  self.workspace_task_type is not None, bool(self.input_columns))
        if any(linked) and not all(linked):
            raise ValueError("수식 입력 열과 작업공간 연결을 함께 전달하세요.")
        if self.input_columns:
            ids = [column.column_id for column in self.input_columns]
            indexes = [column.column_index for column in self.input_columns]
            if len(set(ids)) != len(ids) or len(set(indexes)) != len(indexes):
                raise ValueError("수식 입력 열이 중복되었습니다.")
            if min(indexes) != self.column_start or max(indexes) + 1 != self.column_start + self.column_count:
                raise ValueError("수식 입력 열의 위치와 선택 범위가 다릅니다.")
        elif self.column_count > 20:
            raise ValueError("직접 선택한 수식 범위는 최대 20열입니다.")
        sampled_columns = len(self.input_columns) or self.column_count
        if any(len(row.cells) != sampled_columns for row in self.samples):
            raise ValueError("표본의 열 수가 선택 범위와 다릅니다.")
        return self


class FormulaAction(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target_range: str = Field(min_length=2, max_length=64)
    anchor_cell: str = Field(min_length=2, max_length=16)
    formula: str = Field(min_length=2, max_length=8192)
    output_label: str = Field(default="결과", min_length=1, max_length=100)
    mode: Literal["single", "fill_down"]
    overwrite: Literal["reject_nonblank", "allow"] = "reject_nonblank"

    @field_validator("target_range")
    @classmethod
    def validate_target_range(cls, value: str) -> str:
        value = value.strip().upper()
        if not RANGE.fullmatch(value):
            raise ValueError("대상 범위는 현재 시트의 A1 주소 형식이어야 합니다.")
        return value

    @field_validator("anchor_cell")
    @classmethod
    def validate_anchor(cls, value: str) -> str:
        value = value.strip().upper()
        if not CELL.fullmatch(value):
            raise ValueError("기준 셀은 A1 주소 형식이어야 합니다.")
        return value

    @field_validator("formula")
    @classmethod
    def validate_formula(cls, value: str) -> str:
        value = value.strip()
        if not value.startswith("="):
            raise ValueError("수식은 =으로 시작해야 합니다.")
        if any(character in value for character in "\r\n\x00"):
            raise ValueError("수식에는 줄바꿈이나 제어 문자를 사용할 수 없습니다.")
        if (
            "[" in value or "]" in value or "|" in value
            or BLOCKED_FORMULA.search(value)
        ):
            raise ValueError("외부 통합문서·웹·실시간 데이터 참조는 지원하지 않습니다.")
        return _validate_formula_tokens(value)

    @model_validator(mode="after")
    def validate_shape(self):
        start_row, start_column, end_row, end_column = range_bounds(
            self.target_range
        )
        if _cell_parts(self.anchor_cell) != (start_row, start_column):
            raise ValueError("기준 셀은 대상 범위의 왼쪽 위 셀이어야 합니다.")
        cells = (end_row - start_row + 1) * (end_column - start_column + 1)
        if self.mode == "single" and cells != 1:
            raise ValueError("단일 수식의 대상은 한 셀이어야 합니다.")
        if self.mode == "fill_down" and end_column != start_column:
            raise ValueError("세로 채우기 대상은 한 열이어야 합니다.")
        return self


class FormulaPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal[1]
    summary: str = Field(min_length=1, max_length=500)
    actions: tuple[FormulaAction, ...] = Field(default=(), max_length=3)
    clarification: str | None = Field(default=None, min_length=1, max_length=500)
    clarification_input: Literal["reference_sheet", "range", "other"] | None = None
    warnings: tuple[str, ...] = Field(default=(), max_length=10)

    @model_validator(mode="after")
    def validate_outcome(self):
        if bool(self.actions) == bool(self.clarification):
            raise ValueError("수식 작업 또는 확인 질문 중 하나만 반환해야 합니다.")
        if self.actions:
            bounds = [range_bounds(action.target_range) for action in self.actions]
            if len(set(bounds)) != len(self.actions):
                raise ValueError("결과 범위가 서로 겹칩니다.")
            first_rows = (bounds[0][0], bounds[0][2])
            if any((item[0], item[2]) != first_rows for item in bounds[1:]):
                raise ValueError("복수 결과 범위의 행은 서로 같아야 합니다.")
        return self


class FormulaHistoryEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    instruction: str
    sheet_name: str
    source_address: str
    status: str
    plan: FormulaPlan


class FormulaConversationMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=8000)


class FormulaPlanningContext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    previous_instruction: str | None = None
    previous_sheet_name: str | None = None
    previous_address: str | None = None
    previous_status: str | None = None
    previous_plan: FormulaPlan | None = None
    previous_plans: tuple[FormulaHistoryEntry, ...] = Field(default=(), max_length=5)
    recent_conversation: tuple[FormulaConversationMessage, ...] = Field(
        default=(), max_length=10,
    )


class FormulaPreview(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    preview_id: UUID = Field(default_factory=uuid4)
    plan: FormulaPlan


class FormulaApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target_range: str | None = Field(default=None, min_length=2, max_length=64)
    target_ranges: tuple[str, ...] = Field(default=(), max_length=3)
    overwrite: Literal["reject_nonblank", "allow"] = "reject_nonblank"

    @field_validator("target_range")
    @classmethod
    def validate_target_range(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return FormulaAction.validate_target_range(value)

    @field_validator("target_ranges")
    @classmethod
    def validate_target_ranges(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(FormulaAction.validate_target_range(value) for value in values)

    @model_validator(mode="after")
    def validate_shape(self):
        if self.target_range and self.target_ranges:
            raise ValueError("결과 범위 형식은 하나만 사용하세요.")
        ranges = self.target_ranges or ((self.target_range,) if self.target_range else ())
        if not ranges:
            raise ValueError("결과 범위가 필요합니다.")
        for address in ranges:
            _, start_column, _, end_column = range_bounds(address)
            if start_column != end_column:
                raise ValueError("결과 범위는 한 열이어야 합니다.")
        return self

    def ranges(self) -> tuple[str, ...]:
        return self.target_ranges or (self.target_range,)  # type: ignore[return-value]


class FormulaResultRange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    row_start: int = Field(ge=0, lt=1048576)
    row_count: int = Field(ge=1, le=1048576)
    column_start: int = Field(ge=0, lt=16384)
    column_count: Literal[1] = 1


class FormulaCompletion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    targets: tuple[FormulaResultRange, ...] = Field(min_length=1, max_length=3)
    result_column_ids: tuple[Annotated[str, Field(min_length=1, max_length=256)], ...] = Field(default=(), max_length=3)


class FormulaJob(BaseModel):
    write_evidence: dict | None = None
    write_checks: list[dict] = Field(default_factory=list)
    task_type: Literal["formula"] = "formula"
    status: Literal[
        "CREATED", "PLANNING", "PREVIEW_READY", "NEEDS_INPUT", "FAILED", "APPLYING", "UNKNOWN", "APPLIED", "NOT_APPLIED"
    ] = "CREATED"
    source: CreateFormulaJobRequest
    preview: FormulaPreview | None = None
    planning_context: FormulaPlanningContext | None = None
    approved_preview_id: UUID | None = None
    error: str = ""
    result: FormulaCompletion | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class FormulaOutput(OperationOutput):
    """수식 결과는 오른쪽 새 열 또는 지정한 기존 열에 저장한다."""
    anchor: None = None
    side: Literal["after"] = "after"
    score_column_id: None = None


class FormulaPreviewFailure(BaseModel):
    model_config = ConfigDict(extra="forbid")
    error_message: str = Field(min_length=1)


class FormulaUnknownRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    error_message: str | None = None
