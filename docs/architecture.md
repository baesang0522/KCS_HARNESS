# 코드 지도

기준: 2026-11-20 리팩토링. 표의 코드 경로는 `src/` 기준이다. 현재 사용법은 [사용 안내](usage.md), 실행·테스트는 [README](../README.md)에 있다.

## 전체 흐름

```mermaid
flowchart TD
    UI[Excel 채팅] --> API[api/chat.py]
    API --> CHAT[services/chat/service.py]
    CHAT --> ROUTER[agents/request_router.py]
    ROUTER --> GRAPH[agents/request_graph.py]
    GRAPH --> TOOLS[agents/tools/ · execution_tools.py]
    TOOLS --> ACTION[검증한 결정과 ui_action]
    ACTION --> PANE[static/excel/taskpane.js]
    PANE --> EXCEL[기능 컨트롤러와 *_sheet.js]
    EXCEL --> RESULT[서버에 실제 실행 결과 회신]
```

도구가 반환하는 설정과 실제 Excel 쓰기 완료는 다르다. 모델은 행동을 선택하고, 서버는 입력·실행 상태를 검증하며, Excel 코드는 실제 현재 값을 읽고 쓴다. 일반 변경은 미리보기·사용자 적용을 거치며 대표 부호 그룹 연결은 현재 사용자가 100점 대표 부호 연결을 명시한 경우에만 자동 적용 경로를 제공한다.

목표 실행은 `services/agent_runs/service.py`와 `static/excel/chat/agent.js`가 단계 ID로 왕복한다. PDF는 `services/documents/`가 원문을 읽고 `services/investigation/extraction.py`가 조사 조건을 해석한다. Excel 검토 시트 수정 반영은 `documents/investigation.js` → `api/investigation.py` → `services/investigation/service.py`로 연결된다.

## 서버 시작과 외부 연결

| 위치 | 역할 |
| --- | --- |
| `main.py` | FastAPI 생성, 라우트·정적 파일·오류 처리 등록, 메모리 저장소 초기화 |
| `runtime.py` | 환경에 맞는 모델·프롬프트 조립과 수식용 모델 응답 처리 |
| `settings.py`, `config.yml` | 환경 선택과 모델 설정 검증 |
| `models/openai.py`, `llama_cpp.py`, `codex_adapter.py` | OpenAI 호환 서버·내부 모델·Codex CLI 연결 |
| `models/structured.py` | AI 의견과 PDF 추출이 공유하는 입력 예산·분할·모델 호출·구조화 응답 검증 |
| `prompts/loader.py`, `prompts/*.yml` | 프롬프트 읽기, 요청 도구·실행·수식·의견·조사 지시문 |
| `manifest.xml` | Excel 추가 기능의 진입점과 설정 |

루트 `start-external.sh`는 외부 모델용 서버 실행, `scripts/evaluate_routing.py`·`evaluate_agent.py`는 실제 모델을 호출하는 합성 데이터 점검이다.

## 프롬프트 역할과 수정 위치

프롬프트를 전부 합쳐 보내지 않는다. `request_graph.py`는 일반 요청에 `request_tools.yml`, 목표 실행 중에는 **대신** `execution.yml`을 사용한다. 대표 부호 연결을 현재 요청에서 명시한 경우만 `code_grouping.yml`을 추가한다. 수식 계획은 별도 모델 호출로 생성한다.

| 위치 | 담당하는 판단 |
| --- | --- |
| `prompts/request_tools.yml` | 최신 요청의 도구 선택, 입력 열 해석, 조사 조건·실행 기록·미리보기 후속 요청 |
| `prompts/execution.yml` | 실제 결과를 보고 다음 단계 선택, 완료한 작업 반복 방지, 유사도 매칭 적용 후 조건부 변경 |
| `prompts/formula.yml` | Excel 2021 수식 JSON, 실제 주소·전체 행 범위·참조 시트·빈 출력 위치, 검증 실패 수정 |
| `agents/tools/*.py`, `agents/execution_tools.py` | 각 도구의 인자·기본값·단일 작업 동작 설명과 검증 |
| `prompts/code_grouping.yml` | 명시적으로 요청한 100점 대표 부호 연결 절차 |
| `prompts/investigation.yml`, `recommendation.yml` | PDF 조건 추출, 데이터 분석 의견 생성 |

도구 선택 오류는 요청 분류, 다음 작업 누락은 실행, 잘못된 수식·범위는 수식 프롬프트에서 고친다. 같은 사례의 실행 절차를 요청 프롬프트에도 통째로 복사하지 않는다. 서로 독립된 모델 호출에서 필요한 안전 규칙(실제 열 ID, 미리보기와 적용 완료 구분 등)은 각 역할에 남긴다. 인자 설명은 도구 정의를 우선하며 실제 검증 코드를 프롬프트로 대체하지 않는다.

`PYTHONPATH=src KCS_ENV=external .venv/bin/python scripts/evaluate_routing.py`로 현재 설정 모델의 요청별 경로를 검사한다. 방법 안내/AI 분석, 정확 일치 Y/N 수식·실패 후 재요청, 명시한 참조/결과 열의 PDF 추출, 역할 변경, 현재/전체 조건부 변경, 교집합 선별, PDF 검토 전처리, 이전 목표 미승계, 유사도 매칭 전후와 단순 매칭 종료를 포함한다. 선택 도구뿐 아니라 실제 입력·결과 열 ID, 범위, 참조 시트, 반환값도 검사한다.

이 평가는 합성 문맥으로 모델과 기존 도구의 결정을 확인하며 Excel 셀을 읽거나 쓰지 않는다. 모델 호출 권한·비용이 필요하고 결과는 모델 응답에 따라 달라질 수 있다. `evaluate_agent.py`는 합성 Excel 응답을 통해 조회→비교→완료 왕복을 확인한다. 수식 검증 재시도·미리보기·적용 상태와 실제 계산 규칙은 `tests/backend/`, `tests/frontend/`의 자동 테스트에서 별도로 검증한다.

## 요청 입구와 모델의 도구 선택

| 위치 | 역할 |
| --- | --- |
| `api/router.py` | 기능별 API 등록 |
| `api/chat.py` | 대화 생성·조회·채팅·AI 의견·중지·진행 조회 |
| `api/agent_runs.py` | 목표 실행 조회·진행·작업 연결·일시 중지 |
| `api/operations.py`, `operation_jobs.py` | 계산 요청과 정제 작업 생성·미리보기·쓰기 시작·완료 기록 |
| `api/formula_jobs.py` | 수식 계획·승인·완료·완료 미확인 처리 |
| `api/documents.py`, `investigation.py` | PDF 첨부·조회·연결과 조사 조건 추출·검토 반영 |
| `api/write_recovery.py` | 쓰기 증거·현재 결과 확인 |
| `api/taskpane.py` | 화면 제공, JS·CSS 내용 해시, 공통 오류 문구 삽입 |
| `api/schemas.py`, `errors.py` | 채팅 요청·응답 계약, 입력·서비스 오류 응답 |
| `agents/request_router.py` | 도구 반환값을 결정 자료형으로 검사하고 현재 작업과 대조 |
| `agents/request_graph.py` | 모델 호출 → 도구 실행 → 입력 오류 수정 기회, 진단 로그 |
| `agents/request_tools.py` | 문맥별 도구 노출 조건과 기존 순서 조립 |
| `agents/tools/conversation.py` | 일반 답변·확인 질문·목표 시작·재개 |
| `agents/tools/workspace.py` | 작업 시작·범위 변경·열 역할·PDF 검토·AI 의견 요청 |
| `agents/tools/operations.py` | 정제·치환·분리·대표값·거래처 매칭·유사도와 출력 설정 |
| `agents/execution_tools.py` | 연속 실행용 실제 조회·비교·수식·대표 부호 그룹 연결, 일반 도구 재사용 |

`services/agent_runs/service.py`의 `validate_code_grouping_request`는 현재 사용자 원문 인용을 검증한다. `agents/execution_tools.py`의 도구 노출과 `request_graph.py`의 `prompts/code_grouping.yml` 추가도 이 요청 여부를 따른다. 일반 회사명 매칭 요청에는 대표 부호 연결을 붙이지 않는다.

도구를 추가하면 정의만 추가해서 끝내지 않는다. 결정 검증, `services/chat/service.py`의 `decision_action`, API 응답 형식, `taskpane.js`의 전달 경로, 실행 기능, 프롬프트·테스트까지 확인한다.

## 업무 처리와 저장 상태

| 위치 | 역할 |
| --- | --- |
| `services/chat/service.py` | 대화 이력·작업 문맥 구성, 요청 라우팅, 결정 → 화면 동작 변환 |
| `services/chat/state.py`, `services/chat/actions.py` | 대화 작업 상태와 문서·작업표·수식 위치 변경 자료형 |
| `services/agent_runs/schemas.py` | 목표 실행 요청·Excel 응답·메모리 실행 상태 |
| `services/agent_runs/service.py` | 시작·재개·작업 연결·조회 결과 검증·다음 단계·중복 실행 방지 |
| `services/investigation/schemas.py` | 조사 대상·근거·조건·검토 요청과 저장 상태 |
| `services/investigation/extraction.py` | PDF 표·모델 추출, 분할 입력, 근거 검증, 전체 성공 후 저장 |
| `services/investigation/service.py` | 수정 충돌 검사·조건 저장·작업표 연결·검토 반영·조사 문맥 |
| `services/operations/schemas.py` | 정제 설정·입출력·행 조건·작업표 문맥 검증 |
| `services/operations/rules.py`, `service.py` | 문자열 규칙·후보 추출과 실제 연산 결과 계산 |
| `services/operations/supplier_matching.py`, `model_matching.py` | 반영된 PDF 기준 목록과 작업표의 거래처·모델명 비교 |
| `services/operations/jobs.py` | 정제 작업·미리보기·적용 상태와 실행 이력 |
| `services/formula/schemas.py`, `planner.py`, `service.py` | 수식 데이터 형식, 계획 생성·범위 검증, 승인·완료 상태 |
| `services/documents/schemas.py`, `service.py`, `extractor.py` | PDF 자료형·용량 검사·별도 프로세스 추출 |
| `services/documents/tables.py`, `chunks.py` | 연속 표 인식·셀 분해·원문 근거 분할 |
| `services/recommendation/schemas.py`, `selection.py` | AI 의견 요청·결과 형식, 대상 열 조합의 빈도 상위 100개 선정 |
| `services/recommendation/analysis.py`, `service.py` | 분석·제안 검증과 대화 요청·결과 연결 |
| `services/workspace.py` | 기능 공통의 실제 열 ID 선택·검증 |
| `services/similarity.py` | 작업표 유사도 검사와 PDF 거래처 매칭에 쓰는 유사도 점수 계산 |
| `services/execution_history.py` | 같은 작업표의 정제·수식 이력을 모델 문맥에 연결 |
| `services/write_recovery.py` | 쓰기 증거와 현재 셀 관측으로 완료 여부 판정 |
| `services/errors.py`, `error_messages.json`, `debug_log.py` | 오류 종류·공통 문구·콘솔 진단 로그 |
| `repositories/conversation_repository.py` | 대화·문서·조사 상태, 요청 취소와 대화 잠금 |

`services/group_review.py`는 보류 기능의 요청 형식이다. `StrictModel`·`WorkspaceContext` 등 기존 연산 스키마는 이번에 추가로 나누지 않았다. 공통 검증을 쓴다는 이유만으로 형식을 전부 새 계층으로 옮기지는 않는다.

## Excel 화면과 실제 셀 처리

`static/excel/` 아래 경로다. `*_sheet.js`는 실제 Excel 접근, `*_ui.js`는 표시, 기능 이름의 `.js`는 진행을 맡는 기존 규칙을 따른다.

| 위치 | 역할 |
| --- | --- |
| `taskpane.html`, `taskpane.css` | 화면 배치와 스크립트 로딩 순서 |
| `taskpane.js` | Office 준비, 컨트롤러 연결, 로컬 명령·서버 동작 전달 |
| `chat/chat.js`, `task_messages.js` | 대화 전송·복원·중지, 채팅 결과·미리보기·적용/취소 |
| `chat/agent.js`, `agent_sheet.js` | 목표 실행 단계 왕복, 실제 행 조회와 재검증 |
| `workspace/workspace.js` | 현재 작업표·대상·마지막 결과 소유, 생성·복원·저장·결과 등록 |
| `workspace/workspace_actions.js` | 범위 계산·역할 지정·원본 열 가져오기. 작업표 상태를 별도로 보관하지 않음 |
| `workspace/workspace_sheet.js`, `workspace_copy.js` | 원본·작업 대상 읽기, 보관 시트·작업표 생성 |
| `workspace/workspace_store.js` | 통합문서 설정에 작업 연결 정보 저장·조회 |
| `workspace/workspace_ui.js`, `workspace_columns.js` | 작업 준비·열 추가 화면과 가져올 열 선택 |
| `workspace/source_columns.js`, `table_reader.js` | 원본 열을 행 ID에 맞춰 추가, 공용 표·열·행 읽기 |
| `workspace/result_dependencies.js` | 입력·범위 변경에 따른 후속 결과 재검토 판단 |
| `operations/operations.js`, `operations_ui.js` | 정제 미리보기·적용·최종 기록과 화면 표시 |
| `operations/operation_jobs.js`, `extraction_suggestions.js` | 서버 정제 작업 통신, 전체 대상 추출 패턴 추천 |
| `operations/operations_sheet.js` | 조건 행 읽기·셀 쓰기 |
| `common/write_recovery.js` | 정제·수식 쓰기 증거 수집과 완료 여부 확인·복구 화면 |
| `formula/formula.js`, `formula_ui.js` | 수식 계획·확인·적용 진행과 표시 |
| `formula/formula_sheet.js`, `workspace_formula.js` | 실제 수식 계산·값 고정, 작업표 입력·출력 범위와 결과 열 식별 |
| `documents/documents.js`, `documents.css` | PDF 첨부·목록·추출내용 패널 |
| `documents/investigation.js` | 조사 연결·조건 추출·검토 시트 수정 반영 |
| `documents/review_sheet.js`, `review_preprocess.js` | Excel 검토 시트 읽기·쓰기와 전처리 확인 |
| `similarity/similarity.js`, `similarity_sheet.js` | 유사도 요청·채팅 결과와 결과 시트 작성 |
| `recommendation/recommendation.js`, `recommendation_sheet.js` | 의견 대상 검증·전체 행 읽기·상위 조합 준비 |
| `common/` | API 통신, 마크다운 표시, 공통 오류 문구 |
| `assets/`, `vendor/` | 이미지와 외부 라이브러리. 업무 코드와 구분 |

## 상태와 실패 처리의 경계

- 작업표·대상·마지막 결과는 `workspace.js`가 소유한다. 규칙 모듈은 현재 상태를 받아 사용한다. 범위·역할 저장 실패 복원과 성공한 열별 저장도 컨트롤러가 맡는다.
- 요청 중지·대기 요청은 `chat.js`, 각 미리보기는 `operations.js`·`formula.js`가 관리한다.
- 서버의 단계 상태는 `agent_runs/service.py`, 정제·수식 쓰기 상태는 각 작업 서비스가 관리한다. 실제 결과를 확인하지 않고 완료로 바꾸지 않는다.
- PDF 수정 반영 준비는 서버 상태 조회와 Excel 읽기 단계를 표시하고 기존 채팅 중지 버튼으로 대기를 해제한다. 중지 후 늦은 읽기 결과는 미리보기를 만들지 않는다. 조사 상태 GET은 모델 처리의 대화 잠금을 기다리지 않고 마지막 저장 상태의 복사본을 반환하며, 수정 API의 잠금·revision 검사는 유지한다.
- 셀 쓰기는 변경 감지 → 쓰기 전 증거 저장 → 실제 쓰기 → 서버 완료 기록 → 작업표 결과 등록 순서를 보존한다. 완료 미확인 쓰기는 자동 재적용하지 않는다.
- `repositories/`의 메모리 상태와 Excel 통합문서 저장 정보는 별개다. 서버 재시작 후 대화·PDF가 남는다고 가정하지 않는다.

## 이동·추가할 때 확인할 곳

Python import, 테스트 patch 문자열, 평가 스크립트, 프롬프트 상대 경로를 함께 확인한다. 프론트 파일 추가는 `taskpane.html`과 테스트의 로딩 목록, `tests/backend/test_taskpane_assets.py`를 갱신한다. 공용 기능은 소비자보다 먼저, `taskpane.js`는 마지막에 로드한다. 자산 내용 해시는 `api/taskpane.py`가 생성한다.

API 경로·저장 데이터·도구 이름과 인자는 파일 이동만으로 바꾸지 않는다. 수식 쓰기와 정제 적용은 길어도 검증·부분 실패·복구 순서가 한눈에 보여야 하므로 잘게 나누지 않았다.

## 보류 기능

`static/excel/group_review/`는 현재 페이지에서 로드하지 않는다. 도구 등록·화면 연결도 보류 상태이며 코드·테스트·기존 저장 정보는 유지한다. 과거 상세 사용법은 [보관 문서](history.md)다.

## 채팅 패키지와 적용 추적

`services/chat/service.py`는 기존 채팅 처리, `state.py`는 대화 작업 상태, `actions.py`는 화면 동작 형식을 담당한다. 기존 함수·자료형은 유지하고 호출부·테스트·평가 스크립트의 import를 갱신했다.

채팅 ID 전달 → 작업 생성 → 미리보기 → 적용 시작 → Excel 완료 보고 → 복구 확인의 로그는 [로그 안내](logging.md)를 따른다. 에이전트의 `origin_request_id`는 왕복·취소에 쓰는 `request_id`와 별도다. 정제·수식 작업은 선택적인 출처 ID를 보관하고, 서버 API가 기존 상태 전환을 관측한다. 추가 네트워크 요청이나 LangSmith 의존성·연동은 없다.


## PDF 조건과 선별 단계 연결

`agents/tools/workspace.py`의 `change_scope` → `investigation/bindings.py` 조건 검증·해시 → 기존 채팅/에이전트 범위 액션 → `workspace_actions.prepareScope` 실제 값 조회·분류 → `workspace.changeScope` 범위와 단계 기록의 동시 저장 순서다. `revisit_selection`도 같은 경로에서 기록된 행 ID로 재검토 범위를 만든다.

`operations/schemas.py`가 수치/복합 조건, 행 ID 범위, 단계 요약을 정의한다. `operations_sheet.js`는 공통 조건 평가(일치/불일치/판단 불가)를 담당하고 `result_dependencies.js`는 기존 결과 의존성과 함께 선별 단계의 입력·PDF 변경 및 후속 단계 재검토를 확인한다. PDF 상태 해시 조회는 기존 조사 조회 API를 사용한다. 단계 요약만 채팅 문맥과 로그로 전달하며 전체 단계 행 목록은 통합문서 설정에 남는다. 현재 범위의 실행용 행 ID는 API에서 유지하고 `services/workspace.summarize_row_scopes`로 모델 입력만 개수로 요약한다. 상세 동작은 [단계별 선별](condition-workflow.md)에 있다.


## 수식의 다른 시트 참조

`start_task` / `calculate_formula`의 `reference_sheet_names` → 기존 수식 액션 → `formula.js` → `formula_sheet.readFormulaContext` 순서로 요청한 참조 시트 이름을 전달한다. 현재 작업표 입력 ID와 참조 시트 이름은 별개다. `FormulaReferenceSheet`에 실제 이름·범위·표본·표 머리글/데이터 주소를 담고, `planner.py`에서 이를 기존 수식 모델 입력에 포함한다. 출력은 기존처럼 현재 작업 시트에 작성한다. 적용 전 참조 시트 ID로 이름·범위·표 머리글을 재검사한다. 별도의 기업 분류 연산이나 Y/N 쓰기 도구는 없다.

## PDF 문맥의 수명

요청 분류와 에이전트 모델 입력에는 PDF 문서 목록, 검토 시트 연결, 조건 종류·반영 상태별 건수만 전달한다. `investigation.conditions`, 근거 인용문, 문서 메모, 완료 작업의 계산용 PDF 기준 목록은 자동으로 전달하지 않는다. 서버에 저장된 원본은 유지하므로 회사명 매칭·모델 추출·조건 버전 검증은 기존 데이터로 실행한다.

`read_review_conditions`는 문서·조건 종류·조건 ID로 반영된 검토값을 읽고, `read_pdf_source`는 사용자의 원문·근거 요청에 해당하는 문서·페이지를 읽는다. 조회 결과는 요청 그래프 안의 도구 메시지로만 모델에 전달한다. 조건 조회는 인용문을 포함하지 않으며 검토 시트와 서버 반영값의 동기화 확인은 기존 프런트 흐름을 유지한다. 미반영 수정이나 미확정 조건을 원문 조회로 대신 확정하지 않는다.

조회가 포함된 답변은 화면에는 원문대로 보관하지만, 이후 채팅·수식 계획의 대화 이력에는 문서·페이지·조건 ID 기록만 넣는다. 에이전트의 완료 답변도 다음 일반 채팅에는 같은 조회 기록으로 전달한다. 따라서 ‘PDF 추출 → 일반 작업 → 원문 질문 → 일반 작업’에서 마지막 작업에 원문 답변이 다시 붙지 않는다. 새로운 조회는 저장된 현재 자료를 다시 읽으며 결과를 임의 개수로 자르지 않는다. 원문 전체를 명시적으로 조회하는 경우에는 그 요청의 입력 크기가 커질 수 있다.

## AI 정제 의견의 데이터 흐름

1. `services/chat/service.py::process_chat()`는 열 지정 없는 짧은 의견 요청과 버튼 요청을 바로 처리한다. 열이 있는 자연어 요청은 `agents/tools/workspace.py::recommend_preprocessing()`과 `agents/request_router.py::route_request()`를 거친다. `services/recommendation/service.py::resolve_advice_columns()`는 미지정이면 모든 사용자 열, 지정하면 그 열 ID만 반환한다. 실제 정제 실행의 대상 열 선택은 바꾸지 않는다.
2. `static/excel/recommendation/recommendation.js::readRecommendation()`는 요청 당시 작업표·열 설명·조건을 확인하고 작업 행 범위를 읽기에 전달한다. `recommendation_sheet.js::readAdvice()`는 그 범위의 모든 행에 기존 조건 판정을 적용하고, 대상 열 값 전체를 대문자 조합 키로 집계한다. 빈도와 첫 행 번호로 최대 100개를 고른 뒤 값·빈도·대표 행·집계 요약만 반환한다. 조건 전용 열과 내부 행 ID는 전송 값에 포함하지 않는다.
3. `/chat/recommendation`은 `services/recommendation/schemas.py::AdviceRequest`로 행 범위·열 순서·집계 건수·정렬·중복을 검증한다. `service.py::process_recommendation()`은 원래 채팅 요청과 작업표·열·행 범위를 대조한다. 재시도는 같은 요청의 저장된 답변을 사용한다.
4. `selection.py::top_combinations()`는 Excel 집계 결과를 사용한다. 원문 행을 직접 전달하는 호출도 같은 대상 열 조합 규칙으로 집계한다. `analysis.py::review_parts()`는 선정된 행과 열 설명을 입력 예산에 맞춰 분할한다. 모든 선정 조합과 대상 열을 전달하고, 한 열의 값·설명조차 입력 예산을 넘으면 생략하지 않고 오류를 반환한다.
5. `analysis.py::generate_advice()`는 분석 → 제안 종합 → 근거 대조 순서로 모델을 호출한다. 분할 검증 결과도 종합하며 제공하지 않은 근거 행은 거부한다. `prompts/recommendation.yml`은 실제 열·값에 맞춰 판단하고 일부 열만 받은 경우 그 열로 뒷받침되는 범위만 제안하도록 지시한다. 최종 답변은 대상 열과 네 집계 수치를 표시한다. 기존 요청 취소 경로를 그대로 사용한다.
