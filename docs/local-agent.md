# 공통 개발 실행기

개발 실행기는 Excel Harness에서 분리했다. 로컬 기본 위치는 `~/Desktop/workspace/agent-runner`이며, 자세한 설치·메일·재시도·정리 방법은 그 프로젝트의 `README.md`를 따른다.

이 저장소는 공통 실행기의 `excel-harness` 설정으로 등록된다. 저장소·기준 브랜치·필수 CI·준비 및 테스트 명령은 실행기의 로컬 `projects.json`에 보관한다. 설정·주소·비밀번호는 이 저장소에 넣지 않는다.

```sh
cd "$HOME/Desktop/workspace/agent-runner"
python3 runner.py status
python3 runner.py --project excel-harness check
python3 runner.py --project excel-harness pending
python3 runner.py --project excel-harness retry '<작업 키>'
```

이슈의 `agent:implement` 라벨은 Coder 구현·프로젝트 테스트·PR 생성과 별도 Reviewer 검토를 요청한다. 등록된 프로젝트의 `auto_merge`가 켜져 있으면 독립 검토·최신 필수 CI·보호 규칙을 확인한 뒤 병합·정리한다. 실패 시 파일을 보존하고 설정된 메일로 알린다.

기존 실행 이력과 전용 Git Worktree는 연결을 보존하기 위해 `~/Library/Application Support/KCSHarnessAgent/`에 유지한다. 그 폴더의 예전 실행 파일을 다시 설치하지 않는다. 현재 서비스는 `com.local-agent-runner`이며 공통 프로젝트의 `runner.py`를 직접 실행한다.

실행기 자체 테스트는 공통 프로젝트의 `tests/`에서 실행한다. Excel Harness의 백엔드·프론트엔드 테스트는 이 앱의 변경을 검증하기 위한 것으로, 공통 실행기나 메일 기능의 테스트를 대신하지 않는다. 앱 검증은 [검증 안내](testing.md)를 따른다.

관련 작업: [#60](https://github.com/baesang0522/KCS_HARNESS/issues/60), [#68](https://github.com/baesang0522/KCS_HARNESS/issues/68).
