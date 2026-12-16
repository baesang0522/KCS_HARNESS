from uuid import uuid4

from api.sessions import TaskpaneSession


def session_headers(app):
    """라우터 단위 테스트가 준비한 저장소를 작업창 하나에 연결한다."""
    session_id = str(uuid4())
    app.state.sessions = {session_id: TaskpaneSession(
        conversations=app.state.conversations,
        operation_jobs=getattr(app.state, "operation_jobs", {}),
        formula_jobs=getattr(app.state, "formula_jobs", {}),
    )}
    return {"X-Session-ID": session_id}
