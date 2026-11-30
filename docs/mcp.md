# Use Gargli from a development conversation

Gargli exposes the CLI's local QA service over stdio. Give the client a project selected by the operator, then ask the agent once to check the product, repair observed failures and report its verified result. The active agent owns the edit. Closing a conversation ends its automatic repair loop. The run history remains available.

## Start a project-scoped connection

Install the Gargli wheel in a virtual environment. Use the absolute path of its `bin/gargli-mcp` and an existing `gargli.json`. The server takes its commands, working directory, scope and time limits from this config. It stores history in `.gargli/history.db` next to the config, using the CLI's default. Discovery does not start a checker or create a database.

For Codex CLI, supply the connection for this invocation. Substitute your own paths.

```sh
codex -C '/path/to/editable-product' \
  -c 'mcp_servers.gargli.command="/path/to/venv/bin/gargli-mcp"' \
  -c 'mcp_servers.gargli.args=["--config","/path/to/operator/gargli.json"]'
```

For Claude Code, put the following connection in a temporary client config. Start the conversation in the editable project with `claude --strict-mcp-config --mcp-config /path/to/client.json`.

```json
{
  "mcpServers": {
    "gargli": {
      "type": "stdio",
      "command": "/path/to/venv/bin/gargli-mcp",
      "args": ["--config", "/path/to/operator/gargli.json"]
    }
  }
}
```

Keep the operator config, checker, baseline and QA history outside the agent's editable product scope. Give the agent its ordinary project editing tools. Choose a trusted checker and an execution environment appropriate for any submitted product code it loads. A workspace sandbox in the client does not by itself sandbox a checker launched by a separate MCP server. Set the client call timeout to cover the project's configured checks. For authentication and tool permissions, use the client's own controls.

Claude Desktop Chat needs both a local Gargli connection and an editor for the selected product. In the pilot, two local extensions supplied these separately. The editor could read and replace one shipping configuration file. Its write required the digest returned by the read. When Desktop asks to use a tool, you can approve that call and let the same conversation continue.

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

P5 covers permanent client installation, updates and rollback.

The CLI and MCP share result semantics and storage. [QA configuration and limits](qa.md)
