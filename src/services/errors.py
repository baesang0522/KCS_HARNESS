"""업무 오류. HTTP 상태 코드 변환은 API에서 담당한다."""

from pathlib import Path
import json


# Excel에서 재확인해야 하는 오류도 문구 자체는 서버에서 한 번만 관리한다.
SHARED_MESSAGES = json.loads(Path(__file__).with_name("error_messages.json").read_text(encoding="utf-8"))


TOOL_SETTINGS_ERROR = "AI가 작업 설정을 올바르게 만들지 못했어. 이번 단계에서는 셀을 변경하지 않았어. 작업 대상과 설정을 확인해 줘."
RESPONSE_FORMAT_ERROR = "AI 응답 형식이 올바르지 않아 결과를 중단했어. 모델 응답 상태를 확인해 줘."
EMPTY_RESPONSE_ERROR = "AI가 빈 응답을 반환해 결과를 만들지 못했어. 모델 응답 상태를 확인해 줘."
EVIDENCE_ERROR = "AI가 분석 대상에 없는 행을 근거로 제시해서 결과를 중단했어. 분석 대상과 근거를 확인해 줘."
INTERNAL_ERROR = "작업 처리 중 내부 오류가 발생했어. 실행 기록을 확인해 줘."


class ServiceError(Exception):
    pass


class NotFoundError(ServiceError):
    pass


class ConflictError(ServiceError):
    pass


class RequestCancelled(ConflictError):
    pass


class ModelProcessingError(ServiceError):
    pass


class ModelResponseError(ModelProcessingError):
    """모델 응답 검증 실패. 호출자가 기존 응답 수정 재시도를 적용할 수 있다."""


class InternalProcessingError(ServiceError):
    pass


def processing_error(error: Exception) -> ServiceError:
    """알려진 실패만 안내로 바꾸고 내부 예외 원문은 노출하지 않는다."""
    from httpx import TimeoutException, TransportError
    from openai import APIConnectionError, APIStatusError, APITimeoutError

    if isinstance(error, ServiceError):
        return error
    if isinstance(error, (TimeoutError, TimeoutException, APITimeoutError)):
        return ModelProcessingError("AI 응답 시간이 초과돼 작업을 중단했어. 모델 응답 상태를 확인해 줘.")
    if isinstance(error, (ConnectionError, TransportError, APIConnectionError)):
        return ModelProcessingError("AI 서버에 연결하지 못해 작업을 중단했어. 연결 상태를 확인해 줘.")
    if isinstance(error, APIStatusError):
        return ModelProcessingError("AI 서버가 요청을 처리하지 못했어. 서버 상태와 사용 권한을 확인해 줘.")
    return InternalProcessingError(INTERNAL_ERROR)


class DocumentError(ServiceError):
    pass


class RepeatedReadError(ValueError):
    """Let the planner correct a repeated read before another Excel round trip."""
