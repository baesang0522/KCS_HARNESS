import re

from langchain_core.messages import AIMessage, HumanMessage

from agents.request_router import RequestDecision, route_request
from services.recommendation.service import resolve_advice_columns
from repositories.conversation_repository import StoredTurn
from services.errors import ConflictError, ServiceError, processing_error
from services.investigation.service import investigation_context
from services.debug_log import error_details, log_event
from services.formula.service import formula_job_context
from services.execution_history import execution_history_context, same_formula_workspace
from services.investigation.model_context import history_summary

# 열이나 조건을 덧붙인 자연어 요청은 라우터가 해석한다.
DIRECT_ADVICE_REQUEST = re.compile(
    r"\s*(?:(?:AI|LLM)\s*(?:정제\s*)?|정제\s*)의견(?:을)?"
    r"(?:\s*(?:좀\s*)?(?:줘|주세요|받기|부탁해요|부탁해))?[.!?]*\s*",
    re.IGNORECASE,
)


def workflow_snapshot(state, formula_jobs: dict) -> dict:
    formula_job = formula_jobs.get(state.active_formula_job_id)
    return {"pending_intent": state.pending_intent,
            "active_formula_job_id": state.active_formula_job_id,
            "task_type": state.task_type,
            "phase": state.phase,
            "formula_job_status": formula_job.status if formula_job else None}


def build_task_context(state, formula_jobs: dict, *, operation_jobs: dict,
                       conversation_id: str, workspace=None, investigation=None) -> dict:
    formula_job = formula_jobs.get(state.active_formula_job_id)

    if (
        formula_job
        and str(formula_job.source.conversation_id) != conversation_id
    ):
        raise ValueError("현재 대화와 작업의 연결이 일치하지 않습니다.")

    if not same_formula_workspace(formula_job, conversation_id, workspace):
        formula_job = None

    for stage in (workspace or {}).get("selection_stages", []):
        log_event("selection.stage_observed", conversation_id=conversation_id,
                  workspace_id=workspace["workspace_id"], **stage)
    return {
        "pending_intent": state.pending_intent,
        "task_type": (
            workspace["task_type"] if workspace else state.task_type
        ),
        "phase": ("WORKSPACE_READY" if workspace and not formula_job else state.phase),
        "workspace": workspace,
        "investigation": investigation,
        "active_formula_job": (
            formula_job_context(formula_job) if formula_job else None
        ),
        "execution_history": execution_history_context(
            operation_jobs, formula_jobs,
            conversation_id=conversation_id,
            workspace=workspace,
        ),
    }


def decision_action(decision, workspace):
    action = None
    answer = decision.answer
    if decision.intent == "start_task":
        action = {"type": "confirm_selection", "task_type": decision.task_type}
        if decision.formula_output:
            action["output"] = decision.formula_output.model_dump()
        if decision.use_previous_result:
            action["use_previous_result"] = True
        if decision.formula_reference_sheets:
            action["reference_sheet_names"] = decision.formula_reference_sheets
        if decision.formula_instruction:
            action["instruction"] = decision.formula_instruction
        if decision.task_type == "formula" and workspace:
            action.update(workspace_id=str(workspace["workspace_id"]), column_ids=decision.formula_column_ids)
    elif decision.intent == "formula_reply":
        action = decision.formula_reply.model_dump()
    elif decision.intent == "formula_output":
        action = decision.formula_output_action.model_dump(mode="json")
    elif decision.intent == "document":
        action = decision.document_action.model_dump(mode="json")
    elif decision.intent == "workspace_action":
        action = decision.workspace_action.model_dump(mode="json")
    elif decision.intent == "scope":
        action = {"type": "change_scope", "workspace_id": str(workspace["workspace_id"]),
                  "request": decision.scope_change.model_dump(), "expected_filter": workspace.get("row_filter")}
    elif decision.intent == "operation":
        action = {"type": "configure_operation", "operation": decision.operation.model_dump()}
    elif decision.intent == "similarity":
        action = {"type": "configure_similarity", "similarity": decision.similarity.model_dump()}
    elif decision.intent == "group_review":
        # 묶음 검토 보류: 재사용 여부 검토 후 아래 연결과 보관 코드를 삭제한다.
        # action = {"type": "open_group_review", "column_ids": decision.analysis_column_ids,
        #           "request": decision.group_review_request.model_dump() if decision.group_review_request else None}
        answer = "묶음 검토는 현재 사용하지 않습니다. 작업 범위는 채팅으로 지정하세요."
    elif decision.intent == "cleaning_help":
        action = {"type": "open_cleaning_help", "column_ids": decision.analysis_column_ids}
    elif decision.intent == "investigation":
        action = {"type": "open_investigation"}
    elif decision.intent == "recommendation":
        action = {"type": "analyze_data", "column_ids": decision.analysis_column_ids}
    return action, answer


async def process_chat(*, runtime, repository, formula_jobs: dict, operation_jobs: dict, conversation_id: str,
                       request_id: str, message: str, workspace=None, advice_requested: bool = False, review_sheets=None,
                       formula_question=None) -> dict:
    async with repository.edit(conversation_id) as conversation:
        for turn in conversation.turns:
            if turn.request_id == request_id:
                if (turn.question != message or turn.request_context != workspace
                        or turn.advice_requested != advice_requested or turn.review_sheets != (review_sheets or [])
                        or turn.formula_question != formula_question):
                    raise ConflictError("같은 요청 ID에 다른 질문 또는 작업 대상이 전달됐습니다.")

                if turn.failure_type:
                    raise turn.failure_type(turn.answer)
                return dict(conversation_id=conversation_id, request_id=request_id,
                            answer=turn.answer, reasoning=turn.reasoning, ui_action=turn.ui_action)

        if len(conversation.turns) >= 100:
            raise ConflictError("개발용 대화 길이 제한입니다. 새 대화를 시작하세요.")

        state = conversation.workflow
        action, reasoning = None, []
        context = {}
        try:
            direct_advice = advice_requested or DIRECT_ADVICE_REQUEST.fullmatch(message)
            if direct_advice and not workspace:
                decision = RequestDecision(intent="clarify", answer="먼저 분석할 작업 시트를 준비해 주세요.")
            elif direct_advice:
                decision = RequestDecision(
                    intent="recommendation",
                    analysis_column_ids=resolve_advice_columns(workspace, None),
                    answer="대상 열의 전체 데이터를 읽어 조언을 준비하겠습니다.",
                )
            else:
                messages = []
                for turn in conversation.turns[-10:]:
                    question, answer = turn.model_history()
                    messages.extend([HumanMessage(content=question), AIMessage(content=answer)])
                messages.append(HumanMessage(content=message))
                context = build_task_context(state, formula_jobs, operation_jobs=operation_jobs,
                                             conversation_id=conversation_id, workspace=workspace,
                                             investigation=investigation_context(conversation, workspace, review_sheets))
                from services.agent_runs.service import active_context
                context["agent_run"] = active_context(conversation, workspace)
                context["user_request"] = message
                if formula_question and not workspace:
                    context["formula_question"] = formula_question
                decision, reasoning = await route_request(runtime, messages, task_context=context,
                    log_context={"conversation_id": conversation_id, "request_id": request_id},
                    pdf_documents=conversation.documents)
            answer = decision.answer
            if decision.intent == "agent":
                from services.agent_runs.service import start_run
                run = start_run(conversation, decision, workspace, message, operation_jobs, formula_jobs, request_id)
                if history_summary(context):
                    run.pdf_context_summary = history_summary(context)
                action = {"type": "agent_run", "run_id": run.id}
            else:
                from services.agent_runs.service import pause_active
                pause_active(conversation)
                action, answer = decision_action(decision, workspace)
        except ConflictError:
            raise
        except Exception as error:
            failure = processing_error(error)
            log_event("chat.processing_failed", level="ERROR", conversation_id=conversation_id,
                      request_id=request_id, stage="decision", error_type=type(error).__name__,
                      cause_type=type(error.__cause__).__name__ if error.__cause__ else None,
                      error_message=str(failure), **error_details(error))
            if isinstance(error, ServiceError):
                raise
            raise type(failure)(str(failure) + " 이번 요청에서는 셀을 변경하지 않았어.") from error

        await conversation.save_turn(StoredTurn(
            request_id=request_id, question=message, answer=answer, reasoning=reasoning,
            ui_action=action, request_context=workspace, review_sheets=review_sheets or [], advice_requested=advice_requested,
            formula_question=formula_question,
            model_question=history_summary(context), model_answer=history_summary(context),
        ))
        if decision.intent == "start_task":
            state.task_type = workspace["task_type"] if workspace and decision.task_type == "formula" else decision.task_type
            state.pending_intent, state.phase = None, "WAITING_SELECTION"
            if decision.task_type != "formula":
                state.active_formula_job_id = None

        elif workspace and decision.intent in {"operation", "similarity", "cleaning_help", "recommendation", "group_review", "scope"}:
            state.task_type, state.pending_intent, state.phase = workspace["task_type"], None, "WORKSPACE_READY"
            state.active_formula_job_id = None

        elif decision.intent == "formula_reply" and decision.formula_reply.action == "cancel":
            state.active_formula_job_id = state.pending_intent = state.task_type = None
            state.phase = "IDLE"
        elif decision.intent == "clarify" and not workspace and not formula_question:
            state.pending_intent = state.pending_intent or message
            state.phase = "WAITING_TASK_TYPE"

        return dict(conversation_id=conversation_id, request_id=request_id,
                    answer=answer, reasoning=reasoning, ui_action=action)
