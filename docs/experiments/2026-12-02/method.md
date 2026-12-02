# 단일 페이지 테스트와 다중 페이지 테스트 · 비교 방법 / Single-page and multi-page test methods

[HTML 보고서 소스 · HTML report source](index.html) · [조건별 채점 집계 · Grading data (CSV)](results.csv)

## 한국어

- **조건.** 테스트마다 같은 빈 React·Tailwind 시작 소스, 같은 최초 구현 요청, 같은 검사 기준을 사용했습니다. `gpt-6-astra`의 추론 강도는 `medium`이었습니다. 각 조건은 1회였고, 운영자의 추가 입력은 없었습니다. ‘QA 도구 없음’ 조건에서도 공통 파일·셸 도구로 빌드하거나 자체 검사를 할 수 있었습니다. 다른 두 조건은 각각 Playwright MCP와 개선된 Gargli를 사용했습니다.
- **실험 버전.** Gargli 조건은 레이아웃 진단을 포함한 아래 Core 커밋에서 실행했습니다. 이 표에서 검증한 대상은 해당 커밋의 런타임입니다. 외장 SSD 연결이 끊긴 초기 배치를 제외하고 여섯 실행 모두 내부 저장소에서 다시 시작했습니다.
- **채점.** 단일 페이지 테스트는 동작 8개·화면 4개·구현 3개, 다중 페이지 테스트는 업무 동작 17개·화면 16개·구현 3개입니다. 모델 작업이 끝난 뒤 공통 검사기로 각 산출물을 독립 채점했습니다. 화면 검사에서는 RGB 채널 중 하나라도 차이가 16을 초과한 픽셀을 세고, 그 비율이 1% 이하이며 평균 채널 오차가 2 이하일 때 통과로 판정했습니다.
- **시간과 해석.** README의 소요 시간은 구현 시작부터 모델 작업 종료까지로, 추론·도구 사용·자동 수정·실행 중 검수를 포함합니다. 사전 준비와 별도 최종 채점은 제외했습니다. CSV는 구현 시간을 초 단위로, 독립 채점 시간을 소수점 첫째 자리까지 표시합니다. 표의 통과율은 한 산출물이 통과한 항목의 비율입니다. 조건별 반복 성공률은 측정하지 않았습니다.

## English

- **Conditions.** Within each test, all three Codex sessions received the same empty React and Tailwind starter, initial implementation request and grading criteria. Each condition ran once with `gpt-6-astra` at `medium` reasoning effort and no follow-up operator input. The no-QA-tool session retained the common file and shell tools, including the ability to build or run its own checks. The other two conditions used Playwright MCP and the improved Gargli, respectively.
- **Engine and storage.** The Gargli runs used the layout-diagnostics Core commit linked below. The scores describe that runtime. An external SSD disconnected during the first batch. All six reported runs started again on internal storage.
- **Grading.** The single-page test covered eight interactions, four screen comparisons and three implementation checks. The multi-page test covered 17 workflows, 16 screen comparisons and three implementation checks. After each session, the common grader independently scored its final build. A pixel counted as changed if any RGB channel differed by more than 16. A screen passed when at most 1% of pixels changed and mean channel error was at most 2.
- **Timing and interpretation.** Elapsed time covers the implementation session, including reasoning, tool use, automatic edits and in-session checks. Preflight and independent final grading are excluded. The CSV rounds session time to whole seconds and independent grading time to tenths of a second. The pass rate is the share of checks passed by one build. Each condition had a single observation.

[실험 Core 커밋 · Experiment Core commit 357b26a](https://github.com/seadonggyun4/Gargli/commit/357b26a65fa960e30269731e36d37c34826f4ebe)
