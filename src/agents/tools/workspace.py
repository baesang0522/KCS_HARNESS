"""작업 시작·범위·열 역할·문서·AI 의견 도구."""
import re
from typing import Literal
from langchain_core.tools import tool
from services.operations.schemas import Operation, Rule, RowFilter, FilterGroup, ScopeRequest
from services.formula.schemas import FormulaOutput
from services.recommendation.service import resolve_advice_columns
from services.workspace import resolve_columns

def build_workspace_tools(task_context: dict):
    workspace = task_context.get("workspace")

    @tool
    def open_investigation() -> dict:
        """PDF의 조사 조건을 읽고 확인·수정하는 화면을 연다. 행 선별·셀 수정·조건 확정을 수행하지 않는다."""
        return {"intent": "investigation", "answer": "PDF 추출내용을 열었어요. 검토 시트에서 값을 수정한 뒤 채팅으로 ‘PDF 수정 내용 반영’이라고 요청하세요. PDF를 첨부하면 추출과 검토 시트 작성을 시작해요. 거래 행 선별은 아직 실행하지 않았어요."}


    @tool
    def start_task(
            task_type: Literal[
                "investigation", "model_normalization", "counterparty_cleanup", "formula"
            ],
            input_column_ids: list[str] | None = None,
            output: FormulaOutput | None = None,
            reference_sheet_names: list[str] | None = None,
            use_previous_result: bool = False,
    ) -> dict:
        """새 업무를 시작하거나 수식·조건부 비교를 요청한다.
        A열의 마지막 단어가 B열에 있으면 추출하는 요청은 formula이며 두 입력 열 ID를 지정한다.
        현재 작업 시트가 있어도 사용자가 업무 전환을 명시하면 사용한다.
        같은 업무 안의 전처리, 치환, 분리 요청에는 사용하지 않는다.
        치수·두께 추출은 행 조건이나 기존 결과 열이 있어도 parse_dimensions다. 추출된 숫자의 비교·계산만 formula다.
        다른 시트를 조회하는 수식은 reference_sheet_names에 사용자가 말한 시트 이름을 지정한다.
        input_column_ids에는 현재 작업표 열만 넣는다. 작업표가 없으면 생략하고 Excel 선택 범위를 사용한다.
        작업표 없이 직전에 적용한 수식 결과를 입력으로 쓰라는 요청에만 use_previous_result=true를 지정한다.
        사용자에게 내부 열 ID를 묻지 않는다. 작업표 없이도 새 열 이름과 참조 시트를 지정할 수 있다.
        수식의 새 열은 output에 mode=new와 name만 지정한다. anchor/side로 중간 삽입 위치를 만들지 않는다."""
        if task_type == "formula" and re.search(
            r"(?:두께|치수|외경|직경|규격)(?:\s*(?:규격|값|숫자))?"
            r"(?:\s|만|을|를|부터|도|좀|다시)*(?:뽑|추출|파싱)", task_context.get("user_request", "")
        ):
            raise ValueError("치수 추출은 조건이 있어도 parse_dimensions를 사용하세요. 품목을 모르면 product를 생략해 질문하고, 행 조건은 condition에 전달하세요. 기존 결과 열은 fields 한 항목과 output으로 지정하세요.")
        if use_previous_result and (workspace or task_type != "formula"):
            raise ValueError("직전 수식 결과 범위는 작업표 없는 수식 요청에서만 지정하세요.")
        if reference_sheet_names:
            if task_type != "formula" or any(not name.strip() for name in reference_sheet_names):
                raise ValueError("참조 시트 이름은 수식 요청에만 지정하세요.")
            reference_sheet_names = list(dict.fromkeys(name.strip() for name in reference_sheet_names))
        if output:
            if task_type != "formula":
                raise ValueError("수식 요청에만 저장 위치를 지정하세요.")
            if output.mode == "existing":
                if not workspace:
                    raise ValueError("기존 결과 열을 사용하려면 해당 작업표를 먼저 연결하세요.")
                resolve_columns(workspace, [output.column_id])
        answer = "작업할 범위를 선택하고 설정을 확인해 주세요."
        if task_type == "formula" and workspace:
            if not input_column_ids:
                raise ValueError("수식에 사용할 입력 열을 실제 열 ID로 지정하세요. 모호하면 ask_user로 확인하세요.")
            resolve_columns(workspace, input_column_ids)
            if len(input_column_ids) > 20:
                raise ValueError("수식 입력은 최대 20열입니다.")
            names = [next(column.get("header", column["column_id"]) for column in workspace["columns"]
                          if str(column["column_id"]) == column_id) for column_id in input_column_ids]
            answer = "작업표의 ‘" + " · ".join(names) + "’ 열을 찾아 필터로 제외되거나 숨겨진 행을 포함한 현재 데이터 전체 행으로 수식을 준비합니다. 기존 필터 조건은 유지합니다. Excel에서 열을 따로 선택할 필요는 없습니다. 적용 전에 결과를 확인해 주세요."
        elif task_type == "formula":
            if input_column_ids:
                raise ValueError("작업표가 없으면 input_column_ids를 생략하고 원본 시트에서 선택한 범위를 사용하세요.")
            input_column_ids = None
            answer = ("직전 수식 결과 범위로 미리보기를 준비할게요." if use_previous_result
                      else "Excel에서 선택한 원본 데이터 범위로 수식 미리보기를 준비할게요.")
        elif input_column_ids is not None:
            raise ValueError("작업 표의 수식 요청에만 입력 열 ID를 지정하세요.")
        return {
            "intent": "start_task",
            "task_type": task_type,
            "formula_column_ids": input_column_ids,
            "formula_reference_sheets": reference_sheet_names,
            "use_previous_result": use_previous_result,
            "formula_output": output.model_dump() if output else None,
            "operation": None,
            "answer": answer,
        }


    @tool
    def change_scope(mode: Literal["replace", "include", "exclude", "intersect", "clear"],
                     column_id: str | None = None,
                     operator: Literal["equals", "not_equals", "contains", "blank", "not_blank", "gt", "gte", "lt", "lte"] = "equals",
                     value: str = "", predicate: FilterGroup | None = None,
                     condition_ids: list[str] | None = None, note: str = "") -> dict:
        """작업 대상 범위만 변경한다. 셀 값이나 결과 열은 쓰지 않는다.
        현재 대상에 조건 일치 행 추가는 include, 그중 제외는 exclude, 새 조건으로 지정은 replace,
        현재 후보 중 일치 행만 남기는 것은 intersect, 전체 행으로 돌아가기는 clear다. 숫자 비교는 단위를 정리한 열에 gt/gte/lt/lte를 쓴다.
        복합 조건은 predicate의 all(AND)/any(OR)로 묶고 column_id와 함께 쓰지 않는다.
        PDF 조건 적용은 condition_ids에 확인된 조건 ID와 note에 열·단위·사용자 확인 기준을 남긴다.
        기업 동일성·기업별 품목 관계를 추측하지 않는다."""
        if not workspace:
            raise ValueError("먼저 작업 시트를 준비하세요.")
        if mode == "clear":
            if column_id is not None or value or operator != "equals" or predicate or condition_ids:
                raise ValueError("전체 행으로 돌아갈 때는 조건을 지정하지 마세요.")
            condition = None
        elif predicate is not None:
            if column_id is not None or value or operator != "equals":
                raise ValueError("복합 조건과 단일 조건을 동시에 지정하지 마세요.")
            condition = predicate
            resolve_columns(workspace, condition.column_ids)
        else:
            if column_id is None:
                raise ValueError("범위를 판단할 조건 열을 지정하세요.")
            resolve_columns(workspace, [column_id])
            condition = RowFilter(column_id=column_id, operator=operator, value=value)
        request = ScopeRequest(mode=mode, condition=condition, condition_ids=condition_ids or [], note=note)
        from services.investigation.bindings import bind_scope
        bind_scope(request, task_context.get("investigation"))
        return {"intent": "scope", "scope_change": request.model_dump(),
                "answer": "현재 값을 읽어 작업 범위를 변경할게요. 셀 값은 바꾸지 않아요."}


    @tool
    def revisit_selection(stage_id: str, rows: Literal["pending", "input"] = "pending") -> dict:
        """저장된 단계의 보류 행 또는 입력 후보로 돌아간다. 현재 값으로 다시 정제·선별하며 과거 셀을 복원하지 않는다.
        stage_id는 workspace.selection_stages의 실제 ID다. pending은 보류 행, input은 그 단계의 전체 입력 행이다."""
        if not workspace or not any(item["stage_id"] == stage_id for item in workspace.get("selection_stages", [])):
            raise ValueError("현재 작업표의 선별 단계 ID를 지정하세요.")
        request = ScopeRequest(mode="revisit", stage_id=stage_id, revisit=rows)
        return {"intent": "scope", "scope_change": request.model_dump(),
                "answer": "기록된 행 식별값으로 재검토 범위를 준비할게. 기존 셀 값은 유지해."}


    @tool
    def recommend_preprocessing(column_ids: list[str] | None = None) -> dict:
        """명시적인 AI 정제 의견 요청. 이번 요청에 지정한 열 ID만 전달한다.
        열 미지정은 None으로 전체 사용자 열을 집계한다. 이전 대상·업무 역할 열을 추가하지 않는다.
        없는 열이나 이름이 모호한 열은 ask_user로 그 열만 확인하고 일부 열만 분석하지 않는다."""
        try:
            ids = resolve_advice_columns(workspace, column_ids)
        except ValueError as error:
            return {"intent": "clarify", "answer": str(error)}

        return {
            "intent": "recommendation",
            "task_type": None,
            "operation": None,
            "similarity": None,
            "analysis_column_ids": ids,
            "answer": "대상 열의 전체 데이터를 읽어 조언을 준비하겠습니다.",
        }


    @tool
    def set_column_role(column_id: str, role: Literal["reference", "country_code", "party_code", "company_name", "declared_name", "trade_name", "model_spec"]) -> dict:
        """사용자가 요청한 작업표 열의 역할을 지정한다. 셀 값은 변경하지 않는다."""
        resolve_columns(workspace, [column_id])
        return {"intent": "workspace_action", "workspace_action": {"type": "workspace_action", "column_id": column_id, "role": role}, "answer": "요청한 열 역할을 저장할게요."}


    @tool
    def review_document(document_id: str, action: Literal["apply", "retry", "preprocess"],
                        kind: Literal["supplier", "item", "other"] = "supplier", column: str = "회사명",
                        rules: list[Rule] = []) -> dict:
        """PDF 검토 시트의 수정 반영, 추출 재시도, 전처리를 채팅에서 준비한다.
        거래처검토 시트/추출된 회사명을 대상으로 명시한 대문자·회사약어 제거·공백 정리에 사용한다.
        해외거래처상호처럼 workspace.columns의 열을 명시하고 PDF 대상을 요청하지 않았다면
        회사 약어 제거 작업이어도 이 도구가 아니라 작업표 preprocess/remove_words를 사용한다.
        document_id는 investigation.review_targets 또는 조사 문서 목록의 실제 ID다. preprocess는 supplier(거래처)/item(품목)/other(기타)와 열 이름,
        요청한 전처리 규칙을 지정한다. 예: supplier 회사명, item 규격. 적용 전에 채팅 확인을 거친다."""
        documents = (task_context.get("investigation") or {}).get("documents", [])
        if not any(str(item.get("document_id")) == document_id for item in documents):
            raise ValueError("현재 조사에 첨부한 PDF를 지정하세요.")
        if action == "preprocess":
            Operation(kind="preprocess", column_ids=["review-column"], rules=rules).validate_ready()
        return {"intent": "document", "document_action": {"type": "document_action", "action": action, "document_id": document_id,
                "kind": kind, "column": column, "rules": [Rule.model_validate(r).model_dump() for r in rules]},
                "answer": "PDF 검토 작업을 준비할게요. 아직 수정 내용을 적용하지 않았어요."}


    return {item.name: item for item in [
        open_investigation, start_task, change_scope, revisit_selection, recommend_preprocessing, set_column_role, review_document
    ]}
