# Earlier React and Tailwind comparisons

[한국어](prior-comparisons.ko.md)

## Single-page test · Repairing an existing build and starting from scratch

Two Codex sessions used the same HTML design and 15 checks, with one initial request per session and no follow-up hints. Each row is one run.

| Starting point | Initial request | Checks passed per scored snapshot | Independent recheck |
| --- | --- | --- | --- |
| Existing React and Tailwind build at 14/15 | Fix the remaining mobile message-management screen and preserve the 14 passes. The request named the screen but gave no diagnosis. | 14 → 14 → 15 | **15/15** |
| Empty React and Tailwind starter | Implement the design’s screens and interactions. The request contained no QA instruction. | 5 → 12 → 15 | **15/15** |

In the repair run, the share of changed pixels on the remaining screen fell from 6.711% to 1.339% to 0.397%. Both runs kept the original visual criteria. A pixel counted as changed when any RGB channel differed by more than 16. Passing required at most 1% changed pixels and a mean channel error of at most 2. The previous checker independently scored both final builds at 15/15, with zero unverified checks, and reproduced every per-case result, error measurement and screenshot digest.

## P6 · Single-page test · Three React and Tailwind builds from one HTML design

On December 1, 2026, three fresh Codex sessions each received the same implementation request once. The request did not mention QA. Each session started with the same HTML design, an empty React and Tailwind project and the same 15 checks. With the project’s Gargli Stop hook enabled, Codex edited the source and resubmitted it in the same conversation.

| Run | Checks passed at each submission (out of 15) | Independent final rebuild |
| --- | --- | --- |
| 1 | 8 → 11 → 11 → 12 → 14 → 15 | 15/15 |
| 2 | 7 → 12 → 12 → 12 → 12 → 15 | 15/15 |
| 3 | 3 → 8 → 10 → 12 → 12 → 14 → 14 → 14 → 15 | 15/15 |

All three final builds passed four screen comparisons, eight interactions and three implementation checks in Chromium. In run 2, the pass count stayed at 12 across four submissions while the measured screen error fell. One response located a label 6.5 px below its reference and listed the 12 cases to preserve. Codex received 105 reference, current and difference thumbnails across the three sessions.

The preceding experiment on this design recorded **6, 9, 6** with ordinary Codex and **15, 12, 11** with the previous Gargli. Only the updated Gargli condition was rerun here. All 21 submissions used the ordinary repair budget. Replaying the earlier 12/15 run exercised the extra repair allowed when a new case passes but another measurement regresses. [Recorded regressions](../../tests/test_gargli_recorded_guidance.py)

## P6 · Multi-page test · Comparing implementations from a written brief and HTML mockups

Two fresh Codex sessions used the same model, the same TXT brief and 12 HTML files, and the same empty React and Tailwind starter. Each received one request in Korean. The English translation follows.

> Use the provided TXT requirements and HTML mockup to implement the screens and interactions in React and Tailwind CSS.

The request contained no QA instruction. The session without Gargli checked its own build and React rendering. The other session had Gargli 0.4.0 configured with a fixed checklist, a browser checker and the project Stop hook. After each session ended, we independently rebuilt its final source and scored both builds against the same 36 checks.

| Codex session | Workflow checks | Visual comparisons | Implementation checks | Total | Elapsed time |
| --- | ---: | ---: | ---: | ---: | ---: |
| Without Gargli | 8/17 | 0/16 | 3/3 | **11/36** | 13 min 15 s |
| With Gargli | 17/17 | 16/16 | 3/3 | **36/36** | 27 min 23 s |

With Gargli, the first submission passed **18/36**. Codex used Gargli’s feedback to edit and resubmit 10 times in the same conversation, with no further user messages. The pass counts were **18 → 20 → 22 → 25 → 27 → 29 → 30 → 34 → 34 → 34 → 36**. At 34, the two remaining visual differences were on the desktop application review and notice management screens.

Both builds opened all 16 screen states. A visual check allowed up to 1% changed pixels and a mean channel error of 2. These results cover one run per condition on this mockup.
