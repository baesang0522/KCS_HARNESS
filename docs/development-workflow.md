# Coder·Reviewer 개발 작업 절차

이 문서는 `baesang0522/KCS_HARNESS`의 Issue를 구현하고 별도 리뷰를 거쳐 병합하는 수동 작업 안내다. 기능 사용법은 [사용 안내](usage.md), 수정할 코드 위치는 [코드 지도](architecture.md), 개발 계획과 과거 기록은 [개발 계획](development.md)을 참고한다. 작업 규칙은 [AGENTS.md](../AGENTS.md)를 따른다.

```text
Issue 선택 → Coder 전용 브랜치·Worktree → 구현·테스트 → 사용자 PR 생성 요청
  → PR·최신 SHA 인계 → 별도 Reviewer 검토 → 문제 있으면 Coder 수정·테스트·push
  → 새 SHA로 Reviewer 재검토·결과 기록 → 사용자 병합 요청
  → Reviewer가 최신 SHA의 CI 통과 확인 → 조건 재확인·병합
```

2026-11-30 [PR #59](https://github.com/baesang0522/KCS_HARNESS/pull/59)가 `main`에 반영돼 [CI 워크플로](../.github/workflows/ci.yml)가 PR 생성·재개·커밋 업데이트와 `main` push에서 `Backend tests`·`Frontend tests`를 실행한다. `main`에는 백엔드·프론트엔드 CI 통과와 최신 기준 브랜치 반영을 요구하는 브랜치 보호가 설정돼 있다. GitHub Approve는 필수가 아니다. Issue·PR 기반 자동 실행과 조건부 자동 병합은 별도 [공통 로컬 실행기](local-agent.md)가 담당한다. 실제 Issue → PR → 독립 리뷰 실행을 확인했고, [PR #67](https://github.com/baesang0522/KCS_HARNESS/pull/67)에서 최신 CI 확인·병합·정리 재개까지 검증했다. 당시 정리는 기존 Worktree의 무시 파일 때문에 보류됐으며, 재생성 가능한 환경·캐시를 확인해 제거한 후 완료했다. 리뷰 지적의 자동 수정 반복은 지원하지 않는다. 아래는 사용자가 각 채팅에 요청하고 결과를 전달하는 수동 절차다. CI와 실제 업무 데이터 검증의 범위는 [검증 안내](testing.md)를 따른다. 다른 PR의 성공이나 이전 SHA의 성공으로 현재 PR의 최신 SHA 검사를 대신하지 않는다.

## 1. 준비와 역할 분리

Git, GitHub CLI(`gh`), Python 3.12 이상, `uv`, Node.js가 필요하다. 프로젝트의 `.python-version`은 3.12이며, 의존성은 `pyproject.toml`과 `uv.lock`으로 관리한다. 저장소 루트에서 원격과 인증을 확인한다.

```sh
git remote -v
gh auth status
gh repo view baesang0522/KCS_HARNESS --json nameWithOwner,defaultBranchRef
```

인증되지 않았다면 `gh auth login`으로 로그인한다. 원격이 대상 저장소인지 확인하고, 기준 브랜치는 사용자 지정 또는 기존 PR의 대상 브랜치를 따른다. 둘 다 없으면 저장소 기본 브랜치를 사용한다. 이 문서 작성 시 기본 브랜치는 `main`이다.

| 담당 | 할 일 | 다음 단계에 전달할 것 |
| --- | --- | --- |
| 사용자 | Issue와 완료 조건 선택, 별도 채팅 준비, Coder에 PR 생성 요청·Reviewer에 독립 검토·병합 요청 | Issue URL, 각 단계의 결과 |
| Coder 채팅 | 구현, 재현·회귀 테스트, 요청받은 커밋·push·PR 생성, 리뷰 지적 수정 | 변경 내용, 테스트 결과, PR URL, 최신 원격 SHA |
| Reviewer 채팅 | 독립 검토·재검토와 결과 기록, 별도 Worktree 검증, 최신 SHA의 CI 통과 확인·요청받은 병합 | 검토 SHA, 문제의 위치·발생 조건·영향·근거, 검증 결과, CI·병합 상태 |

SHA는 특정 커밋을 가리키는 식별자다. 같은 PR도 push 후에는 SHA가 바뀌므로 리뷰와 테스트가 어느 코드 기준인지 함께 기록한다. Coder의 자체 점검은 독립 리뷰를 대신하지 않으며 Coder는 GitHub Approve를 제출하거나 최종 검토 판정·병합을 수행하지 않는다. Reviewer는 코드를 수정하지 않고 Coder에 수정 요청을 돌려준다. Reviewer는 사용자가 해당 PR에 병합까지 요청한 경우에만 조건 확인 후 병합한다.

채팅에서 사용할 공통 스킬은 아래와 같다. 실행 환경에 해당 스킬이 제공되는지 확인하고, 없으면 설치·연결한 뒤 진행한다. 스킬 원문은 공통 관리 대상이며 이 저장소에 복사하지 않는다.

| 스킬 | 요청할 시점 |
| --- | --- |
| `issue-search` / `issue-create` | 이슈 조회 / 합의한 작업 등록 |
| `issue-implement` | 이슈 구현 또는 리뷰 지적 수정 |
| `commit-message` | 실제 변경에 맞는 한국어 Conventional Commits 메시지 작성 |
| `pr-create` | 검증한 변경을 커밋·push하고 PR 생성 |
| `pr-review` | 별도 Reviewer의 독립 검토·재검토와 결과 기록 |
| `pr-merge` | Reviewer가 최신 SHA의 독립 검토 기록·CI 통과와 보호 규칙을 확인한 뒤 요청받은 PR 병합 |

## 2. Issue 선택과 Coder 작업 시작

미해결 목록과 선택한 Issue의 본문·댓글을 읽는다. `N`은 실제 이슈 번호로 바꾼다. 목록이 조회 한도에 도달하면 추가 페이지를 확인한다.

```sh
gh issue list --repo baesang0522/KCS_HARNESS --state open --limit 100
gh issue view N --repo baesang0522/KCS_HARNESS --comments
```

기대 동작, 변경 범위, 완료 조건이 없는 부분은 먼저 정한다. 예를 들어 [#56](https://github.com/baesang0522/KCS_HARNESS/issues/56)은 이 문서 하나만 추가하며 앱 코드·설정은 바꾸지 않는 작업이다.

사용자가 구현용 채팅에 보낼 요청 예시:

```text
이 채팅은 Coder야.
issue-implement 스킬로 baesang0522/KCS_HARNESS의 Issue #56을 구현해.
Issue 전용 브랜치와 Worktree에서 작업하고 기존 미커밋 변경은 건드리지 마.
완료 조건을 검증하고 기준 브랜치, 작업 브랜치, Worktree 경로,
변경 내용, 테스트 결과와 미검증 항목을 보고해.
아직 PR 생성이나 병합은 하지 마.
```

Worktree는 같은 저장소의 별도 작업 폴더다. 원래 폴더의 미커밋 변경을 유지하면서 이슈별 브랜치에서 작업할 수 있다. 시작 전에 `git status --short --branch`, `git worktree list --porcelain`, 로컬·원격 브랜치와 기존 PR을 확인한다. 같은 이슈의 작업인지 커밋·PR까지 대조하고 재사용 여부를 결정한다. 다른 작업이 섞였거나 다른 세션이 사용 중이면 덮어쓰지 않는다.

아래는 **기존 작업이 없고 브랜치·경로가 비어 있을 때만** 쓰는 #56 생성 예시다. 원래 저장소 루트에서 실행한다. 다른 이슈는 번호와 설명을 바꾸고, 기본 브랜치가 변경되면 기준 참조도 바꾼다.

```sh
git fetch origin
git worktree add --no-track -b codex/issue-56-development-workflow ../KCS_HARNESS-issue-56 origin/main
cd ../KCS_HARNESS-issue-56
git status --short --branch
git branch --show-current
```

`fetch`가 실패하면 최신 기준을 확보하지 못한 것이므로 원인을 해결한 뒤 진행한다. 이미 해당 이슈 Worktree가 있다면 확인한 경로를 재사용한다. 경로·브랜치 충돌을 `--force`, reset, 삭제로 우회하지 않는다. 원래 폴더를 stash하거나 브랜치를 전환할 필요는 없다.

이후 조회·수정·테스트는 선택한 Worktree 루트에서 실행한다. 해당 Worktree의 `AGENTS.md`와 수정 경로 하위 규칙을 다시 읽는다. `.venv`나 원래 폴더의 미커밋 설정은 자동 복사되지 않는다. 필요한 환경은 새로 준비하고, 다른 작업의 변경이나 비밀 설정을 통째로 복사하지 않는다.

## 3. 구현과 검증

기존 구현과 호출부를 읽고 필요한 부분만 변경한다. 버그는 가능한 한 실제 사용 경로로 재현 테스트를 작성해 수정 전 실패를 확인하고, 수정 후 같은 테스트와 관련 회귀 테스트를 실행한다. 새 기능은 완료 조건을 테스트로 표현한다. 문서만 바꾸는 작업은 경로·명령·링크·설명과 변경 파일 범위를 검증한다.

Worktree 루트에서 의존성을 준비한다. 이 명령은 `start-external.sh`의 설치 방식과 같으며 잠금 파일을 갱신하지 않는다.

```sh
uv sync --locked --inexact
```

[README의 테스트 안내](../README.md#테스트)에 있는 전체 회귀 명령은 다음과 같다. 백엔드와 프론트엔드를 각각 실행하고 종료 코드와 최종 요약을 모두 확인한다.

```sh
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/backend -p 'test_*.py'
node --test tests/frontend/*.cjs
```

| 경로 | 검증 범위 |
| --- | --- |
| `tests/backend/` | API, 입력·출력 검증, 작업 상태 전환, 문서 처리 등 |
| `tests/frontend/` | Excel·화면 대역을 이용한 읽기·쓰기, 작업 전환, 복구 등 |
| `tests/helpers/` | 프론트 테스트에서 사용하는 Excel API·DOM 대역 |

이 회귀 테스트는 실제 모델을 호출하지 않는다. `tests/backend/test_prompt_startup.py`의 `test_external_server_starts_with_real_runtime_and_prompts`는 `settings.CONFIG_PATH`를 비밀값 없는 `tests/fixtures/runtime.yml`로 바꿔 `external` 환경의 서버 초기화를 검증한다. 자동 테스트에 로컬 `src/config.yml`이나 모델 서버는 필요하지 않으며 실제 네트워크 연결 시도는 실패 처리한다. `src/settings.py`의 `load_settings()`로 YAML을 읽고 `src/runtime.py`의 `create_runtime()`으로 런타임을 만드는 검증은 유지한다. 실제 앱 실행 설정과 자동 테스트 설정은 구분하며, 설정 오류나 의존성 누락으로 실행되지 않은 검사는 통과로 기록하지 않는다.

관련 테스트만 먼저 실행할 때는 실제 파일명을 지정한다. 예를 들어 문서 처리 테스트는 다음과 같다.

```sh
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/backend -p 'test_documents.py'
node --test tests/frontend/test_documents.cjs
```

실제 Excel 화면·계산 엔진·모델 해석은 위 테스트가 대신하지 않는다. 그 동작을 바꾸면 [사용 안내](usage.md)와 [README 실행 안내](../README.md#실행)에 따라 별도 확인한다. `scripts/evaluate_agent.py`, `scripts/evaluate_routing.py`는 실제 모델을 호출하는 평가 스크립트이므로 일반 회귀 테스트와 구분한다. 실행하지 못한 검증은 이유와 함께 남긴다.

마지막으로 변경 범위를 확인한다.

```sh
git status --short
git diff --check
git diff
git diff --cached
```

새 파일은 일반 `git diff`에 나타나지 않으므로 `git status`에서 찾고 내용을 직접 읽는다. 보고에는 실행한 명령, 성공·실패 및 건수, 미검증 사항을 적는다. 실패한 검사를 통과시키려고 검증 기준을 약화하지 않는다.

## 4. 커밋과 PR 생성

사용자가 구현 결과를 확인하고 다음 단계로 진행하려면 같은 Coder 채팅에 요청한다.

```text
pr-create 스킬로 Issue #56의 검증한 변경을 커밋·push하고 PR을 만들어.
이슈 범위의 파일만 포함하고, commit-message 규칙으로 메시지를 작성해.
본문에 변경 이유, 완료 조건 충족 여부, 테스트 결과와 Closes #56을 넣어.
Reviewer에게 전달할 PR URL과 최신 원격 head SHA를 보고해. 병합은 하지 마.
```

전체 완료가 아닌 부분 작업이면 `Closes #56` 대신 `Refs #56`을 사용한다. 기존 열린 PR이 있으면 중복 생성하지 않고 해당 PR을 갱신한다. PR 대상 브랜치는 앞서 정한 기준 브랜치다.

커밋 메시지는 `type(scope): 설명` 형식이며 scope는 생략할 수 있다. 타입은 영문 소문자, 설명은 실제 변경을 나타내는 한국어로 작성한다. 예시:

```text
docs: Coder·Reviewer 개발 작업 절차 추가
fix(excel): 열 이름 변경 후 검토 데이터 반영 실패 수정
test: PDF 수정 반영 후 작업 범위 회귀 검사 추가
```

예시는 형식 안내다. 실제 diff에 없는 수정이나 테스트 결과를 메시지에 넣지 않는다. 커밋 전에 포함할 파일만 지정해 스테이징하고 `git diff --cached`로 다른 작업이 섞이지 않았는지 확인한다.

Coder는 다음 정보를 묶어서 보고하고 사용자가 Reviewer 채팅에 전달한다: 저장소·Issue URL, PR URL, 기준 브랜치, 최신 원격 head SHA, 변경 목적·주요 파일, 완료 조건, 테스트 명령·결과·미검증 항목. PR 번호는 이슈 번호와 다를 수 있다.

## 5. 독립 리뷰와 수정·재검토

별도 Reviewer 채팅을 열고 아래 자리표시자를 실제 값으로 바꿔 요청한다. 아래 예시는 검토·보고만 요청하며, 검토·병합까지 요청하는 예시는 6절에 있다. 채팅 이름만 바꾸거나 같은 구현 채팅에 리뷰를 요청하는 것은 독립 리뷰가 아니다.

```text
이 채팅은 Reviewer야.
pr-review 스킬로 <PR URL>을 검토해. 관련 이슈는 #56이고 인계 SHA는 <SHA>야.
최신 head SHA와 대조하고, Coder와 별도인 Worktree에서 필요한 테스트를 실행해.
코드는 수정하지 말고 심각도, 파일·줄, 발생 조건, 영향, 근거를 보고해.
검토 SHA, 테스트 결과, 미검증 사항과 Coder에게 보낼 수정 요청도 정리해.
GitHub에 리뷰를 게시하거나 병합하지 마.
```

Reviewer는 `gh pr view <PR URL> --json headRefOid,baseRefName`으로 최신 커밋을 확인한다. 실행 검증은 해당 SHA를 가져온 뒤 별도 폴더에서 한다. 아래 자리표시자는 실제 값으로 바꾸며, 이미 존재하는 경로를 덮어쓰지 않는다.

```sh
git fetch origin pull/<PR번호>/head
git rev-parse FETCH_HEAD
```

가져온 SHA가 앞서 확인한 최신 head SHA와 일치하는지 대조한다. 다르면 PR을 다시 조회하고 최신 커밋을 가져온 뒤 진행한다. 일치하면 다음과 같이 생성한다.

```sh
git worktree add --detach ../KCS_HARNESS-pr-<PR번호>-review-<짧은SHA> <확인한-head-SHA>
```

`--detach`는 Coder 브랜치를 움직이지 않고 특정 커밋을 검토하기 위한 방식이다. 리뷰 폴더에서 `git rev-parse HEAD`가 검토 SHA인지 확인하고, 3절대로 독립 환경과 테스트를 준비한다. 보고 직전 최신 SHA가 바뀌었다면 변경분을 다시 검토한다.

문제가 있으면 사용자가 원래 Coder 채팅에 전달한다.

```text
Issue #56의 기존 브랜치·Worktree에서 아래 리뷰 지적을 수정해.
PR: <PR URL>
검토 SHA: <SHA>
지적: <파일·줄 / 발생 조건 / 영향 / 근거>
재현·회귀 테스트를 실행하고, 지적을 적용하지 않는다면 이유를 설명해.
수정 파일만 커밋·push하고 새 원격 head SHA와 항목별 결과를 보고해.
병합은 하지 마.
```

그 결과를 Reviewer에게 전달해 “`<PR URL>`의 새 SHA `<SHA>`를 재검토하고, 기존 지적 해결 여부와 새 회귀 문제를 확인해”라고 요청한다. 코드를 다시 바꾸면 이전 SHA의 리뷰·테스트만으로 최종 완료를 판단하지 않는다.

Reviewer의 결론은 `수정 필요`, `발견한 문제 없음`, `검증 미완료`를 구분한다. PR URL, 검토한 head SHA, 검토 범위·판단 근거, 지적 사항과 해결 여부, 실행한 검증·미검증 항목을 대화에 기록한다. 병합을 막는 문제의 유무와 CI 상태도 별도로 적는다. “문제 없음” 한 줄이나 Coder의 자체 점검만으로 독립 검토를 대신하지 않는다. 다른 채팅에서 요약만 전달돼 근거를 확인할 수 없다면 Reviewer가 직접 재검토한다.

한 GitHub 계정 운영에서는 **GitHub Approve를 사용하지 않으며, PR 작성자와 같은 계정이라는 이유로 검토·병합을 중단하지 않는다.** 독립성은 계정 이름이 아니라 해당 변경의 구현에 참여하지 않은 Reviewer가 직접 검토했는지로 판단한다. 검토 결과는 GitHub 승인(`APPROVE`) 완료로 표현하지 않는다. GitHub 댓글·리뷰 게시도 사용자가 요청한 경우에만 수행하며 Approve는 제출하지 않는다.

## 6. Reviewer 검토·병합 요청과 종료

사용자는 Reviewer 채팅에 독립 검토·결과 기록과 조건 충족 시 병합까지 함께 요청할 수 있다. 앞서 검토만 요청했다면 같은 Reviewer에게 아래 요청을 전달한다. 이미 해당 PR의 병합까지 요청했다면 조건 충족 후 같은 권한을 다시 묻지 않는다. “승인 후 병합”이라는 표현을 써도 이 운영에서 승인은 Reviewer의 독립 검토 판정을 뜻하며 GitHub Approve를 제출하지 않는다.

```text
한 GitHub 계정으로 운영해. Reviewer로서 최신 공통 스킬을 다시 읽고,
pr-review 스킬로 <PR URL>의 최신 SHA를 독립 검토·재검토해. 인계 SHA는 <SHA>야.
검토 범위·판단 근거, 지적 해결 여부, 검증 결과와 CI 상태를 대화에 기록해.
GitHub Approve는 제출하지 마. 같은 계정이라는 이유만으로 중단하지 마.
수정이 필요하면 직접 고치지 말고 Coder에 전달할 내용을 보고해.
최신 SHA의 검토에서 병합을 막는 문제가 없고 필요한 CI가 실제로 통과하면,
pr-merge로 미해결 대화·충돌·병합 권한·보호 규칙을 확인하고 검증한 SHA를 지정해 병합해.
CI 미구축·실패·대기 등 조건 미충족이면 병합하지 말고 이유를 보고해.
```

Reviewer는 최신 head SHA의 독립 검토 기록과 CI 통과를 확인한다. 리뷰만 요청받았다면 결과를 보고하고 종료한다. 병합까지 요청받았어도 검토 기록만으로 병합 검증을 생략하지 않는다. 최종 보고에는 검토 SHA·판정, CI 상태, GitHub Approve 미사용, 병합 완료·대기·중단 상태와 사유를 구분한다.

`gh pr checks`와 `gh pr checks --required` 결과를 프로젝트 규칙·CI 워크플로와 대조해 필요한 테스트가 검토한 최신 head에 대해 실제로 실행돼 성공했는지 확인한다. PR의 임시 병합 커밋을 검사하는 CI라면 검토한 head와 현재 기준 브랜치에 대한 실행인지 확인한다. 필수 검사 지정이 없어 `--required` 결과가 비어 있어도 전체 검사와 워크플로를 확인한다.

**CI 미구축, 전체 검사 없음, 필요한 검사 누락·실패·대기·취소·실행 건너뜀·확인 불가이면 병합을 중단한다.** 로컬 테스트 통과나 관련 없는 성공 검사로 CI를 대체하지 않는다. 현재는 #59에서 추가된 두 CI 검사를 해당 PR의 최신 SHA에서 확인해야 한다. #59 자체의 성공으로 다른 PR의 검사 없음·실패·대기를 대신할 수 없다.

충돌, 미해결 문제, 실제 병합 권한 부족도 중단 사유다. GitHub Approve는 공통 스킬 자체의 필수 조건이 아니지만, 저장소 보호 규칙에서 별도로 GitHub 승인을 요구하면 그 조건은 충족해야 한다. 독립 검토 기록으로 보호 규칙을 대신하거나 계정 전환·보호 규칙 변경·관리자 강제 병합으로 우회하지 않는다. 저장소가 GitHub 승인을 요구하지 않으면 승인 목록이나 `reviewDecision`이 비어 있다는 이유만으로 병합을 막지 않는다.

병합 직전에 기준 브랜치와 최신 커밋을 다시 확인한다. 새 커밋이 생기면 이전 기록으로 병합하지 않고 새 SHA의 독립 재검토와 CI 결과 확인을 수행한다. 병합 결과는 PR의 실제 상태와 대상 브랜치로 확인하고, 병합 대기열 진입은 완료와 구분한다. Worktree와 브랜치는 후속 작업을 위해 유지하며, 다른 세션의 미커밋 변경이나 작업 폴더를 자동 정리하지 않는다.
