# 백그라운드 Coder·Reviewer 동작 확인 안내

이 문서는 작은 문서 변경으로 Issue → Coder → PR → Reviewer 경로를 확인하기 위한 안내다. 문서가 추가됐다는 사실만으로 전체 자동화의 실제 동작 검증이 완료된 것은 아니다.

## 수동 채팅과 백그라운드 실행

수동 방식은 개발자가 Coder 채팅에 구현을 요청하고, 생성된 PR을 별도 Reviewer 채팅에 전달해 검토를 요청한다. 백그라운드 방식은 Mac의 실행기가 작업을 찾아 역할마다 새 Codex CLI 세션을 실행한다. 데스크탑 앱 창을 열어 둘 필요는 없다.

백그라운드 작업에는 Mac의 전원 연결, 깨어 있는 상태, 인터넷 연결, 사용자 로그인 유지와 실행기의 정상 동작이 필요하다. 작업 중에는 잠자기를 억제하지만 닫힌 노트북 덮개나 사용자가 명시적으로 실행한 잠자기까지 막지는 않는다.

## Issue에서 검토 보고까지

1. 소유자가 열린 Issue에 `agent:implement` 라벨을 붙이면 구현 요청이 된다. `scripts/local_agent.py`의 `candidates()`와 `label_authorization()`은 라벨과 마지막 라벨 이벤트의 작성자를 확인해 작업 대상을 정한다. 다른 사람이 붙인 라벨만으로는 실행하지 않는다.
2. 실행기의 `prepare()`는 Issue 전용 Worktree를 준비하고, `execute()`는 Coder용 Codex CLI 세션을 실행한다. Coder는 구현·테스트·커밋·push·PR 생성을 수행한다.
3. Coder 완료와 PR 확인이 끝나면 `candidates()`가 해당 PR을 Reviewer 대상으로 찾는다. `prepare()`와 `execute()`는 별도 Worktree와 새 Reviewer 세션을 준비한다. Reviewer는 독립 검토와 로컬 보고까지만 수행한다.
4. 실행 결과는 로컬 `state.json`과 `reports/` 아래에 남는다. Reviewer의 `done`은 보고 작성 완료를 뜻하며, 문제 없음·CI 통과·병합 승인을 뜻하지 않는다. 실제 결과는 보고 내용과 해당 PR의 CI를 함께 확인한다.

현재 자동 병합과 리뷰 지적에 따른 자동 수정 반복은 없다. GitHub 댓글이나 Approve도 자동 게시하지 않는다. 수정이 필요하면 개발자가 검토 결과를 Coder에게 전달한다.

설치·상태 확인·중지·재시도 방법은 [Mac 로컬 Coder·Reviewer 실행기 안내](local-agent.md)를 따른다.
