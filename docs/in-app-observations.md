# Codex 인앱에서 본 상태 기록하기

Gargli는 인앱 관측을 등록 계약과 제품 스냅숏에 연결합니다. `python -m gargli.mcp --config gargli.json --in-app-only`로 관측용 MCP stdio 연결을 엽니다. 이 모드에서는 브라우저나 검사기를 실행하지 않습니다.

1. 인앱 연결에서 `gargli_status({})`를 호출합니다. `task`, `contract`, `snapshot`과 등록된 항목·하위 상태를 확인합니다. 검수할 기준안이 아직 등록되지 않았다면 먼저 승인된 절차로 기준안을 등록합니다. 기존 계약에 임의의 항목 ID를 추가할 수 없습니다.
2. Codex의 인앱 브라우저에서 해당 합성 항목을 조작하고, 관측 직후 아래 형식으로 `gargli_observe`에 보냅니다. 같은 요청·스냅숏에는 여러 `batch_id`를 사용할 수 있습니다. 화면 수정이나 재빌드로 제품 지문이 바뀌면 새 상태를 읽고 새 요청을 사용합니다. 업무 검사기에 하위 상태 목록이 없으면 `state`는 사용자가 정한 관측 이름으로 기록됩니다.
3. `gargli_status({"observation_request_id":"sample-boundaries"})`로 묶음을 조회합니다. 여러 묶음이 있으면 `observation_batch_id`를 함께 넣어 해당 내용을 읽습니다. 응답을 잃었을 때에도 같은 방법으로 확인합니다. 같은 묶음의 동일 기록은 기존 영수증을 반환하고, 서로 다른 기록으로 덮어쓸 수 없습니다.

아래 값은 형식을 보여 주는 합성 예시입니다. 실제 호출에는 첫 단계에서 받은 지문과 항목·상태, 직접 확인한 값만 넣습니다. 등록된 계정·신청자 정보, 인증 토큰, 원시 업무 응답은 입력하지 않습니다.

```json
{
  "contract": "<현재 계약 SHA-256>",
  "snapshot": "<현재 제품 SHA-256>",
  "request_id": "sample-boundaries",
  "batch_id": "option-toggle",
  "observations": [
    {
      "item_id": "<등록된 항목 ID>",
      "state": "<등록 상태 또는 업무 관측 이름>",
      "kind": "key_result",
      "observed": "합성 선택 표시가 키 입력 직후 바뀜",
      "interaction": {"key": "Space", "before": "해제", "after": "선택"}
    }
  ]
}
```

| 관측 종류 | 기록과 검증 범위 |
|---|---|
| 표시값·포커스·키 입력 | `visible_value`, `focus`, `key_result`로 관측을 순서대로 보관합니다. 출처는 `AGENT_REPORTED`입니다. 키 입력에는 키와 전후 상태를 함께 기록할 수 있습니다. |
| 이미지 차이 | `pixel_sample.pixel_pair`의 `reference_png`와 `target_png`에 실제 원본 PNG 바이트를 base64로 전달할 수 있을 때 Core가 모든 RGBA 픽셀을 대조합니다. 서로 다른 크기는 거부합니다. 입력 지문·크기·다른 픽셀 수·차이 영역만 저장합니다. 캡처 바이트 없이 지문만 제공하면 픽셀 비교를 수행하지 않습니다. |
| 인쇄 작업 | `print_job`으로 관측 내용을 기록합니다. 해당 키가 시작한 실제 인쇄 작업과 PDF·쪽별 신청자 사이의 연결은 `HOST_PROOF_UNAVAILABLE`입니다. |
| 개발서버 응답 | `deployment_response`로 관측 내용을 기록합니다. 실제 응답과 전후 배포·서비스 인스턴스 사이의 연결은 `HOST_PROOF_UNAVAILABLE`입니다. |

각 묶음에 1~32개 관측과 최대 한 쌍의 PNG를 넣을 수 있습니다. 요청당 최대 128개 묶음을 지원합니다. 이미지마다 base64 900,000자, 250만 픽셀, 변 길이 4,096px 한도와 전체 MCP 프레임 2MiB 한도가 적용됩니다. 지원 형식은 Core PNG 판독기가 수용하는 8비트 RGB/RGBA입니다. 한도를 넘는 원본은 해당 픽셀 측정을 미수집으로 남깁니다. 리사이즈·JPEG 변환은 원래 입력에 대한 0픽셀 검증이 될 수 없습니다.

관측 영수증에는 `grading_effect: NONE`이 표시됩니다. 두 이미지가 0픽셀 차이여도 인앱 호스트, 탭, 렌더 시점, 본문 경계 및 배율을 독립적으로 증명하지 못하면 정식 시안 검수의 PASS를 발급할 수 없습니다. 같은 작업·요청·계약·스냅숏의 공식 실행이 별도로 있으면 조회 시 그 ID를 표시합니다. 관측 저장 자체는 공식 실행 ID·예약·수정 횟수를 만들지 않습니다.


## 내장 브라우저의 원본 캡처와 인쇄

현재 확인된 macOS 인앱 세션에서 1280×800, DPR 1로 촬영한 51×23 클립과 전체화면 캡처는 JPEG/JFIF였다. 이 출력으로는 원래 렌더링의 변경 픽셀 수를 알 수 없다. 퍼블리싱에 허용값을 설정해도 측정에 필요한 원본은 같다. 두 PNG의 원본과 출처가 확보되면 화면별 실제 변경 픽셀 수·비율과 완전 일치 여부를 함께 기록한다.

OpenAI는 내장 브라우저의 사이트별 승인형 개발자 모드를 안내한다. 프로토콜에는 PNG 캡처 명령이 있다. 현재 검증된 연결에서는 해당 명령이 반환하는 무손실 바이트, 탭·문서, 캡처 시점, 뷰포트·배율·본문 경계를 한 제출로 회수하는 데 성공한 기록이 없다. 인쇄에는 추가로 그 키가 시작한 작업의 식별자, 취소 또는 완료 상태와 그 작업의 원본 PDF가 필요하다. [내장 브라우저 개발자 모드](https://learn.chatgpt.com/docs/browser#developer-mode) · [CDP 화면 캡처](https://chromedevtools.github.io/devtools-protocol/tot/Page/#method-captureScreenshot)

호스트에 기능을 요청할 때는 위 두 동작을 따로 제시하면 된다. Codex 입력창에서 `/`를 입력해 피드백을 보내거나 OpenAI 지원 채팅을 이용할 수 있다. 합성 재현에는 앱 버전, OS, 뷰포트와 배율, 반환 포맷, 누른 키와 기대하는 인쇄 결과면 충분하다. [앱 피드백](https://learn.chatgpt.com/docs/reference/troubleshooting#feedback-and-logs) · [OpenAI 지원](https://help.openai.com/en/articles/6614161-how-can-i-contact-support)

그룹 미리보기의 화면 허용값과 키로 생성된 PDF 허용값은 Core에서 따로 설정할 수 있다. 엄격한 PDF 비교는 실제 작업에서 발행된 파일을 받은 다음에 적용된다. [인쇄 작업별 허용값](design-reviewed-controls.md#print-job-pixel-policy)

독립 발급자가 제공하는 원본은 공식 실행에 연결할 수 있습니다. [호스트 원본으로 공식 검수하기](in-app-host-evidence.md)
