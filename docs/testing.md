# CI와 로컬 업무 데이터 검증

자동 테스트는 코드의 회귀를 확인하고, 실제 업무 데이터 검증은 로컬에서 별도로 수행한다. CI 통과가 실제 Excel 화면·계산 결과·업무용 PDF 추출·모델 해석의 검증 완료를 뜻하지 않는다.

## GitHub Actions 자동 테스트

[CI 워크플로](../.github/workflows/ci.yml)는 PR 생성·재개·커밋 업데이트와 `main` push에 실행된다. PR에서는 GitHub가 만든 임시 병합 커밋을 검사하므로 PR head와 기준 브랜치가 함께 반영된다. 경로별 제외나 테스트 건너뛰기는 두지 않는다.

| 검사 | 환경과 실행 명령 |
| --- | --- |
| `Backend tests` | Ubuntu 24.04, Python 3.12, uv 0.12.6. `uv sync --locked --python 3.12` 후 `PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/backend -p 'test_*.py'` |
| `Frontend tests` | Ubuntu 24.04, Node.js 24. `node --test tests/frontend/*.cjs` |

두 검사는 별도 job이라 한쪽이 실패해도 다른 쪽 결과를 확인할 수 있다. 프론트 테스트는 Node 내장 테스트 실행기와 저장소의 대역만 사용하므로 npm 패키지 설치가 필요 없다. Python 패키지는 `uv.lock`을 그대로 사용하며 CI에서 잠금 파일을 다시 만들지 않는다. Actions는 공식 저장소의 커밋 SHA로 고정한다.

PR의 Checks 또는 저장소 Actions에서 최신 커밋의 두 job과 테스트 실행 단계 결과를 확인한다. 명령으로는 `gh pr checks <PR URL>`과 `gh run view <실행 ID> --repo baesang0522/KCS_HARNESS`를 사용한다. 이전 커밋의 성공이나 검사 없음·대기·실패를 통과로 보지 않는다. 이 워크플로는 브랜치 보호 설정이나 자동 병합을 구성하지 않는다.

## 자동 테스트 입력과 파일 의존성

| 테스트·보조 코드 | 사용하는 입력과 파일 |
| --- | --- |
| `tests/backend/test_documents.py`의 `pdf_bytes()` | 코드에 적힌 합성 문자열·도형으로 메모리에서 PDF를 생성한다. 실제 업로드·추출 경로를 검사한다. |
| `tests/backend/test_pdf_tables.py`의 `table_pdf()` 및 이를 사용하는 PDF 진단·혼합 추출 테스트 | 합성 표를 임시 디렉터리에 PDF로 생성하고 추출한다. 업무용 PDF를 읽지 않는다. |
| `tests/backend/test_prompt_startup.py` | `tests/fixtures/runtime.yml`로 YAML 로딩과 실제 런타임·프롬프트 초기화를 검사한다. `src/config.yml`의 로컬 설정을 읽지 않고, 실제 네트워크 연결 시도는 실패시킨다. |
| 나머지 백엔드 API·모델 테스트 | 코드 내 문자열·행·객체, `AsyncMock`, HTTP 대역을 사용한다. Codex 실행 테스트도 subprocess를 대체하므로 CLI 인증이 필요 없다. |
| `tests/helpers/excel_mock.cjs`, `taskpane_dom.cjs`, `investigation_host.cjs` | 메모리의 셀·시트·DOM 대역과 `src/static/excel/`의 HTML·JS, `src/services/error_messages.json`을 읽는다. 실제 Excel 설치·통합문서가 필요 없다. |
| `tests/frontend/test_group_review.cjs` | 저장소의 `tests/helpers/group_review_fixture.html`을 읽는다. |

검토한 자동 테스트에는 로컬 업무용 Excel·PDF·CSV 의존성이 없다. 합성 PDF의 파일 입출력과 파서 검증은 그대로 실행한다. 테스트에 표시되는 PDF 파일명은 합성 데이터 또는 대역의 메타데이터이며 실제 업무 파일을 요구하지 않는다.

CI에는 업무용 파일·개인정보·비밀 설정·API 키를 추가하지 않는다. 모델 서버를 실행하거나 실제 Excel을 설치하지 않으며, 업무 데이터나 로그를 artifact로 업로드하는 단계도 없다. 이후 로컬 업무 파일을 요구하는 테스트가 생기면 해당 테스트·파일 의존성과 필요한 조치를 보고한다. 파일을 올리거나 테스트를 조용히 삭제·건너뛰어 통과시키지 않는다.

## 개발용 Codex와 Gemma 누적 검증

평소 개발·반복 확인은 `external-codex`의 `gpt-5.6-sol`을 사용한다. 추론 설정 `none`은 이 앱의 Codex 호출에만 적용한다. 기존 `external`의 Gemma4 12B 연결과 내부 설정은 보존한다. 프로필은 `src/settings.py`의 `load_settings()`에서 선택하고, `src/runtime.py`의 `create_runtime()`은 provider에 따라 `CodexModel` 또는 기존 llama.cpp 어댑터를 생성한다.

사용자가 **“이때까지 변경점 전부 테스트해보자”** 또는 같은 의미로 요청하면 다음 절차로 Gemma 누적 검증을 수행한다.

1. 마지막 Gemma 검증 기록의 커밋과 현재 코드·미커밋 변경을 대조해 변경 목록을 만든다. 기록이 없으면 현재 기능과 누적 변경을 기준으로 검증 범위를 정하고 기준 미확인을 보고한다.
2. 로컬 llama.cpp의 Gemma4 12B 모델 ID와 연결 상태를 확인한다. 연결이 안 되면 중단 사유를 보고하며 Codex로 몰래 대체하지 않는다.
3. 모델 없이 실행하는 전체 백엔드·프론트엔드 회귀 테스트와, 변경별로 필요한 Gemma 실모델 시나리오를 수행한다. 입력, 기대한 도구·인자·결과, 실제 결과·실패·미검증을 구분한다. 기존 합성 평가 스크립트만으로 모든 기능을 검증했다고 기록하지 않는다.
4. 실제 Excel·PDF 동작이 관련된 변경은 아래 업무 데이터 검증 절차도 수행한다. 준비되지 않은 데이터나 실행 환경 때문에 못 한 항목은 미검증으로 남긴다.
5. 검증 커밋, 미커밋 변경 유무, 모델 ID·설정, 변경별 결과와 미검증을 로컬 `reports/analysis/`에 기록해 다음 누적 검증의 기준으로 삼는다. 업무 데이터·원문 로그는 공유하지 않는다.

```sh
# 개발 중 실제 Codex 호출을 사용하는 합성 평가
PYTHONPATH=src KCS_ENV=external-codex .venv/bin/python scripts/evaluate_agent.py

# 누적 검증 시 실제 Gemma 호출을 사용하는 합성 평가
PYTHONPATH=src KCS_ENV=external .venv/bin/python scripts/evaluate_agent.py

# Gemma 연결로 앱을 실행해 Excel에서 확인
KCS_ENV=external ./start-external.sh
```

기존 서버를 재시작하면 메모리의 대화·작업이 사라지므로 진행 중 작업을 먼저 확인한다. 검증 후 평소 개발은 `KCS_ENV=external-codex ./start-external.sh`로 돌아간다. Codex 통과는 Gemma나 내부 모델의 통과가 아니며, 내부 반영 전 실제 내부 모델 검증은 별도로 남는다. 위 요청은 개발 Agent에게 하는 운영 지시이고 앱 채팅의 명령을 추가하는 변경은 아니다.

## 로컬 자동 테스트와 업무 데이터 검증

Worktree 루트에서 CI와 같은 자동 테스트를 실행할 수 있다.

```sh
uv sync --locked --python 3.12
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/backend -p 'test_*.py'
node --test tests/frontend/*.cjs
```

실제 업무 검증은 다음 순서로 별도 수행한다.

1. 사용할 커밋 SHA를 기록하고 승인된 업무 데이터의 복사본을 저장소 밖의 로컬 폴더에 준비한다. 원본은 보존하며 Excel·PDF·CSV, 개인정보와 비밀 설정을 커밋하지 않는다.
2. [README 실행 안내](../README.md#실행)에 따라 로컬 모델 서버·앱 서버와 Excel 추가 기능을 준비한다. 실제 모델·Excel이 필요한 검증이며 CI 환경과 구분한다.
3. [사용 안내](usage.md)와 [단계별 선별 안내](condition-workflow.md)에 따라 변경 관련 시나리오를 수행한다. PDF 추출 표·문장을 원문과 대조하고, Excel 미리보기·적용 결과와 대상 밖 값 보존을 확인한다. 사용한 경우 필터·수식 계산·중지·실패 복구도 실제 화면에서 확인한다.
4. 기대 결과와 실제 결과, 실패 조건, 미검증 항목을 로컬 기록으로 남긴다. PR에는 민감 내용을 제외한 시나리오·판정·검증 환경·커밋 SHA만 보고한다. 업무 파일·화면 캡처·원문 로그를 GitHub에 첨부하지 않는다.

`scripts/evaluate_agent.py`와 `scripts/evaluate_routing.py`는 실제 모델을 호출하는 별도 평가다. 합성 입력을 쓰더라도 실제 Excel·업무 PDF 검증을 대신하지 않으며 CI에는 포함하지 않는다. 로컬 모델 호출 로그에는 업무 내용이 남을 수 있으므로 공유할 검증 요약과 원문 로그를 구분한다.

## 오류 안내와 실패 상태 회귀

실패 검증은 실제 모델 장애나 업무 파일 대신 모델·Excel 대역으로 실행한다. `test_failure_lifecycle.py`, `test_advice_progress.py`, `test_agent_runs.py`, `test_workflow.py`와 프론트의 `test_chat_help.cjs`, `test_operation_transition.cjs`, `test_formula_controller.cjs`, `test_formula_recovery.cjs`에서 실패 직후 상태뿐 아니라 다음 요청까지 확인한다.

1. 채팅 요청은 `services/chat/service.py`의 `process_chat()`에서 `agents/request_graph.py`의 `run_request_graph()`로 전달된다. 잘못된 도구 인자는 기존처럼 한 번 수정 기회를 주지만, 끝내 실패하면 추가 질문이 아닌 오류로 종료한다. 정상 `ask_user`는 그대로 질문을 반환한다.
2. `services/errors.py`의 `processing_error()`는 연결·시간 초과·모델 서버 거절을 구분하고, 알려지지 않은 예외는 원문 없이 내부 오류로 바꾼다. 구조화 응답과 근거 행 검증은 `models/structured.py`의 `ask()`와 `services/recommendation/analysis.py`의 `check_evidence()`가 담당한다. 요청·실행 ID가 붙은 기존 로그에서 실패 단계, 예외 종류와 원인을 확인한다.
3. `services/recommendation/service.py`의 `process_recommendation()`은 실패한 분석의 진행 문구와 실행 동작을 정리하고, 같은 요청 ID의 재전송에도 원래 실패를 반환한다. `api/errors.py`가 실패를 확정한 응답에 `failed: true`를 붙이면 `chat/chat.js`는 오래된 요청 문맥을 버린다. 연결 유실만으로는 서버 작업의 실패를 확정하지 않는다.
4. 정제의 `operations/operations.js`는 승인 요청 전 검증 실패 시 서버 작업을 `FAILED`로 기록하고 화면 미리보기도 닫는다. 수식의 `formula/formula.js`는 승인 응답의 계획이 일치하고 쓰기 함수 호출 전임을 확인한 경우에만 `/not-applied`로 기록한다. `services/formula/service.py`의 `formula_not_applied()`는 승인 ID·상태와 쓰기 증거 유무를 검사한다. 확인 응답이 유실되거나 쓰기를 시작했으면 기존 `UNKNOWN` 및 ‘쓰기 결과 확인’을 유지한다.
5. `services/agent_runs/service.py`의 `advance()`는 실패한 단계에서 멈추고 이미 완료한 단계 수를 안내한다. 완료 결과, 사용자 편집, 작업 범위와 PDF 검토 내용은 되돌리지 않는다. 실패한 미리보기는 다시 적용하지 않고 새 요청으로 준비한다.

자동 테스트 통과와 실제 모델·Excel 검증은 별개다. 실제 모델 응답 품질, Office 호스트의 쓰기·계산 결과는 위 로컬 검증 절차에서 따로 확인한다.
