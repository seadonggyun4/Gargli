<p align="center">
  <picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/gargli-banner.webp">
    <img src="docs/assets/gargli-banner.gif" width="480" alt="Gargli lunges toward its name beneath a giant shadow.">
  </picture>
</p>

# Gargli

[한국어](README.ko.md)

**Your little QA gargoyle.** Gargli uses browser checks and the project's existing tests to compare what was built with what was requested. Each checklist item reports the expected behavior and the observed result.

## QA priorities

1. **Frontend design and requirements.** The agent turns the HTML mockup and product brief into a checklist. Check the rendered page against the design at the specified screen sizes, and exercise the interactions and states required by the brief.
2. **Source implementation.** Run the project's existing tests on the submitted code to verify individual requirements. For example, an invalid login should return HTTP 401 without issuing a session cookie.

## Architecture and design patterns

Gargli is a modular Python application that runs locally. The CLI and MCP server share one QA service. In a development conversation, Codex or Claude edits the product and Gargli checks each submitted version against the registered criteria.

```mermaid
flowchart TD
    Register["Codex or Claude registers the checklist once"] --> Check["Gargli checks the submitted snapshot"]
    Check -->|revise| Feedback["Gargli returns failure evidence and passing cases to protect"]
    Feedback --> Edit["Codex or Claude edits the product"]
    Edit -->|Submit the new snapshot under the same criteria| Check
    Check -->|report| Report["Agent confirms the run still passes and reports the checked scope"]
    Check -->|stop| Stop["Agent reports the reason for stopping"]
```

| Pattern | How Gargli uses it |
| --- | --- |
| Service layer | Both entry points use the same rules for registration, submission and status. The service checks the criteria and target snapshot before and after running the checks. [Service](gargli/service.py) |
| Checker adapters | Adapters translate project test results and Playwright reports into per-item observations. A case with no observed result stays unverified. [Adapters](gargli/adapters.py) |
| Run history and checkpoints | SQLite records the contract, submissions and results. Separate file checkpoints preserve recoverable target snapshots. [History](gargli/history.py) · [Checkpoints](gargli/checkpoints.py) |
| Bounded feedback loop | Gargli compares individual items with the best retained run and returns evidence for the next edit. Stale or uncertain results, stalled progress and exhausted budgets can stop the loop. [Progress](gargli/progress.py) · [Repair guidance](gargli/guidance.py) |

## Gargli 0.6.0 · Diagnosing layout failures

When a trusted browser checker supplies DOM measurements for the exact screenshots it scored, Gargli can show Codex or Claude which element changed size, where text wrapped, and how the parent positioned it. The feedback separates measurements from possible causes and flags an identical rendered image across changed submissions. The agent can then check whether an edit affected the failing screen. [Layout diagnostics](docs/qa.md#supply-dom-measurements-for-a-layout-failure)

New checklists use repair policy 3. If an earlier regression remains, a repair can continue when it makes a new measurable gain and preserves the protected passes. Operators can use `resume-progress` to review an eligible version 2 run stopped for lack of progress. Prior results, used attempts and reserved checker time carry forward. [Repair and resume rules](docs/qa.md#resume-a-measured-mixed-repair)

### test1 · Repairing an existing build and starting from scratch

Two Codex sessions used the same HTML design and 15 checks, with one initial request per session and no follow-up hints. Each row is one run.

| Starting point | Initial request | Checks passed per scored snapshot | Independent recheck |
| --- | --- | --- | --- |
| Existing React and Tailwind build at 14/15 | Fix the remaining mobile message-management screen and preserve the 14 passes. The request named the screen but gave no diagnosis. | 14 → 14 → 15 | **15/15** |
| Empty React and Tailwind starter | Implement the design’s screens and interactions. The request contained no QA instruction. | 5 → 12 → 15 | **15/15** |

In the repair run, the share of changed pixels on the remaining screen fell from 6.711% to 1.339% to 0.397%. Both runs kept the original visual criteria. A pixel counted as changed when any RGB channel differed by more than 16. Passing required at most 1% changed pixels and a mean channel error of at most 2. The previous checker independently scored both final builds at 15/15, with zero unverified checks, and reproduced every per-case result, error measurement and screenshot digest.

## P6 · Three React and Tailwind builds from one HTML design

On December 1, 2026, three fresh Codex sessions each received the same implementation request once. The request did not mention QA. Each session started with the same HTML design, an empty React and Tailwind project and the same 15 checks. With the project’s Gargli Stop hook enabled, Codex edited the source and resubmitted it in the same conversation.

| Run | Checks passed at each submission (out of 15) | Independent final rebuild |
| --- | --- | --- |
| 1 | 8 → 11 → 11 → 12 → 14 → 15 | 15/15 |
| 2 | 7 → 12 → 12 → 12 → 12 → 15 | 15/15 |
| 3 | 3 → 8 → 10 → 12 → 12 → 14 → 14 → 14 → 15 | 15/15 |

All three final builds passed four screen comparisons, eight interactions and three implementation checks in Chromium. In run 2, the pass count stayed at 12 across four submissions while the measured screen error fell. One response located a label 6.5 px below its reference and listed the 12 cases to preserve. Codex received 105 reference, current and difference thumbnails across the three sessions.

The preceding experiment on this design recorded **6, 9, 6** with ordinary Codex and **15, 12, 11** with the previous Gargli. Only the updated Gargli condition was rerun here. All 21 submissions used the ordinary repair budget. Replaying the earlier 12/15 run exercised the extra repair allowed when a new case passes but another measurement regresses. [Recorded regressions](tests/test_gargli_recorded_guidance.py)

## P6 · test2 comparison using a written brief and an HTML mockup

Two fresh Codex sessions used the same model, the same TXT brief and 12 HTML files, and the same empty React and Tailwind starter. Each received one request in Korean. The English translation follows.

> Use the provided TXT requirements and HTML mockup to implement the screens and interactions in React and Tailwind CSS.

The request contained no QA instruction. The session without Gargli checked its own build and React rendering. The other session had Gargli 0.4.0 configured with a fixed checklist, a browser checker and the project Stop hook. After each session ended, we independently rebuilt its final source and scored both builds against the same 36 checks.

| Codex session | Workflow checks | Visual comparisons | Implementation checks | Total | Elapsed time |
| --- | ---: | ---: | ---: | ---: | ---: |
| Without Gargli | 8/17 | 0/16 | 3/3 | **11/36** | 13 min 15 s |
| With Gargli | 17/17 | 16/16 | 3/3 | **36/36** | 27 min 23 s |

With Gargli, the first submission passed **18/36**. Codex used Gargli’s feedback to edit and resubmit 10 times in the same conversation, with no further user messages. The pass counts were **18 → 20 → 22 → 25 → 27 → 29 → 30 → 34 → 34 → 34 → 36**. At 34, the two remaining visual differences were on the desktop application review and notice management screens.

Both builds opened all 16 screen states. A visual check allowed up to 1% changed pixels and a mean channel error of 2. These results cover one run per condition on this mockup.

## Getting started

Install Gargli from the vero-mcp catalog. In Codex, select `gargli@vero-mcp`. For a regular chat in Claude Desktop on macOS, open the Gargli desktop extension (MCPB) and select your project configuration. [vero-mcp installation guide](https://github.com/seadonggyun4/vero-mcp#install)

To try the CLI, run these commands from the checkout on macOS or Linux with Python 3.11 or later.

```sh
python3 -m gargli --config examples/login/gargli.json register examples/login/checklist.json
python3 -m gargli --config examples/login/gargli.json snapshot
```

## Docs

| Guide | What it covers |
| --- | --- |
| [MCP guide](docs/mcp.md) | Project setup in Codex and Claude Desktop, the three MCP tools, and the Codex Stop hook. |
| [Local QA](docs/qa.md) | API and browser checks, visual comparisons, and reading results. |
| [Repair policy (Korean)](docs/progress-aware-repair.ko.md) | How Gargli measures progress, detects regressions, and decides when to stop. |
| [Product plan (Korean)](docs/gargli-product-and-transition-plan.ko.md) | QA scope, development stages, and experiment results. |

## Apache License 2.0

[License text](LICENSE) · [Copyright notice](NOTICE)
