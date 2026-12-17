"""Console diagnostics shared by chat and tool execution."""
import re
import time
from asyncio import CancelledError
from contextlib import asynccontextmanager, contextmanager, suppress
from contextvars import ContextVar
from json import dumps
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError

from services.errors import (EMPTY_RESPONSE_ERROR, EVIDENCE_ERROR,
                             RESPONSE_FORMAT_ERROR, TOOL_SETTINGS_ERROR, RequestCancelled, ServiceError, processing_error)


_trace = ContextVar("diagnostics", default=None)


@asynccontextmanager
async def diagnostics(failure_event=None, *, request_boundary=False):
    """Graph tasks share only their enclosing request's diagnostics."""
    token = _trace.set({}) if _trace.get() is None else None
    try:
        yield
    except Exception as error:
        # 세션 안에서도 엔드포인트의 최종 실패는 HTTP 응답으로 변환되기 전에 기록한다.
        if failure_event and (token is not None or request_boundary):
            log_event(failure_event, level="ERROR", error=error)
        raise
    finally:
        if token is not None:
            _trace.reset(token)


def started_at():
    with suppress(Exception):
        return time.perf_counter()


def collect(callback, *args, **kwargs):
    with suppress(Exception):
        callback(*args, **kwargs)


def remember(**fields):
    with suppress(Exception):
        trace = _trace.get()
        if trace is not None:
            trace.update(fields)


# Free text can itself contain JSON, credentials, cells or PDF excerpts.
_CONTEXT_KEYS = set("""
    workspace observation receipt selection agent_run agent_execution user_request user_reply goal
    question instruction context task_type phase pending_intent investigation active_formula_job
    rows sample_rows samples groups columns column_id column_ids row_ids row_count column_count
    read_results completed_jobs pages context_pages reference_sheets input_columns sheet_context
    validation_errors output condition operation settings rules answer message action name mode
    target_column_ids source_column_id target_column_id proposals reviews stage
""".split())


def redact(value):
    if isinstance(value, dict):
        result = {key: redact(value[key]) for key in _CONTEXT_KEYS if key in value}
        for key in ("row_count", "column_count"):
            if type(value.get(key)) is int:
                result[key] = value[key]
        ids = value.get("column_ids")
        if isinstance(ids, list):
            result["column_ids"]["item_types"] = [type(item).__name__ for item in ids[:8]]
        return result
    if isinstance(value, (list, tuple)):
        return {"count": len(value), "omitted": True}
    if isinstance(value, str):
        return {"chars": len(value)}
    return type(value).__name__


def _response(reply, tools):
    def calls(items):
        return [{"name": item["name"] if item.get("name") in tools else "unknown",
                 "args": redact(item.get("args"))} for item in items]

    reason = getattr(reply, "response_metadata", {}).get("finish_reason")
    return dict(response=redact(getattr(reply, "content", reply)),
                finish_reason=reason if reason in ("stop", "length", "tool_calls", "content_filter", None) else "unknown",
                tool_calls=calls(getattr(reply, "tool_calls", [])),
                invalid_tool_calls=calls(getattr(reply, "invalid_tool_calls", [])))


def _usage(reply):
    usage = (getattr(reply, "usage_metadata", None)
             or getattr(reply, "response_metadata", {}).get("token_usage") or {})
    return {key: usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens",
                                       "input_tokens", "output_tokens") if type(usage.get(key)) is int}


def model_input(context, *, stage, attempt, content=None):
    remember(task_context=context, stage=stage, attempt=attempt, reply=None)
    if content is not None:
        remember(context_chars=len(content))


def tool_input(name, arguments):
    trace = _trace.get()
    if trace is not None:
        trace.setdefault("executed_tools", []).append((name, arguments))


def model_output(reply):
    remember(reply=reply)
    with suppress(Exception):
        trace = _trace.get()
        if trace is not None:
            totals = trace.setdefault("token_usage", {})
            for key, count in _usage(reply).items():
                totals[key] = totals.get(key, 0) + count


def error_details(error):
    """화면 안내와 별도로 원문·로컬 변수 없이 진단 가능한 정보만 남긴다."""
    from openai import APIStatusError

    details = {}
    if isinstance(error, APIStatusError):
        if type(error.status_code) is int and 100 <= error.status_code <= 599:
            details["upstream_status"] = error.status_code
        known_codes = {"insufficient_quota", "rate_limit_exceeded", "invalid_api_key",
                       "model_not_found", "context_length_exceeded", "account_deactivated",
                       "billing_hard_limit_reached", "permission_denied", "server_error",
                       "invalid_request_error"}
        details["upstream_code"] = error.code if isinstance(error.code, str) and error.code in known_codes else "unknown"
    source_root = Path(__file__).resolve().parents[1]
    frame = error.__traceback__
    while frame is not None:
        try:
            source = Path(frame.tb_frame.f_code.co_filename).resolve().relative_to(source_root)
        except ValueError:
            pass
        else:
            details["error_location"] = {"file": source.as_posix(), "function": frame.tb_frame.f_code.co_name, "line": frame.tb_lineno}
        frame = frame.tb_next
    return details


def _failure(trace, error):
    tools = trace.get("tools", {})
    result = {}
    for key in ("task_context", "arguments", "user_request"):
        if key in trace:
            result[key] = redact(trace[key])
    if "executed_tools" in trace:
        result["executed_tools"] = [{"name": name, "arguments": redact(args)}
                                    for name, args in trace["executed_tools"]]
    if "tools" in trace:
        result["tools"] = list(tools)
    if "messages" in trace:
        history = trace["messages"]
        if "model_messages" in trace:
            history = trace["model_messages"][2:]
        result["messages"] = [{"role": item.type, "content": redact(item.content)} for item in history]
    if trace.get("reply") is not None:
        result.update(_response(trace["reply"], tools))
    if error is None:
        return dict(result, error_type="ClientFailure", error_message="클라이언트가 작업 실패를 보고했습니다.")
    cause = error.__cause__
    if cause:
        result["cause_type"] = type(cause).__name__
    original = cause or error
    result.update(error_details(original))
    if cause and "error_location" not in result:
        result.update(error_details(error))
    result["error_type"] = type(original).__name__
    if isinstance(original, ValidationError):
        result["validation_count"] = original.error_count()
        # Pydantic builds the full list even for one error. Use the model retry summary budget.
        if original.error_count() <= 8:
            errors = original.errors(include_url=False, include_input=False, include_context=False)
            known = {"string_type", "missing", "value_error", "json_invalid", "extra_forbidden",
                     "int_type", "literal_error", "list_type", "dict_type", "model_type", "too_short", "too_long"}
            result["validation_errors"] = [
                {"type": item["type"] if item["type"] in known else "other",
                 "loc": [key for key in item["loc"] if key in _CONTEXT_KEYS]}
                for item in errors
            ]
        message = "입력 또는 응답 형식이 올바르지 않습니다."
    elif isinstance(original, ServiceError):
        if original.args and original.args[0] in (TOOL_SETTINGS_ERROR, RESPONSE_FORMAT_ERROR, EMPTY_RESPONSE_ERROR, EVIDENCE_ERROR):
            message = original.args[0]
        else:
            message = "요청을 처리하지 못했습니다."
    elif isinstance(original, ValueError):
        message = "입력 또는 응답 검증에 실패했습니다."
    else:
        message = str(processing_error(original))
    result["error_message"] = trace.get("cli_message", message)
    return result


# Only identifiers from validated requests and application-controlled labels are printable.
_LABELS = set("""
    conversation_id request_id origin_request_id graph_id run_id step_id workspace_id job_id
    preview_id document_id job_kind status previous_status reported_status operation_kind output_mode
    task_type stage mode method conclusion reason field tool_name error_type
""".split())
_METRICS = set("""
    attempt will_retry elapsed_ms context_chars tool_count row_count column_count group_count block_count
    selected_count batch_count batch_row_count result_row_count changed_count result_column_count replayed
    exit_code page_number source_id upload_bytes page_count table_count direct_conditions evidence_count
    unknown_count available_count offset sources next_sources model_timeout conditions
""".split())


def log_event(event: str, *, level="INFO", error=None, reply=None, prepare=None, started=None, **fields) -> None:
    try:
        trace = _trace.get()
        if trace is None:
            trace = {}
        if isinstance(error, RequestCancelled):
            event = event.removesuffix(".failed") + ".cancelled"
            level = "INFO"
            fields["status"] = "CANCELLED"
        if level == "ERROR" and trace.get("logged"):
            return
        if level == "ERROR" and started is None:
            started = trace.get("started")
        if started is not None:
            fields["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
        if prepare:
            with suppress(Exception):
                fields.update(prepare())
        if level != "INFO" or isinstance(error, RequestCancelled):
            fields = {**trace.get("ids", {}), **fields}
            for key in ("request_id", "document_id"):
                if key in trace:
                    fields[key] = trace[key]
        if level == "ERROR":
            for key in ("attempt", "stage", "reason", "exit_code", "offset", "page_number", "source_id"):
                if key in trace:
                    fields[key] = trace[key]
            event = trace.get("failure_event", event)
            fields["will_retry"] = False
        elif level == "WARNING" and error is not None:
            fields["error_type"] = type(error).__name__
        if fields.get("status") == "UNKNOWN":
            fields["reason"] = "unconfirmed_write"
            if level == "INFO":
                level = "WARNING"
        data = {key: value for key, value in fields.items()
                if (key in _METRICS and type(value) in (int, float, bool))
                or (key in _LABELS and isinstance(value, (str, UUID)))}
        call_id = fields.get("tool_call_id")
        if isinstance(call_id, str) and re.fullmatch(r"call[-_][a-zA-Z0-9]{1,32}", call_id):
            data["tool_call_id"] = call_id
        if level == "ERROR":
            with suppress(Exception):
                data.update(_failure(trace, error))
            if "error_type" not in data:
                data["error_type"] = type(error).__name__
        usage = _usage(reply) if reply is not None else None
        if level == "ERROR" or event in ("formula.preview.completed", "recommendation.completed", "pdf.extraction.completed"):
            usage = trace.get("token_usage")
            if "context_chars" in trace:
                data["context_chars"] = trace["context_chars"]
        if usage:
            data["token_usage"] = usage
        print(dumps({
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "level": level, "event": event, **data,
        }, ensure_ascii=False, default=str), flush=True)
        if level == "ERROR":
            trace["logged"] = True
    except Exception:
        pass


@contextmanager
def job_event(event, source, kind, *, job=None, **details):
    ids = {}
    started = started_at()
    with suppress(Exception):
        ids = dict(conversation_id=source.conversation_id, origin_request_id=source.origin_request_id,
                   job_id=getattr(source, kind + "_job_id"), job_kind=kind, workspace_id=source.workspace_id)
        if event != "operation.preview" or job is None or not job._preview_counts:
            log_event(event + ".started", **ids, **details)
    try:
        yield details
    except (Exception, CancelledError) as error:
        log_event(event + ".failed", level="WARNING" if isinstance(error, CancelledError) else "ERROR",
                  **ids, **details, error=error, started=started)
        with suppress(Exception):
            if event == "operation.preview" and job is not None and isinstance(error, Exception):
                job._preview_failed = True
        raise
    else:
        with suppress(Exception):
            if started is not None:
                details["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
            if event == "operation.preview" and job is not None:
                job._preview_failed = False
                counts = job._preview_counts
                counts["batch_count"] = counts.get("batch_count", 0) + 1
                for key in ("result_row_count", "changed_count", "elapsed_ms"):
                    counts[key] = counts.get(key, 0) + details.get(key, 0)
                return
            status = details.get("status")
            if event == "operation.status" and job is not None and job._preview_counts:
                if status == "PREVIEW_READY":
                    log_event("operation.preview.completed", **ids, **job._preview_counts,
                              selected_count=job.selected_count, status=status)
                else:
                    details.update(job._preview_counts)
                job._preview_counts.clear()
            failed = status == "FAILED" and not details.get("replayed")
            if event == "operation.status" and job is not None:
                failed = failed and not job._preview_failed
                job._preview_failed = False
            log_event(event + (".failed" if failed else ".completed"),
                      level="ERROR" if failed else "INFO",
                      **ids, **details)
