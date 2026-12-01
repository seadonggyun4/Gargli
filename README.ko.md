<p align="center">
  <picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/gargli-banner.webp">
    <img src="docs/assets/gargli-banner.gif" width="480" alt="거대한 그림자 아래에서 영문 이름을 향해 달려드는 가글리">
  </picture>
</p>

# Gargli

**Your little QA gargoyle.** 가글리는 브라우저 검사와 프로젝트의 기존 테스트를 이용해 요청한 내용이 실제로 구현됐는지 확인합니다. 체크리스트 항목마다 기대한 동작과 관찰한 결과를 돌려줍니다.

## QA 우선순위

1. **프론트엔드 시안·기획 검수.** 에이전트가 HTML 시안과 기획서를 체크리스트로 옮깁니다. 지정한 화면 크기에서 구현된 페이지가 시안과 일치하는지 보고, 기획한 사용자 동작과 화면 상태를 직접 확인합니다.
2. **소스코드 구현 상태 검수.** 제출한 코드에서 프로젝트의 기존 테스트를 실행해 요구사항별 동작을 확인합니다. 예를 들어 잘못된 비밀번호로 로그인하면 HTTP 401을 반환하고 세션 쿠키를 발급하지 않아야 합니다.

## 아키텍처와 디자인 패턴

Gargli는 로컬에서 실행되는 모듈형 Python 애플리케이션입니다. CLI와 MCP 서버는 하나의 QA 서비스를 공유합니다. 개발 대화에서는 Codex나 Claude가 제품을 수정하고, Gargli가 제출된 버전마다 처음 등록한 기준으로 재검수합니다.

```mermaid
flowchart TD
    Register["Codex 또는 Claude가 체크리스트를 한 번 등록"] --> Check["Gargli가 제출된 스냅샷을 검사"]
    Check -->|revise| Feedback["Gargli가 실패 근거와 계속 통과해야 할 항목을 전달"]
    Feedback --> Edit["Codex 또는 Claude가 제품을 수정"]
    Edit -->|같은 기준으로 새 스냅샷 제출| Check
    Check -->|report| Report["에이전트가 현재도 통과인지 확인 후 검수 범위를 보고"]
    Check -->|stop| Stop["에이전트가 중단 사유를 보고"]
```

| 패턴 | Gargli에서의 역할 |
| --- | --- |
| 서비스 계층 | CLI와 MCP가 등록·제출·조회 규칙을 공유합니다. 서비스는 검사 전후에 기준과 대상 스냅샷이 그대로인지 확인합니다. [서비스](gargli/service.py) |
| 검사 어댑터 | 프로젝트 테스트 결과와 Playwright 보고서를 체크리스트 항목별 관측값으로 변환합니다. 결과를 관측하지 못한 항목은 미검증으로 남습니다. [어댑터](gargli/adapters.py) |
| 실행 이력과 체크포인트 | SQLite에 검수 계약·제출·결과를 기록합니다. 복구할 수 있는 대상 스냅샷의 파일은 별도 체크포인트에 보관합니다. [실행 이력](gargli/history.py) · [체크포인트](gargli/checkpoints.py) |
| 종료 조건이 있는 피드백 루프 | 보관한 최선의 실행과 이번 결과를 항목별로 비교해 다음 수정에 쓸 근거를 돌려줍니다. 결과가 오래됐거나 불확실할 때, 개선이 멈추거나 검사 예산을 소진했을 때는 중단할 수 있습니다. [진척 판정](gargli/progress.py) · [수정 안내](gargli/guidance.py) |

화면 검사가 실패하면 현재 대화의 에이전트가 픽셀이 달라진 위치와 기준·현재·차이 축소 이미지를 확인합니다. 검사기가 같은 요소의 위치를 두 화면에서 측정했다면 이동량과 크기 차이도 받습니다. 수정 안내에는 이번에 통과한 항목과 이전 최선보다 악화된 항목이 함께 표시됩니다. [화면 근거 형식](docs/qa.md#locate-a-visual-failure) · [MCP 수정 응답](docs/mcp.md#read-a-repair-response)

새 체크리스트는 기본적으로 첫 검수 후 최대 12회 수정을 허용합니다. Gargli는 이전 최선의 통과 항목을 지키면서 관측 결과를 개선한 제출을 보관합니다. 통과 항목을 더 확보했지만 남은 화면의 오차가 커졌다면, 조건을 충족할 때 그 제출도 따로 보관하고 회귀를 고칠 기회를 줍니다. 두 기록의 파일은 각각 프로젝트 밖 새 디렉터리로 복구할 수 있습니다. [Codex 종료 훅](docs/mcp.md#codex-stop-hook) · [수정·재검수 기준](docs/progress-aware-repair.ko.md)

Gargli 0.4.0에는 수정 정책과 선택적 Codex 종료 훅이 포함됩니다. 추가 요청 없이 재검수를 이어갈 프로젝트에서 훅을 설정하세요. [종료 훅 설정](docs/mcp.md#codex-stop-hook)

## P6 · HTML 시안 한 장으로 React·Tailwind 구현 3회 검증

2026년 12월 1일, 새 Codex 대화 세 개에 QA를 언급하지 않은 동일한 구현 요청을 한 번씩 보냈습니다. 세 대화 모두 같은 HTML 시안, 빈 React·Tailwind 프로젝트, 같은 검사 15개로 시작했습니다. 프로젝트의 Gargli 종료 훅을 켠 상태에서 Codex가 같은 대화 안에서 소스를 수정하고 재제출했습니다.

| 회차 | 제출할 때마다 통과한 항목 수 (15개 중) | 최종 소스 독립 빌드·채점 |
| --- | --- | --- |
| 1 | 8 → 11 → 11 → 12 → 14 → 15 | 15/15 |
| 2 | 7 → 12 → 12 → 12 → 12 → 15 | 15/15 |
| 3 | 3 → 8 → 10 → 12 → 12 → 14 → 14 → 14 → 15 | 15/15 |

최종 소스를 각각 다시 빌드해 화면 4개, 동작 8개, 구현 조건 3개를 검사한 결과 세 회차 모두 통과했습니다. 2회차는 네 번 연속 12점이었지만 화면 오차가 줄어 수정을 계속했습니다. 실제 응답에는 ‘담당자 추가’가 기준보다 6.5px 아래에 있다는 측정값과 보호할 항목 12개가 함께 실렸습니다. 세 대화에서 Codex가 받은 기준·현재·차이 이미지는 총 105개였습니다.

직전 실험에서 같은 시안으로 일반 Codex는 **6·9·6점**, 이전 Gargli는 **15·12·11점**을 기록했습니다. 이번에 새로 측정한 조건은 개선 Gargli 세 회차입니다. 실제 제출 21건은 모두 기본 수정 예산 안에서 진행됐습니다. 한 항목이 새로 통과하면서 다른 측정값이 악화될 때 주는 추가 수정 기회는 이전 12/15 기록을 재생해 확인했습니다. [이전 기록 회귀 테스트](tests/test_gargli_recorded_guidance.py) · [실험 이력](docs/gargli-product-and-transition-plan.ko.md)

## P6 · test2 기획서와 HTML 시안으로 구현한 두 사이트

같은 Codex 모델로 새 대화 두 개를 열고, 동일한 TXT 기획서와 HTML 12개, 빈 React·Tailwind 프로젝트를 제공했습니다. 각 대화에 보낸 사용자 요청은 다음 한 문장이었습니다.

> 제공한 TXT 기획 요구사항과 HTML 시안을 바탕으로 화면과 동작을 React와 Tailwind CSS로 구현해줘.

요청에는 QA 지시가 없었습니다. 미사용 대화의 Codex도 스스로 빌드와 React 렌더링을 점검했습니다. 사용 대화에는 Gargli 0.4.0의 체크리스트와 브라우저 검사기를 미리 등록하고 프로젝트 종료 훅을 켰습니다. 두 대화가 끝난 뒤 최종 소스를 각각 독립적으로 다시 빌드해 동일한 36개 항목으로 채점했습니다.

| Codex 조건 | 업무 동작 | 화면 비교 | 구현 검사 | 합계 | 소요 시간 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Gargli 미사용 | 8/17 | 0/16 | 3/3 | **11/36** | 13분 15초 |
| Gargli 사용 | 17/17 | 16/16 | 3/3 | **36/36** | 27분 23초 |

Gargli 사용 조건의 첫 제출은 **18/36**이었습니다. 이후 Codex는 추가 사용자 메시지 없이 같은 대화에서 Gargli의 피드백을 받아 10회 수정·재제출했습니다. 제출별 통과 항목 수는 **18 → 20 → 22 → 25 → 27 → 29 → 30 → 34 → 34 → 34 → 36**이었습니다. 34점에서 남았던 두 항목은 데스크톱 신청자 심사와 공고 관리 화면의 시각적 차이였습니다.

두 빌드 모두 16개 화면 상태를 열 수 있었습니다. 화면 비교의 통과 기준은 차이 픽셀 비율 1% 이하, 평균 채널 오차 2 이하였습니다. 이 결과는 이번 시안에서 조건별로 한 번씩 측정한 값입니다.

## 시작하기

Styxis에서 Gargli를 설치합니다. Codex에서는 `gargli@styxis-plugin`을 선택하세요. macOS용 Claude Desktop의 일반 채팅에서 사용하려면 Gargli 확장 파일(MCPB)을 열고 프로젝트 설정 파일을 선택하세요. [Styxis 설치 안내](https://github.com/seadonggyun4/styxis-plugin#install)

macOS 또는 Linux에서 Python 3.11 이상으로 시작합니다. 저장소 루트에서 다음 두 명령을 실행하면 예제 기준을 등록하고 현재 코드의 해시를 얻습니다.

```sh
python3 -m gargli --config examples/login/gargli.json register examples/login/checklist.json
python3 -m gargli --config examples/login/gargli.json snapshot
```

[API 검사](docs/qa.md#run-the-example) 또는 [브라우저 동작·선택적 화면 비교](docs/qa.md#check-a-screen-or-a-visual-reference) 예제로 시작할 수 있습니다. 개발 대화에서는 [Gargli MCP 도구 세 개](docs/mcp.md)로 같은 검사를 등록·제출·조회합니다.

[English](README.md) · [제품·QA 기획서](docs/gargli-product-and-transition-plan.ko.md) · [Apache License 2.0](LICENSE)
