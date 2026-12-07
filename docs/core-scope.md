# Gargli Core scope and capabilities

[한국어](core-scope.ko.md)

Gargli's first priority is **checking the implemented frontend against the design and brief**. Its second is **checking implementation behavior** with the project's existing tests. The user supplies the design and asks for the implementation. The active Codex or Claude agent builds the product, uses Gargli's failure evidence to repair it, and resubmits under the same criteria. Projects can enable the optional Codex Stop hook to continue outstanding checks before the agent finishes. [Agent setup and Stop hook](mcp.md#codex-stop-hook)

## Available in the public release

The latest public release as of December 7, 2026 is [0.11.0](https://github.com/seadonggyun4/Gargli/releases/tag/v0.11.0).

| Introduced in | What you can check |
| --- | --- |
| 0.3–0.5 | Register a checklist, submit a snapshot and inspect per-item results through the CLI or MCP. Gargli distinguishes an observed product failure from a checker error, retains passing cases and the best submission, and bounds repairs by attempt count and reserved checker time. [MCP guide](mcp.md) · [Repairs and budgets](qa.md#continue-repairs-while-the-product-improves) |
| 0.6 | Link reference, current and difference images to DOM measurements from the same state. The agent can see which element changed size, position or line wrapping and which cases the next edit must protect. [Layout diagnostics](qa.md#supply-dom-measurements-for-a-layout-failure) |
| 0.7–0.8 | Tie actual service responses to a build and check deployment identity before and after the run. Supported targets include images, static assets and local Compose deployments. Check the runner, roles, test fixtures and budget before an official submission. [Deployment checks](qa.md#verify-an-external-deployment) · [Compose](compose.md) |
| 0.9–0.10 | Connect the original brief and permitted HTML mockups to register required screens even when the functional checklist omits them. Exclude areas assigned to the CMS and compare pixels, layout and controls in the retained content. Reuse the same screen IDs and tolerances on a deployment. A required screen mismatch blocks an overall pass even when every functional check passes. [Design and CMS scope](design-scope.md) |
| 0.11.0 | Group several required **local** observations under one requirement ID, such as the initial screen, the state reached by keyboard and the A4 output. Every state must match. Missing evidence leaves the requirement `UNVERIFIED`, with measured differences in other states retained in the details. [Multi-state verdicts](design-states.md#interpret-a-parent-result) |

## Additional capabilities verified in a project-specific build

Twelve commits after the public release, the project-specific installation reached `0.11.7+iab.4`. The table below describes that installation. The preceding table covers what the public catalog ships.

| Area | What was added |
| --- | --- |
| Multiple states and deployed services | Collect required states in batches within one submission and aggregate them under the original requirement ID. When a workflow uses a CMS document, static assets and an API, attribute each response to the deployment that served it. Repeating the same URL across sessions requires fresh evidence for each transaction. |
| Accessibility and business outcomes | Pin the reference and product roles, names and order for each reviewed control, then check what its actual key input does. A screen can cover a button after static labels, checking and unchecking a checkbox, saving and rereading a memo, and locking edits after completion. An observed wrong outcome fails even with identical pixels. |
| Printing | Set independent pixel tolerances for the preview and the PDF issued by its print key. Check the actual print job, page count, record identifiers and page order. |
| In-app evidence | Isolated tests verified a consumer for host-signed evidence, lossless PNGs and original print-job PDFs bound to a request, state and tab. The observed in-app screenshots were JPEG. Delivery of a signed PNG and a PDF issued by the same key action remains unverified on the actual host. |

The project-specific installation passed **48 selected regression tests** covering Core and its evidence handling. A product's own verdict comes from its official project run.

## Where a new requirement belongs

| Owner | Example |
| --- | --- |
| Project and checker | The brief specifies the expected order total after a quantity change. The project checker changes the quantity on a test order, saves it and reads the total again. If the service streams JSON lines, the checker can interpret the original response and supply the item observation. |
| Gargli Core | Bind each observation to its request, snapshot and required state, and apply the registered criteria consistently. If a missing observation or a reused response could produce an overall pass, fix that in Core. |
| Active development agent | Repair the screen or product behavior identified by Gargli and resubmit. Preserve passing cases and report any outstanding items and the reason for stopping. |
