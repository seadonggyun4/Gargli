<p align="center">
  <picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/gargli-banner.webp">
    <img src="docs/assets/gargli-banner.gif" width="480" alt="거대한 그림자 아래에서 영문 이름을 향해 달려드는 가글리">
  </picture>
</p>

<h1 align="center">Gargli</h1>

<p align="center">
  <img src="https://img.shields.io/badge/status-alpha-orange" alt="개발 상태 알파">
  <a href="docs/mcp.md"><img src="https://img.shields.io/badge/agents-Codex%20%7C%20Claude-327866" alt="Codex와 Claude 사용 안내"></a>
  <a href="README.md"><img src="https://img.shields.io/badge/docs-English-blue" alt="English documentation"></a>
</p>

<p align="center"><strong>A QA engine for AI coding agents.</strong></p>

Codex나 Claude가 만든 화면과 동작을 시안·기획과 대조합니다. 어디가 어떻게 다른지 에이전트에 보여주고, 에이전트가 수정하면 같은 기준으로 다시 검수합니다.

*Your little QA gargoyle.*

## QA 우선순위

1. **프론트엔드 시안·기획 검수.** 에이전트가 HTML 시안과 기획서를 체크리스트로 옮깁니다. 지정한 화면 크기에서 구현된 페이지가 시안과 일치하는지 보고, 기획한 사용자 동작과 화면 상태를 직접 확인합니다.
2. **소스코드 구현 상태 검수.** 제출한 코드에서 프로젝트의 기존 테스트를 실행해 요구사항별 동작을 확인합니다. 예를 들어 잘못된 비밀번호로 로그인하면 HTTP 401을 반환하고 세션 쿠키를 발급하지 않아야 합니다.

프로젝트 검사기는 업무상 기대값과 실제 관측을 제공합니다. Gargli는 이를 제출 버전에 연결해 통과·실패·미검증을 판정하고, 활성 에이전트가 제품을 수정합니다. [버전별 Core 기능표](docs/core-scope.ko.md)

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

## Gargli 0.12.0 · 배포 응답과 사용자 조작까지 검수

하나의 제출에서 필수 상태를 나눠 수집하고, 각 응답을 실제로 처리한 서비스의 배포본과 대조합니다. 키보드 조작 뒤의 업무 결과와 인쇄 순서를 확인하며, 미리보기와 출력 PDF의 픽셀 허용치를 따로 지정할 수 있습니다. [배포 검수](docs/design-deployed-states.md) · [키보드와 인쇄](docs/design-reviewed-controls.md) · [인앱 증거 요건](docs/in-app-host-evidence.md)

## Gargli 0.11.0 · 한 화면의 필수 상태 검수

로컬 검수에서 화면, 키보드 조작, A4 인쇄 결과를 하나의 요구사항 ID로 묶을 수 있습니다. Gargli는 각 상태의 실제 결과를 시안과 비교합니다. 필수 상태가 빠지면 전체 통과를 차단하고, 차이가 관측된 상태는 에이전트가 수정할 수 있도록 결과에 남깁니다. [여러 상태를 가진 검수 항목 설정](docs/design-states.md)

## Gargli 0.10.0 · 개발·운영 서버에서 시안 검수

로컬 빌드와 배포된 서비스에 같은 필수 화면 ID, CMS 제외 범위, 시각 허용치를 적용할 수 있습니다. 운영자가 배포용 Chromium 검사기를 지정하면 실제 서비스에서 각 화면을 열고, Gargli가 캡처한 픽셀·배치·컨트롤을 원본 시안과 비교합니다. 각 화면은 한 번만 집계합니다. 확인된 차이는 해당 화면의 실패로 기록하고, 어느 배포본을 캡처했는지 확인할 수 없으면 미검증으로 남겨 전체 통과를 막습니다. [배포 검사기 설정](docs/design-scope.md#check-the-same-design-on-a-deployment)

## Gargli 0.9.0 · 시안과 구현 화면 검수

원본 요청과 HTML 시안을 한 번 연결하면, 에이전트가 기능 검사만 등록해도 Gargli가 구현 대상 화면의 비교 검사를 추가합니다. 예를 들어 로그인과 내비게이션을 CMS가 담당한다고 명시하면 남은 본문이 수정 대상이 됩니다. 본문이 시안과 다르면 전체 통과를 차단합니다. 시안의 클릭 항목을 접근성 버튼으로 바꾼 경우에는 클릭·Enter·Space로 같은 선택 결과가 나오는지도 확인합니다. [검수 범위 설정](docs/design-scope.md) · [버튼 동작 판정 근거](docs/design-toggle-evidence.md)

## Gargli 0.8.0 · 빌드 기록과 검수 사전점검

빌드 파이프라인에서 검수 대상 소스의 스냅숏을 기록하고, 배포한 이미지나 정적 사이트 번들의 SHA-256과 연결할 수 있습니다. 제출 전에는 검사기, 계정 역할·관할, 격리된 합성 자료와 남은 예산을 항목별로 확인할 수 있습니다. 사전점검은 검사기를 실행하거나 예산을 예약하지 않습니다. 빌드 기록과 공식 결과는 검수자의 로컬 프로젝트에 보관할 수 있습니다. [레지스트리 없는 Docker Compose](docs/compose.md) · [로컬 기록](docs/qa.md#keep-the-records-on-the-qa-workstation) · [빌드·배포 연결](docs/qa.md#record-the-source-used-by-a-deployment) · [사전점검](docs/qa.md#inspect-readiness-before-submission)

## Gargli 0.7.0 · 외부 배포본 검수

검사기는 각 항목의 실제 응답을 배포본과 제출한 소스 스냅숏에 연결할 수 있습니다. Gargli는 검사 전후에 배포본이 같은지 확인합니다. 출처를 확인할 수 없는 항목은 미검증으로 남기고 독립된 검사의 결과는 유지합니다. [외부 서비스 검사기 설정](docs/qa.md#verify-an-external-deployment)

## Gargli 0.6.0 · 레이아웃 오류 진단

신뢰된 브라우저 검사기가 채점한 스크린샷에 대응하는 DOM 측정값을 제공하면, Gargli는 어떤 요소의 크기나 줄바꿈이 달라졌고 부모 요소가 이를 어디에 배치했는지 Codex나 Claude에 전달합니다. 피드백은 측정값과 가능한 원인을 구분합니다. 소스를 고쳤는데 같은 화면 이미지가 반복되면 이 사실도 알려 주므로, 에이전트가 수정한 부분이 실패 화면에 영향을 줬는지 확인할 수 있습니다. [레이아웃 진단](docs/qa.md#supply-dom-measurements-for-a-layout-failure)

새 체크리스트에는 수정 정책 3을 적용합니다. 이전에 악화된 항목이 남아 있어도 보호할 항목이 모두 통과하고 새로운 개선이 측정되면 수정을 이어갈 수 있습니다. 정책 2에서 진척 부족으로 중단된 실행은 운영자가 `resume-progress`로 재개 가능 여부를 검토할 수 있습니다. 재개 시 기존 결과와 사용한 시도 횟수, 예약한 검사 시간을 이어받습니다. [수정·재개 조건](docs/qa.md#resume-a-measured-mixed-repair)

## React·Tailwind 구현 비교 · 2026년 12월 2일

Codex가 단일 페이지 테스트에서는 HTML 시안을, 다중 페이지 테스트에서는 기획 문서와 HTML 시안을 바탕으로 화면과 동작을 구현했습니다. 각 테스트에서 세 조건에 같은 시작 소스와 요청, 채점 기준을 사용했습니다. 모델은 `gpt-6-astra`(medium)였고, 조건별로 한 번씩 추가 개입 없이 실행했습니다.

| 테스트 | QA 도구 | 통과율 | 소요 시간 |
| --- | --- | ---: | ---: |
| 단일 페이지 테스트 | 없음 | 8/15 · 53.3% | 12분 27초 |
| 단일 페이지 테스트 | Playwright MCP | 7/15 · 46.7% | 13분 03초 |
| 단일 페이지 테스트 | 개선된 Gargli | 15/15 · 100% | 14분 39초 |
| 다중 페이지 테스트 | 없음 | 11/36 · 30.6% | 13분 04초 |
| 다중 페이지 테스트 | Playwright MCP | 15/36 · 41.7% | 13분 24초 |
| 다중 페이지 테스트 | 개선된 Gargli | 36/36 · 100% | 21분 31초 |

모든 조건에서 파일·셸 도구를 사용할 수 있었습니다. 시간에는 구현·자동 수정·검수가 포함되며 별도 최종 채점은 제외했습니다. 이 실험에 사용한 Gargli Core 커밋은 `357b26a`입니다.

[실험 방법과 채점 근거](docs/experiments/2026-12-02/method.md) · [HTML 보고서 소스 · 내려받아 브라우저에서 열기](docs/experiments/2026-12-02/index.html) · [이전 실험 결과](docs/experiments/prior-comparisons.ko.md)

## 시작하기

vero-mcp 카탈로그에서 Gargli를 설치합니다. Codex에서는 `gargli@vero-mcp`을 선택하세요. macOS용 Claude Desktop의 일반 채팅에서 사용하려면 Gargli 확장 파일(MCPB)을 열고 프로젝트 설정 파일을 선택하세요. [vero-mcp 설치 안내](https://github.com/seadonggyun4/vero-mcp#install)

macOS 또는 Linux에서 Python 3.11 이상으로 시작합니다. 저장소 루트에서 다음 두 명령을 실행하면 예제 기준을 등록하고 현재 코드의 해시를 얻습니다.

```sh
python3 -m gargli --config examples/login/gargli.json register examples/login/checklist.json
python3 -m gargli --config examples/login/gargli.json snapshot
```

## 문서

| 문서 | 주요 내용 |
| --- | --- |
| [MCP 사용 안내](docs/mcp.md) | Codex·Claude Desktop 프로젝트 설정, MCP 도구 세 개, Codex 종료 훅 |
| [시안 검수 안내](docs/design-scope.md) | 원본 요청 연결, CMS 담당 영역 제외, 화면 비교와 수정 근거 |
| [로컬 QA 안내](docs/qa.md) | API·브라우저 검사, 시안 비교, 결과 읽기 |
| [수정·재검수 기준](docs/progress-aware-repair.ko.md) | 진척 측정, 회귀 판별, 반복 중단 조건 |
| [제품 기획서](docs/gargli-product-and-transition-plan.ko.md) | 검수 범위, 개발 단계, 실험 결과 |

## Apache License 2.0

[라이선스 전문](LICENSE) · [저작권 고지](NOTICE)
