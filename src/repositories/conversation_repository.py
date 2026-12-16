import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from uuid import uuid4

from repositories.session_records import total_records
from services.chat.state import WorkFlowState
from services.investigation.schemas import InvestigationState
from services.errors import ConflictError, NotFoundError, ServiceError


class ConversationNotFound(Exception):
    pass


@dataclass
class StoredTurn:
    request_id: str
    question: str
    answer: str
    reasoning: list[str]
    ui_action: dict | None = None
    request_context: dict | None = None
    review_sheets: list[dict] = field(default_factory=list)
    advice_requested: bool = False
    recommendation_progress: str | None = None
    failure_type: type[ServiceError] | None = None
    model_question: str | None = None
    model_answer: str | None = None
    formula_question: dict | None = None

    def model_history(self):
        """화면에는 원문 답변을 보존하고 다음 추론에는 조회 위치만 전달한다."""
        return (self.question if self.model_question is None else self.model_question,
                self.answer if self.model_answer is None else self.model_answer)


@dataclass
class MemoryConversation:
    agent_runs: dict = field(default_factory=dict)
    active_agent_run_id: str | None = None
    documents: dict = field(default_factory=dict)
    investigation: InvestigationState = field(default_factory=InvestigationState)
    turns: list[StoredTurn] = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    workflow: WorkFlowState = field(default_factory=WorkFlowState)
    recommendation_hashes: dict[str, str] = field(default_factory=dict)
    active_requests: dict[str, asyncio.Task] = field(default_factory=dict)
    cancelled_requests: set[str] = field(default_factory=set)

    async def save_turn(self, turn: StoredTurn) -> None:
        self.turns.append(turn)


class MemoryConversationRepository:
    def __init__(self, records=None):
        self._conversations = {} if records is None else records

    async def create(self) -> str:
        if total_records(self._conversations) >= 100:
            raise ValueError("개발용 대화 개수 제한에 도달했습니다.")
        conversation_id = str(uuid4())
        self._conversations[conversation_id] = MemoryConversation()
        return conversation_id

    def investigation_snapshot(self, conversation_id: str) -> InvestigationState:
        conversation = self._conversations.get(conversation_id)
        if conversation is None:
            raise ConversationNotFound(conversation_id)
        # PDF 추출은 별도 상태를 만들고 완료 시 교체한다. 읽기 조회는 장시간 모델 잠금을
        # 기다리지 않고 마지막 저장 상태를 복사한다. 이 구간에는 await가 없다.
        return conversation.investigation.model_copy(deep=True)

    def recommendation_progress(self, conversation_id: str, request_id: str) -> str:
        conversation = self._conversations.get(conversation_id)
        if conversation is None:
            raise ConversationNotFound(conversation_id)
        # 분석이 대화 잠금을 보유하므로 진행 문구는 잠금을 기다리지 않고 읽는다.
        turn = next((turn for turn in conversation.turns if turn.request_id == request_id), None)
        if turn is None:
            raise NotFoundError("원래 조언 요청을 찾을 수 없습니다.")
        return turn.recommendation_progress or "AI 분석을 준비하고 있습니다…"

    @asynccontextmanager
    async def request(self, conversation_id: str, request_id: str):
        conversation = self._conversations.get(conversation_id)
        if conversation is None:
            raise ConversationNotFound(conversation_id)
        if request_id in conversation.cancelled_requests:
            raise ConflictError("중지한 요청입니다. 새 요청으로 보내세요.")
        if request_id in conversation.active_requests:
            raise ConflictError("같은 요청이 이미 처리 중입니다.")

        task = asyncio.current_task()
        conversation.active_requests[request_id] = task
        try:
            yield
        except asyncio.CancelledError:
            if request_id in conversation.cancelled_requests:
                raise ConflictError("사용자가 요청을 중지했습니다.") from None
            raise
        finally:
            conversation.active_requests.pop(request_id, None)

    def cancel_request(self, conversation_id: str, request_id: str):
        conversation = self._conversations.get(conversation_id)
        if conversation is None:
            raise ConversationNotFound(conversation_id)
        if request_id not in conversation.cancelled_requests:
            if len(conversation.cancelled_requests) >= 100:
                raise ConflictError("개발용 중지 기록 제한입니다. 새 대화를 시작하세요.")
            conversation.cancelled_requests.add(request_id)

        conversation.documents.pop(request_id, None)
        for run in conversation.agent_runs.values():
            if run.request_id == request_id and run.status not in {"COMPLETED", "CANCELLED"}:
                run.status = "CANCELLED"
                run.answer = "조사 실행을 중지했습니다. 이미 시작한 쓰기는 결과 확인이 필요합니다."

        # 처리 중인 요청이 대화 잠금을 잡고 있으므로 취소 경로에서는 잠금을 기다리지 않는다.
        task = conversation.active_requests.get(request_id)
        if task is not None and not task.done() and not task.cancelling():
            task.cancel()
        for turn in conversation.turns:
            if turn.request_id == request_id:
                turn.answer = "사용자가 요청을 중지했습니다."
                turn.reasoning = []
                turn.ui_action = None
                turn.recommendation_progress = "요청을 중지했습니다."
        return {"status": "cancelled"}

    @asynccontextmanager
    async def edit(self, conversation_id: str):
        conversation = self._conversations.get(conversation_id)
        if conversation is None:
            raise ConversationNotFound(conversation_id)
        async with conversation.lock:
            yield conversation


def to_messages(turns: list[StoredTurn]) -> list[dict]:
    messages = []

    for turn in turns:
        messages.extend([
            {"role": "user", "content": turn.question},
            {"role": "assistant", "content": turn.answer}
        ])
    return messages
