# Mac 로컬 Coder·Reviewer 실행기

개발 자동화 [Issue #60](https://github.com/baesang0522/KCS_HARNESS/issues/60)의 구현이다. **7번은 아직 미완료다.** 실행기 구현·설치와 실제 Issue → PR → 독립 리뷰 운영 검증을 구분한다. 8번 조건부 자동 병합과 API 종량제 전환은 후속 TODO다.

## 실행 흐름

```text
소유자가 Issue에 agent:implement 라벨 추가
  → macOS launchd가 60초마다 scripts/local_agent.py once 실행
  → 전원·인증·실행 잠금·소유자의 라벨 부착 기록 확인
  → 전용 저장소의 Issue Worktree에서 새 Coder Codex 실행
  → 구현·테스트·커밋·push·PR 생성
  → GitHub에서 기존 CI 실행
  → 다음 확인 주기에 별도 Worktree·새 Reviewer Codex 실행
  → 해당 head/base SHA의 독립 검토 결과를 로컬에 저장
```

Coder·Reviewer는 ChatGPT 로그인 기반 CLI를 사용한다. 데스크탑 앱 창은 필요 없다. Mac의 사용자 로그인이 유지되고 인터넷과 전원이 연결돼 있어야 한다. 작업 중 `caffeinate -i -s -w <PID>`가 잠자기를 막고 작업이 끝나면 해제한다. 평소 잠자기 설정은 바꾸지 않으며, 닫힌 노트북 덮개나 사용자가 명시적으로 실행한 잠자기를 막는 기능은 아니다. 잠든 동안 이벤트를 처리하지 못해도 깨어나면 열린 작업을 다시 조회한다.

전원을 분리하면 최대 약 2초 후 작업 중단을 요청하고, 정상 종료에 응하지 않으면 10초 후 해당 Codex 프로세스 그룹을 종료한다. 변경 파일은 보존한다. 중단된 작업은 전원을 다시 연결해도 자동 재시도하지 않는다.

## 설치와 확인

macOS, Python 3.12 이상, Git, `gh`, `codex`, `uv`, Node.js와 `~/.agents/skills/`의 공통 스킬이 필요하다. `codex login`으로 ChatGPT, `gh auth login`으로 저장소 소유자 `baesang0522`에 로그인한다. 실행기는 `issue-implement`, `pr-create`, `pr-review`, `commit-message`를 직접 읽으며 스킬 원문이나 인증 파일을 복사하지 않는다.

저장소 루트에서 실행한다.

```sh
python3 scripts/local_agent.py check
python3 scripts/local_agent.py install
```

`install`은 다음 항목만 준비한다. 동일 경로 재설치는 실행기 파일을 갱신하며, 다른 실행이 잠금을 보유하면 설치하지 않는다.

- `~/Library/Application Support/KCSHarnessAgent/`: 설치된 실행기, 전용 Git clone, Worktree, 실행 상태·보고.
- `~/Library/LaunchAgents/com.kcsharness.local-agent.plist`: 로그인 시 시작하고 60초마다 확인하는 사용자 서비스.
- GitHub `agent:implement`, `agent:review` 라벨: 없는 라벨만 생성한다. 설치만으로 어떤 Issue에도 라벨을 붙이지 않는다.

설치된 사본을 사용하므로 구현 Worktree를 나중에 정리해도 서비스가 사라지지 않는다. 소스 변경은 재설치해야 반영된다. 서비스는 설치 때의 Python 경로와 PATH를 사용하므로 해당 실행 파일이 사라지면 재설치한다.

```sh
python3 "$HOME/Library/Application Support/KCSHarnessAgent/local_agent.py" check
python3 "$HOME/Library/Application Support/KCSHarnessAgent/local_agent.py" status
tail -n 30 "$HOME/Library/Application Support/KCSHarnessAgent/service.log"
tail -n 30 "$HOME/Library/Application Support/KCSHarnessAgent/service-error.log"
```

`status`의 `{}`는 실행 이력이 없다는 뜻이다. 서비스 등록 상태는 `launchctl print gui/$(id -u)/com.kcsharness.local-agent`로 확인한다. 대기 중인 서비스는 매 주기 종료하므로 계속 실행 중인 PID가 없어도 정상이다.

## 작업 지정과 결과

구현할 이슈의 요구사항·완료 조건을 작성한 뒤 **소유자 계정으로** `agent:implement` 라벨을 붙인다. 이 라벨은 그 Issue의 구현·테스트·커밋·push·PR 생성 요청이다. 실행기는 마지막 라벨 이벤트의 작성자를 확인하므로 타인이 같은 라벨을 붙여도 실행되지 않는다. 이슈가 닫히거나 대기 중 라벨이 제거되면 시작하지 않는다. 시작한 작업을 취소하려면 아래 중지 명령을 사용한다.

Coder가 만든 PR은 자동으로 Reviewer 대상이 된다. 기존 PR을 검토하려면 소유자가 해당 PR에 `agent:review` 라벨을 붙인다. 대상은 소유자가 작성한 동일 저장소의 `main` 대상 열린 일반 PR이며, fork PR·draft는 처리하지 않는다. 새 head 또는 base SHA가 생기면 새 검토 대상으로 취급한다.

원래 개발 폴더의 미커밋 변경은 사용하지 않는다. 전용 clone 아래 `codex/issue-<번호>-local-agent` 브랜치와 Issue Worktree를 만들고, Reviewer는 별도 detached Worktree를 사용한다. 수정이 필요하면 결과를 기존 Coder에게 전달한다. 자동 수정 반복은 없다.

결과는 `state.json`과 `reports/<작업 키>/<실행 시각>/result.json`에 저장된다. 원문 실행 로그는 같은 폴더의 `execution.log`다. GitHub 댓글·Approve·병합은 자동으로 수행하지 않는다.

| 상태 | 의미 |
| --- | --- |
| `running` | 실행 시작 기록. 프로세스가 비정상 종료돼도 이 상태가 남을 수 있다. |
| `done` — Coder | Agent 완료 보고와 실제 PR·브랜치·원격 SHA·Issue 연결 확인이 끝났다. |
| `done` — Reviewer | 검토 보고 작성과 대상 SHA 재확인이 끝났다. **문제 없음·CI 통과·병합 승인을 뜻하지 않는다.** `report` 내용을 읽는다. |
| `blocked` | 전원·인증·권한·테스트·결과 검증 등에 문제가 있다. `error`와 `report_dir`를 확인한다. |

CI는 별도로 `gh pr checks <PR 번호> --repo baesang0522/KCS_HARNESS`로 확인한다. 검토 중 head/base가 바뀐 보고는 최신 검토로 인정하지 않는다. 실행 기록은 자동 병합의 입력으로 사용하지 않으며, 향후 8번에서 검토 판정·필수 CI·최신 SHA를 별도로 연결해야 한다.

## 중지·재시도

```sh
python3 "$HOME/Library/Application Support/KCSHarnessAgent/local_agent.py" stop
```

서비스를 비활성화해서 다음 로그인에도 자동 시작하지 않는다. 실행 중 작업은 종료 처리하며 Worktree·브랜치·로그·실제 파일은 삭제하지 않는다. 다시 시작하려면 설치된 사본에 `install`을 실행한다.

실패한 작업은 로그와 남은 변경을 먼저 확인한다. 구독 한도나 권한 거부도 성공으로 기록하지 않는다. 상태에 나온 정확한 작업 키를 사용하면 이전 기록을 `history/`에 보존하고 다음 주기에 재시도한다.

```sh
python3 "$HOME/Library/Application Support/KCSHarnessAgent/local_agent.py" retry '<작업 키>'
```

다른 실행기가 잠금을 가지고 있거나 이전 Codex PID가 살아 있으면 재시도를 거부한다. 비정상 종료된 `running` 기록이 있으면 새 작업도 중단해 중복 실행을 막는다. 프로세스를 확인하지 않고 상태 파일이나 잠금 파일을 삭제하지 않는다.

## 검증 범위와 주의점

`tests/backend/test_local_agent.py`는 전원 분리 시 프로세스 정리, 소유자 라벨 검증, 페이지 조회, 중복 실행 잠금, 실패 기록 보존, PR·SHA 변경, API 키 환경변수 제거와 독립 실행을 검증한다. macOS 서비스 등록과 실제 Codex/GitHub 작업 성공 여부는 별도 운영 검증이 필요하다.

Codex는 `workspace-write` 샌드박스와 자동 승인 검토(`--approve-for-me`)를 사용한다. 승인 우회 옵션은 사용하지 않는다. 네트워크는 테스트 의존성 설치와 GitHub 작업 때문에 허용한다. 역할 제한은 실행 지침이며, 같은 GitHub 계정의 권한을 역할별로 분리하는 보안 장치는 아니다. 본인이 신뢰하고 범위를 검토한 작업만 지정한다.

API 키 환경변수를 제거하고 ChatGPT 인증을 강제한다. 구독 사용 한도는 그대로 적용된다. 실제 Excel·PDF·로컬 비밀 설정은 자동 검증하지 않으며 GitHub에 올리지 않는다. 실제 업무 데이터 검증은 [검증 안내](testing.md)에 따라 수동으로 수행한다. 원문 로그도 공개 저장소에 올리지 않는다.

Worktree는 실패·완료 후에도 보존한다. 병합 이후 정리는 기존 `pr-merge` 스킬의 보존 파일 확인 절차를 따른다. `.gitignore`는 Worktree 삭제로부터 데이터를 보호하지 않는다.
