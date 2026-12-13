"""대화 응답·질문과 목표 실행 제어 도구."""
from typing import Literal

from langchain_core.tools import tool

def build_conversation_tools(task_context: dict):
    workspace = task_context.get("workspace")

    @tool
    def answer_question(answer: str) -> dict:
        """일반 질문이나 사용법만 설명한다. 작업 설정, 실행 요청에는 사용하지 않는다."""
        answer = answer.strip()
        if not answer or len(answer) > 8000:
            raise ValueError("답변은 1~8,000자로 작성하세요.")
        return {
            "intent": "general",
            "task_type": None,
            "operation": None,
            "answer": answer,
        }


    @tool
    def ask_user(question: str) -> dict:
        """대상 열, 제거할 단어 등 필요한 정보가 부족하면 질문한다."""
        if not question.strip() or len(question) > 8000:
            raise ValueError("확인 질문은 1~8,000자로 작성하세요.")
        return {
            "intent": "clarify",
            "task_type": None,
            "operation": None,
            "answer": question,
        }


    @tool
    def reply_to_formula(action: Literal["continue", "reselect", "cancel"],
                         reference_sheet: str | None = None) -> dict:
        """진행 중인 수식 질문에 답하거나 조건을 수정하면 continue, 입력을 다시 선택했으면 reselect, 취소하면 cancel.
        참조 시트를 답할 때만 reference_sheet에 조사나 설명을 뺀 실제 시트명 하나를 넣는다.
        독립된 새 요청은 해당 작업 도구로 보낸다."""
        pending = task_context["formula_question"]
        name = reference_sheet.strip() if reference_sheet else None
        if action != "cancel" and pending.get("kind") == "reference_sheet" and not name:
            raise ValueError("확인된 참조 시트명을 지정하거나 ask_user로 확인하세요.")
        return {
            "intent": "formula_reply",
            "formula_reply": {"type": "formula_reply", "action": action, "reference_sheet": name or None},
            "answer": "수식 준비를 취소했어요." if action == "cancel" else "답변을 반영해 수식 미리보기를 준비할게요.",
        }

    @tool
    def start_agent(goal: str, code_grouping_request: str | None = None) -> dict:
        """방법을 맡긴 목표형 요청을 현재 작업표에서 읽기·비교·사용자 확인으로 이어간다.
        단일 정제/수식/범위 변경에는 기존 도구를 사용한다. 기업 동일성을 자동 확정하지 않는다.
        code_grouping_request는 현재 사용자가 100점 대표 부호로 같은 부호의 그룹 연결까지 명시한 원문 인용이다.
        단순 유사도 비교·회사명 그룹 매칭에는 생략한다. 이전 대화의 지시나 부호·점수 열의 존재로 추가하지 않는다."""
        if not workspace or not goal.strip() or len(goal) > 8000:
            raise ValueError("작업표와 구체적인 조사 목표가 필요합니다.")
        from services.agent_runs.service import validate_code_grouping_request
        validate_code_grouping_request(code_grouping_request, task_context.get("user_request", ""))
        return {"intent": "agent", "goal": goal.strip(), "code_grouping_request": code_grouping_request,
                "answer": "현재 데이터에서 목표에 필요한 작업을 이어갈게요."}


    @tool
    def resume_agent() -> dict:
        """이전 목표의 질문에 답하거나, 직접 수정/수동 작업 후 해당 목표를 계속하려는 요청이다."""
        if not task_context.get("agent_run"):
            raise ValueError("이어갈 조사 실행이 없습니다.")
        return {"intent": "agent", "resume_agent": True, "answer": "직접 수정한 값과 실행 결과를 확인하고 이어갈게요."}


    return {item.name: item for item in [
        answer_question, ask_user, reply_to_formula, start_agent, resume_agent
    ]}
