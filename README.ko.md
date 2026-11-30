<p align="center">
  <img src="docs/assets/gargli-banner.webp" width="480" alt="거대한 그림자 아래에서 영문 이름을 향해 달려드는 가글리">
</p>

# Gargli

**Your little QA gargoyle.** Gargli는 에이전트가 작성한 체크리스트를 프로젝트의 기존 테스트로 검사합니다. 예를 들어 로그인 API가 잘못된 비밀번호에 401을 반환하면서 세션 쿠키를 발급한다면, 어떤 항목에서 기대와 실제가 달랐는지 돌려줍니다.

Golem 개발은 잠정 중단했습니다. QA 도구 개발은 Gargli에서 이어갑니다. [Golem 저장소](https://github.com/seadonggyun4/Golem)

```text
에이전트가 체크리스트 등록 → Gargli가 제출한 코드로 등록된 항목 검사
                                  ├─ 모두 통과 → 검사한 범위 보고
                                  ├─ 수정 가능 → 관측 근거를 받아 수정·재제출
                                  └─ 기준 변경·결과 불확실·반복 상한 → 중단
```

MCP 설치는 Styxis에서 시작합니다. Codex·Claude Code에서는 `gargli@styxis-plugin`을 선택하고, Claude Desktop 일반 채팅에서는 같은 안내의 Gargli 확장 파일을 엽니다. [Styxis 설치 안내](https://github.com/seadonggyun4/styxis-plugin#install)

macOS 또는 Linux에서 Python 3.11 이상으로 시작합니다. 저장소 루트에서 다음 두 명령을 실행하면 예제 기준을 등록하고 현재 코드의 해시를 얻습니다.

```sh
python3 -m gargli --config examples/login/gargli.json register examples/login/checklist.json
python3 -m gargli --config examples/login/gargli.json snapshot
```

[API 검사](docs/qa.md#run-the-example) 또는 [브라우저 동작·선택적 화면 비교](docs/qa.md#check-a-screen-or-a-visual-reference) 예제로 시작할 수 있습니다. 개발 대화에서는 [Gargli MCP 도구 세 개](docs/mcp.md)로 같은 검사를 등록·제출·조회합니다.

[English](README.md) · [제품·전환 기획서](docs/gargli-product-and-transition-plan.ko.md) · [Apache License 2.0](LICENSE)
