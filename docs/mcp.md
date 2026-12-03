# Use Gargli from a development conversation

Gargli exposes the CLI's local QA service over stdio. Select a project and register its checklist. The opt-in Codex Stop hook below connects ordinary implementation requests to the same QA loop. An agent can also invoke the three tools directly. The active agent owns the edit. Closing a conversation ends its automatic repair loop. The run history remains available.

## Install and select a project

In Codex, install `gargli@vero-mcp` from the vero-mcp marketplace. Follow the plugin’s `gargli-setup` instructions to select the absolute path of the operator’s `gargli.json`. The plugin uses uv and Python 3.11 or newer. Its first start needs access to the pinned Gargli source. [vero-mcp installation guide](https://github.com/seadonggyun4/vero-mcp#install)

For Claude Desktop Chat on macOS, open the Gargli MCPB linked in the same guide. In the extension settings, choose the operator's `gargli.json`. The bundle includes the Gargli server and runs it with Python 3.11 or newer. For a repair loop, give the conversation a separate editor for the chosen product.

The selected config identifies the commands, working directory, scope and time limits for QA. The server stores history in `.gargli/history.db` next to the config. Discovery alone leaves the history untouched.

Keep the operator config, checker, baseline and QA history outside the agent's editable product scope. Give the agent its ordinary project editing tools. Choose a trusted checker and an execution environment appropriate for any submitted product code it loads. A workspace sandbox in the client does not by itself sandbox a checker launched by a separate MCP server. Set the client call timeout to cover the project's configured checks. For authentication and tool permissions, use the client's own controls.

### Enable Chromium design comparisons

The 0.9.0 Codex plugin locks Playwright alongside the Gargli engine. From the installed plugin directory, provision its matching Chromium headless shell once for the account that runs Codex.

```sh
uv run --no-config --no-env-file --frozen python -m playwright install --only-shell chromium
```

For Claude Desktop on macOS, the MCPB bundles Gargli. To run design comparisons, create a Python 3.11+ virtual environment in an operator-owned directory and select that directory in the extension's optional **Trusted Python environment for design checks** setting. Use the same account for provisioning and for Claude Desktop.

```sh
python3 -m venv "$HOME/.venvs/gargli-design-0.9"
"$HOME/.venvs/gargli-design-0.9/bin/python3" -m pip install 'playwright==1.56.0'
"$HOME/.venvs/gargli-design-0.9/bin/python3" -m playwright install --only-shell chromium
```

The MCP server does not download a browser during tool discovery or QA. After an upgrade, open a fresh Gargli connection and check the server version returned by MCP initialization. To verify design readiness, submit a scoped local UI fixture with a known reference and target. [Configure the original brief and HTML reference](design-scope.md)

## The three tools

| Tool | Input | Result |
| --- | --- | --- |
| `gargli_register` | `checklist` with the inline object in the [example](../examples/login/checklist.json) | Registered contract digest, current target snapshot, any snapshot issue and unsupported checkers |
| `gargli_submit` | Exact `contract`, `snapshot`, and a `request_id` for this submission | Run ID and current verdict, including observed case results, evidence, feedback, budget and next action when a run was recorded |
| `gargli_status` | `{}` for the current snapshot, or one of `preflight: true`, `run_id`, or `request_id` | Inspect the current snapshot, preflight the next submission, or read a recorded run. All queries are read-only. |

Hosts may prefix the three tool names with the connection name. Protocol-level success means the tool delivered a decision. Read the returned `current_verdict`, `next_action` and `stop_reason` to decide how to proceed. Checker output is observation data.

For a screen check, include the optional `browser` descriptor on the relevant checklist item at registration. A visual comparison also needs an operator-provided PNG reference. Use the same submission and status calls. Item results and feedback carry the observed browser context and its evidence digests when available. [Browser and visual checks](qa.md#check-a-screen-or-a-visual-reference)

A configured external-service checker uses the same three tools. The operator selects the service and deployment digest; submit checks identity before and after the inspection and verifies each returned case. For results marked `service_observation_scope: during_run_only`, report the recorded deployment and inspection time. Status and duplicate requests read that run without probing the endpoint. Operators can save a recorded run locally with [export-run](qa.md#keep-the-records-on-the-qa-workstation). [External deployment contract](qa.md#verify-an-external-deployment)

With `design.external_checker`, registration generates the same required design IDs for the deployment. Submit the original functional checklist and read the measured outcomes on those IDs. A missing observation on a required screen blocks overall completion. [Chromium checker interface](design-scope.md#check-the-same-design-on-a-deployment)

Call `gargli_status` with `{"preflight": true}` before a formal submission to inspect the operator's reviewed prerequisites and the next reservation. The server reads its selected configuration and local evidence. The model supplies no paths or credentials. This query is exclusive with `run_id` and `request_id`. Readiness does not produce a QA verdict. [Preflight policy and evidence](qa.md#inspect-readiness-before-submission)

## Read a repair response

On `next_action=revise`, read `repair_guidance.repair_priority` first when present. It names a failed case, its measured blocking axis, the observations behind that choice and what the next submission must show. Related cases share measured evidence and can be checked after the same edit. Keep `protect_items` passing. If a suggested change would break a required interaction or remove keyboard access, identify the conflict and use the next independent blocker. A repair suggestion never awards a pass or extends a budget.

Read `current_verdict` and `next_action` before choosing an edit. Top-level `repair_guidance` names the submission, its comparison run and the remaining repair budget. For `revise`, the selected priority leads `focus_items`. Previously passing cases that now fail are considered first. The other entries retain their comparison details. `restore_items` identifies the lost passes and `protect_items` identifies cases passing in this snapshot. A metric delta is current minus comparison value in the metric's own unit. For a `minimize` metric, a positive delta is worse. A delta beyond the finite number range is returned as a `change_decimal` string with `change=null`.

When a focused case has localized evidence, `location` supplies viewport geometry and any measured element offsets. On MCP, `repair_guidance.attached_previews` maps each image content block to its item, role, digest and zero-based `content_index`. Index 0 contains the JSON text. An actionable response can include the reference, current and difference thumbnails for up to two priority items with images. JSON retains dimensions and digests. Other reported cases remain inspectable in `result.items`. On `stop`, report the reason and unresolved cases. On `report`, report the current verified scope. Historical observations remain available for inspection. [Visual evidence contract](qa.md#locate-a-visual-failure)

A trusted checker can also supply measured layout for the scored reference and product images. Use the observed boxes, parent relationships, text lines and computed styles to locate the relevant component. Treat any suggested explanation as a hypothesis to check in the product. A change outside the viewport can resize a centered container and move visible content. When two consecutive submissions produce identical full-resolution PNG bytes for the same case and state, `repair_guidance.unchanged_renders` names the items and the previous run. Use that information to reconsider which part of the layout the last edit affected. [Supplying DOM measurements](qa.md#supply-dom-measurements-for-a-layout-failure)

When several checklist IDs use the same checker and case, each item keeps its own verdict, observation and evidence receipt. An alias can identify the item containing its geometry with `visual_evidence.visual_item_id`. Identical focus locations for that case use `location_item_id` to reference the first matching focus entry. Preview indices follow focus order, including when the first focused item is an alias.

For a failed built-in design check, read `focus_items[].location.repair_axes` in the repair guidance when present. The pixel bounds locate a changed area. Signed geometry differences and the first differing control help identify what to inspect. An added name on a previously unnamed control can be retained. Inspect the first blocking control difference for the role, position, state or observed behavior to repair. Confirm the registered interaction still works after the edit. The three images for a case use the reference, current and difference roles in `attached_previews`. Its `content_index` identifies the matching MCP image block. A retained passing case belongs in the next check after the edit.

The best comparable run and the saved run with the broadest passing set can differ. For a mixed result under repair policy 3, `repair_guidance.continuation_basis` explains why another repair is available. `coverage_gain` identifies additional passing cases to protect. `metric_gain` identifies measurable progress on a failing case while previous passes remain intact. The CLI can recover either saved version into a fresh directory. Each submission checks the current target. [Repair and checkpoint rules](qa.md#continue-repairs-while-the-product-improves)

A `TIME_BUDGET` response supplies the reserved seconds, limit, next reservation and shortfall. The operator can review an increase using the local CLI. The three MCP tools and the Stop hook keep their existing permissions. A `CHECKER_REVIEW_REQUIRED` stop asks the operator to inspect the checker and the affected unverified cases before continuing. [Operator commands and checker reports](qa.md#manage-the-tasks-reserved-checker-time)

New contracts with built-in design checks can grant a targeted edit when all prior passes hold, progress on other pages is measurable and the regression is confined to one reference page. Read the page, item IDs and comparison axes in `result.progress.design_repair`. On a grant the continuation basis is `repair_regressed_page`. Recheck the unchanged criteria after editing. Each page can receive this credit once, for at most two pages per contract; the task's original revision and time limits still apply. Historical contracts retain the policy stored at registration.

After an operator resumes a stopped mixed repair, `gargli_status({})` identifies the source run in `repair_resume`. Follow its `next_action`. For `revise`, protect the passing cases listed in `repair_guidance`, edit the target, and submit its changed snapshot against the successor contract. The three MCP tools have no operator resume operation. [Review and resume a stopped repair](qa.md#resume-a-measured-mixed-repair)

## Agent instructions

1. Register the entire agreed checklist once. Keep its contract for the task. On an unavailable snapshot or unsupported checker, report the missing condition.
2. Finish edits and wait for the build to exit. Submit the exact contract and snapshot with a fresh request ID. Await the tool response before starting another edit, formatter or build. On `CHANGES_REQUIRED` and `next_action=revise`, use the failed item's expected behavior, observation and evidence to edit the product with the client's own tools.
3. After editing, call `gargli_status({})`. Require the same contract, a fresh target snapshot and no issue. Submit the changed target under a new request ID. Keep the original checks, thresholds and scope.
4. On `next_action=report`, read the run by ID. Report success only for a current `PASSED`. On a stop, unknown effect, missing prerequisite or change requiring review, report the reason. After a lost response, look up the original request ID. Further attempts use the same CLI budgets. A change to registered criteria requires a separate operator decision through the CLI.
5. Continue permitted repairs in the same conversation. No further user message is needed for an ordinary in-scope repair when the client's edit and tool permissions are already in place.

If the target changed during a completed local check, the recorded run stays `STALE`. Its item observations cannot establish the score of the edited product. When the server returns `next_action=resubmit_stable_snapshot`, wait for all writes to finish and read `gargli_status({})`. Submit the exact snapshot identified by its current `snapshot_recovery` once, with a fresh request ID, and wait for the receipt. This uses the existing attempt and time budgets. Another change during recovery ends the attempt sequence. An unknown outcome still requires looking up the original request ID.

For the login example, a single request can be “Check the two login cases with Gargli. If a case fails, repair the login response and recheck it under the same criteria. Report the current status for both cases.”

## Codex Stop hook

Gargli includes the MCP service and the optional Codex Stop hook in the same pinned Python environment. Select the reviewed project with the plugin’s `gargli-setup` instructions. In that project, use `gargli_register` once to register the agreed checklist and keep its returned contract digest.

The hook runs from trusted project settings. For the vero-mcp installation, replace the absolute paths and contract placeholder in the example below. Use the full path of the installed Gargli plugin directory containing its `uv.lock`, and the same `gargli.json` selected for the MCP. If you installed Gargli into a dedicated Python environment instead, replace the quoted uv invocation through `gargli-codex-hook` with that environment's absolute `bin/gargli-codex-hook` path. Store the hook in the trusted project’s `.codex/hooks.json`.

```json
{
  "hooks": {
    "Stop": [{"hooks": [{
      "type": "command",
      "command": "'/absolute/path/to/uv' run --no-config --no-env-file --frozen --project '/absolute/path/to/installed/gargli' gargli-codex-hook --config '/absolute/project/gargli.json' --contract REPLACE_WITH_REGISTERED_SHA256",
      "timeout": 30
    }]}]
  }
}
```

Review and trust the exact hook in Codex using `/hooks`. Open the implementation session in the configured project root with the Gargli MCP and ordinary product-edit permissions. A request such as “Rebuild the supplied design in React and Tailwind” can then reach QA without a second user instruction. This Stop-only hook applies to every eligible turn in the selected project root, so enable it for implementation work. When QA is due it asks the active Codex session to use ordinary MCP and edit tools. It issues one continuation for a given contract, last run and type of needed action, including across concurrent sessions. Returning to the same state without a new submission produces an incomplete-verification notice. The hook cannot resume a closed session. Claude Desktop continues to use the three MCP operations and its normal host permissions. [OpenAI hook configuration and trust](https://developers.openai.com/codex/hooks) · [Progress and limits](qa.md#continue-repairs-while-the-product-improves)

## P3 pilot results

| Client | Isolated project result |
| --- | --- |
| Codex CLI | One request and five Gargli calls. Codex corrected the login response and verified both cases under the original contract. |
| Claude Desktop Chat | One request, five Gargli calls and two editor calls (read and replace). Claude corrected the free-shipping boundary and verified all three cases under the original contract. Desktop asked for seven one-time tool approvals. No follow-up user message was needed. |

P5 covers Codex and regular chats in Claude Desktop on macOS. Each client needs its own evidence from the public Gargli package for installation, tool discovery, a one-request repair loop, update and recovery. The Desktop check uses the MCPB and an editor scoped to the test product. Record any host approval prompts separately from follow-up user messages.

The vero-mcp catalog also publishes Claude Code metadata. An earlier CLI pilot listed the three tools. Claude Code is outside Gargli’s planned client support, and its results do not count toward Desktop acceptance.

## P5 verification in Codex

On December 1, 2026, the Codex CLI app-server bundled with the macOS desktop application (`0.171.0-alpha.13.2`) used the public Gargli 0.3.0 plugin before the catalog rename in the user's default profile. All 12 published plugin files matched the [archived 0.3.0 catalog inventory](https://github.com/seadonggyun4/vero-mcp/blob/7216a0218535f3660392eca7253f00eb15bb1a62/release.json). All nine installed Python source modules matched the [engine commit in the uv lockfile](https://github.com/seadonggyun4/Gargli/tree/648c51c2ff53a8ace18e2ab2cd0e00c665b20516/gargli).

The test selected one synthetic login project through the installed launcher's `select --client codex --config` command. An earlier discovery check returned all three tool names with no saved project. On this host, putting `GARGLI_CONFIG` in the parent environment did not select it for the plugin process. Use the setup skill to select the project and open a new connection. A read-only `gargli_status({})` can check the selection before registering work.

| Step in the single model turn | Observed result |
| --- | --- |
| Register and submit the initial target | The invalid-credentials case returned 401 **with** a session cookie. Gargli reported `CHANGES_REQUIRED`. The checker exited 1, so the valid-credentials case was initially `UNVERIFIED`. |
| Edit and resubmit | Codex changed one line in the product response table, obtained the new snapshot and submitted it under the original contract. Both valid credentials (200 with cookie) and invalid credentials (401 without cookie) passed. |
| Read the final run | `gargli_status` returned a current `PASSED`. The five completed MCP calls all carried the published plugin ID. The host recorded three one-time approvals. |

**Recovery on the default profile.** The official Codex CLI removed Gargli and reinstalled the public 0.3.0 plugin. A fresh app-server connection listed the three tools and read the same final run as `PASSED`. Both QA runs, their history digest and other plugin settings were preserved. The test cleared its own temporary project selection, returning the enabled plugin to its previous unselected state.

**Version change on an isolated profile.** Codex CLI 0.141.0 installed public 0.3.0, a local `0.3.1-p5fixture.1` test package with the same engine, then public 0.3.0 again. With the project's checker pinned to a stable absolute path, the previous run remained `CHANGES_REQUIRED` throughout the switch. Only a product correction and a new submission earned `PASSED`. With a checker named only `python3`, uv resolved the command inside each version's plugin environment. Gargli returned `BLOCKED / CHECKER_CHANGE_REVIEW_REQUIRED` when the invocation path changed. For a long-lived baseline, select a stable project-managed checker path before registration. Review subsequent changes to that checker.

The live model evidence covers the CLI app-server. The graphical Codex Desktop chat and an upgrade between two published plugin versions remain unverified.

## P5 verification in Claude Desktop Chat

On December 1, 2026, a regular macOS Claude Desktop chat used the public MCPB for Gargli 0.3.0. The archive SHA-256 was `7405fd1a57935cb4a5012054af9c1031cf5674b5fe972415df76e4d5ac5f2db2`. All 14 installed files matched the archive. [archived 0.3.0 catalog inventory](https://github.com/seadonggyun4/vero-mcp/blob/7216a0218535f3660392eca7253f00eb15bb1a62/release.json) · [Gargli 0.3.0 release](https://github.com/seadonggyun4/Gargli/releases/tag/v0.3.0)

One user request produced five Gargli calls and two calls to a separate fixture editor (one read and one edit). The first submission returned `CHANGES_REQUIRED`. The editor changed the product’s shipping rule, and Claude submitted the new snapshot under the original contract. The final lookup by run ID returned a current `PASSED` for all three cases. The number of host approval prompts was not measured.

| Order subtotal (cents) | Required shipping (cents) | Shipping after the edit (cents) |
| --- | --- | --- |
| 4,999 | 300 | 300 |
| 5,000 | 0 | 0 (previously 300) |
| 5,001 | 0 | 0 |

Desktop’s update flow was exercised from public 0.3.0 to a **local test package**, `0.3.1-p5fixture.1`, carrying the same server code. The extension stayed enabled, its selected project was unchanged, and its two recorded runs and their history digest were preserved. This exercised the installed client’s update mechanism. A release-to-release update from two published versions remains unverified.

### Restore the public MCPB

1. Record the selected project config and keep its `.gargli/history.db` with the project. Remove the Gargli test extension in Claude Desktop’s extension settings.
2. Install the public 0.3.0 MCPB from the release above. Re-select the same `gargli.json` in the extension settings and save.
3. Confirm that Gargli is enabled, the installed files match the public archive and the project history still contains both runs. Check that the connection lists `gargli_register`, `gargli_submit` and `gargli_status`. Tool discovery leaves the recorded submissions intact.

After the test package was removed and public 0.3.0 reinstalled, all 14 files matched the release. Claude Desktop reconnected and received its tool list. A read-only lookup through the restored launcher returned the original final run as `PASSED`. Both runs, the project configuration and the history digest matched their pre-update values. The temporary editor was removed.

The CLI and MCP share result semantics and storage. [QA configuration and limits](qa.md)

## Develop from a scoped UI brief

For a UI project, point the trusted configuration at the user's unchanged request and its local HTML reference. An agent can register only functional items and the server still adds the required design comparisons. Registration and status expose `design_scope.required_items`, `excluded` and `suppressed_items`. Observe the same scope during repairs. Resolve a missing source or a mixed functional/shell checker before reporting completion. [Project setup, scope rules and observations](design-scope.md)
