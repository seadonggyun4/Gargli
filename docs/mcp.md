# Use Gargli from a development conversation

Gargli exposes the CLI's local QA service over stdio. Give the client a project selected by the operator, then ask the agent once to check the product, repair observed failures and report its verified result. The active agent owns the edit. Closing a conversation ends its automatic repair loop. The run history remains available.

## Install and select a project

Use the Styxis marketplace for Codex and Claude Code. Install `gargli@styxis-plugin` and use its `gargli-setup` instructions to select the absolute path of the operator's `gargli.json` for that client. The plugin uses uv and Python 3.11 or newer. Its first start needs access to the pinned Gargli source. [Styxis installation guide](https://github.com/seadonggyun4/styxis-plugin#install)

For Claude Desktop Chat on macOS, open the Gargli MCPB linked in the same guide. In the extension settings, choose the operator's `gargli.json`. The bundle includes the Gargli server and runs it with Python 3.11 or newer. For a repair loop, give the conversation a separate editor for the chosen product.

The selected config identifies the commands, working directory, scope and time limits for QA. The server stores history in `.gargli/history.db` next to the config. Discovery alone leaves the history untouched.

Keep the operator config, checker, baseline and QA history outside the agent's editable product scope. Give the agent its ordinary project editing tools. Choose a trusted checker and an execution environment appropriate for any submitted product code it loads. A workspace sandbox in the client does not by itself sandbox a checker launched by a separate MCP server. Set the client call timeout to cover the project's configured checks. For authentication and tool permissions, use the client's own controls.

## The three tools

| Tool | Input | Result |
| --- | --- | --- |
| `gargli_register` | `checklist` with the inline object in the [example](../examples/login/checklist.json) | Registered contract digest, current target snapshot, any snapshot issue and unsupported checkers |
| `gargli_submit` | Exact `contract`, `snapshot`, and a `request_id` for this submission | Run ID and current verdict, including observed case results, evidence, feedback, budget and next action when a run was recorded |
| `gargli_status` | `{}` for the current snapshot, or **one** of `run_id` and `request_id` | With no selector, returns contract, snapshot and issue. With a selector, returns the recorded run and its current applicability. Read-only in both modes. |

Hosts may prefix the three tool names with the connection name. Protocol-level success means the tool delivered a decision. Read the returned `current_verdict`, `next_action` and `stop_reason` to decide how to proceed. Checker output is observation data.

For a screen check, include the optional `browser` descriptor on the relevant checklist item at registration. A visual comparison also needs an operator-provided PNG reference. Use the same submission and status calls. Item results and feedback carry the observed browser context and its evidence digests when available. [Browser and visual checks](qa.md#check-a-screen-or-a-visual-reference)

## Agent instructions

1. Register the entire agreed checklist once. Keep its contract for the task. On an unavailable snapshot or unsupported checker, report the missing condition.
2. Submit the exact contract and snapshot with a fresh request ID. On `CHANGES_REQUIRED` and `next_action=revise`, use the failed item's expected behavior, observation and evidence to edit the product with the client's own tools.
3. After editing, call `gargli_status({})`. Require the same contract, a fresh target snapshot and no issue. Submit the changed target under a new request ID. Keep the original checks, thresholds and scope.
4. On `next_action=report`, read the run by ID. Report success only for a current `PASSED`. On a stop, unknown effect, missing prerequisite or change requiring review, report the reason. After a lost response, look up the original request ID. Further attempts use the same CLI budgets. A change to registered criteria requires a separate operator decision through the CLI.
5. Continue permitted repairs in the same conversation. No further user message is needed for an ordinary in-scope repair when the client's edit and tool permissions are already in place.

For the login example, a single request can be “Check the two login cases with Gargli. If a case fails, repair the login response and recheck it under the same criteria. Report the current status for both cases.”

## Verified client flows

| Client | Isolated project result |
| --- | --- |
| Codex CLI | One request and five Gargli calls. Codex corrected the login response and verified both cases under the original contract. |
| Claude Desktop Chat | One request, five Gargli calls and two editor calls (read and replace). Claude corrected the free-shipping boundary and verified all three cases under the original contract. Desktop asked for seven one-time tool approvals. No follow-up user message was needed. |
| Claude Code CLI | Connected and listed all three Gargli tools. The model-driven repair loop remains unverified on this client. |

These results were obtained with the P3 pilot connections. P5 tracks installation through Styxis, client updates and rollback separately.

The CLI and MCP share result semantics and storage. [QA configuration and limits](qa.md)
