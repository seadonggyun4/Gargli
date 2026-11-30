# Run a local QA check

The operator selects a project and its trusted commands. The agent registers the intended cases, submits a specific snapshot and consumes the resulting item-level feedback. A login API checklist runs only its configured API checker.

For the same service in a Codex or Claude conversation, see the [MCP guide](mcp.md).

## Run the example

From the checkout, use Python 3.11+ on macOS or Linux. The following example uses the standard library and a temporary project and history. It runs a real project command that exercises a small WSGI application in-process. The result includes both the HTTP status and whether a session cookie was issued.

```sh
python3 - <<'PY'
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

with TemporaryDirectory() as temp:
    project = Path(temp) / "login"
    shutil.copytree("examples/login", project)
    command = [sys.executable, "-m", "gargli", "--config", str(project / "gargli.json")]

    def call(*args):
        output = subprocess.check_output(command + list(args), text=True)
        return json.loads(output)

    contract = call("register", str(project / "checklist.json"))["contract"]
    target = call("snapshot")["snapshot"]
    run = call("submit", "--contract", contract, "--snapshot", target, "--request", "first-check")
    status = call("status", run["run_id"])
    print(status["current_verdict"])
    for row in run["result"]["items"]:
        print(row["id"], row["status"], row["observed"])
PY
```

For a persistent project, run the same commands against its config. The default history is `.gargli/history.db` beside that config. Use one state database and one task identity throughout the job. To install the CLI in an isolated virtual environment, use `python -m pip install .` and invoke `gargli` in place of `python -m gargli`. The wheel requires no third-party Python runtime modules.

## Connect a checker

Use [the example configuration](../examples/login/gargli.json) and [checklist](../examples/login/checklist.json) as templates.

- The operator sets the project root, task identity, environment label, target paths, baseline paths, and each checker's exact argument list, format, version, target mode and timeout. Each command runs once per fresh submission with the project root as its working directory.
- Put product inputs under `target`. Put test scripts, expectations, runner configuration, lockfiles, mocks, reference data and relevant transitive test inputs under `baseline`. Directories include their descendants and untracked files. Keep generated reports, bytecode, dependencies and history outside these inventories. Up to 20,000 entries and 256 MiB per inventory are supported.
- The operator is responsible for dependency coverage, the trusted runner and its actual execution environment. For `local-process`, the command must test the specified checkout or start its own target from it. An existing service with an unproven deployment snapshot uses `external-service` and yields `UNVERIFIED`.
- Each checklist item names its basis, expectation, checker, exact case and required evidence. Use `["case_result"]` for command and behavior checks. A browser item with a registered reference can also request `"screenshot"`. The checker reports observations and the agent decides how to repair the target.
- Commands execute with the local OS user's permissions. Run project code only in an environment approved for it. Process timeout and captured-output limits apply to the checker. Gargli provides no OS sandbox.

**Existing command.** Select `cases-json` and have the command write one JSON object to stdout. A passing case needs a unique ID, a supported status and a nonempty observation. A bare successful exit, a skipped case, or a report with duplicate case IDs cannot certify the corresponding item.

```json
{"cases":[{"id":"invalid","status":"FAIL","observed":"HTTP 401 with a session cookie"}]}
```

**Playwright Test.** Install the project's Node and Playwright dependencies separately. Select `playwright-json` and configure the existing runner with the JSON reporter writing to stdout, for example `["./node_modules/.bin/playwright", "test", "--reporter=json", "--workers=1", "--retries=0"]`. Bind an item to an exact, unique test title. Multiple projects with the same title, flaky or retried tests, and skipped tests do not supply a passing case. Browser tests additionally need the browsers required by the project. Report import from an earlier run is unsupported.

## Check a screen or a visual reference

For a rendered page, select `playwright-browser` and add a `browser` object to the checklist item. Register the screen, state, viewport in CSS pixels and the project-relative main document under `target`. To compare the rendered viewport, also register a PNG path under `baseline` as the item's `reference`. A registered reference always requires a screenshot. The command and the exact Playwright title come from the same checklist and config used by the CLI and MCP. [Example checklist](../examples/browser/checklist.json) · [Checker configuration](../examples/browser/gargli.json)

The trusted Playwright test exercises the submitted checkout and attaches the following **inline bodies** to the matching test attempt. Use one unique test title per observation. To make an optional visual check run independently, give its operator command a separate test filter, as in the example. Gargli runs the configured command for each selected checker and projects the returned report onto the registered cases. [Example Playwright tests](../examples/browser/checks/indicator.spec.cjs) · [Playwright attachments](https://playwright.dev/docs/api/class-testinfo#test-info-attach)

| Attachment | Required contents |
| --- | --- |
| `gargli-browser` (`application/json`) | The observed `screen`, `state`, `viewport` with integer `width` and `height` (1–4096), and `target_sha256` of the actual document bytes used by the browser. |
| `gargli-screenshot` (`image/png`) | Only required for a reference comparison. Capture the full registered viewport at CSS scale. Use the same rendering environment as the reference. |

The visual check compares **encoded PNG bytes exactly**. It supports non-interlaced 8-bit RGB/RGBA screenshots up to 2 MiB with the registered dimensions. A different encoding of the same pixels can produce `VISUAL_MISMATCH`. The history keeps the reference, screenshot and observation digests. The MCP response omits raw images. Missing or malformed attachments, different document bytes, or a different screen, state or viewport yield `UNVERIFIED`. A change to an existing reference requires baseline review. [Playwright guidance on screenshot environments](https://playwright.dev/docs/test-snapshots)

The example exercises a self-contained HTML page and checks the main navigation response. For a page that loads scripts, styles or an API, the trusted checker must also bind these dependencies to the submitted checkout. The main-document digest alone establishes only that document's identity. A separately running deployment with unknown inputs uses `external-service` and yields `UNVERIFIED`.

### Try the browser example

Install the Gargli CLI and copy [examples/browser](../examples/browser) to a disposable directory. In that copy, install the example's Node dependencies and Chromium, then render the independent [reference design](../examples/browser/checks/reference.html) before registering the checklist.

```sh
npm ci --ignore-scripts --no-audit --no-fund
./node_modules/.bin/playwright install --only-shell chromium
node checks/render-reference.cjs
gargli --config gargli.json register checklist.json
gargli --config gargli.json snapshot
```

Use the returned digests in `gargli --config gargli.json submit --contract CONTRACT --snapshot SNAPSHOT --request first`, then inspect the returned run with `gargli --config gargli.json status RUN_ID`. The checks cover the idle control, the accessible name after a click, and the online color at 160 × 120. To try a repair, change the product color in the copy, submit the new snapshot, restore the product color, then submit once more with a fresh request ID. Keep the reference and checker fixed. The reference renderer refuses to overwrite an existing PNG. For an API-only project, continue using the login example and its Python checker.

## Interpret the result

Read `current_verdict` and `next_action`. The nested `result.verdict` records the outcome at inspection time. A change to the target can make an earlier pass `STALE`. A changed baseline needs review. `CHANGES_REQUIRED` returns failing cases with their expected and observed behavior. `UNVERIFIED` identifies missing evidence. Judgment calls and baseline changes block acceptance. An empty checklist returns `NO_CHECKS`.

For an ordinary fix, keep the contract, change the target, take a new snapshot and submit a fresh request ID. A changed checklist or checker requires an operator decision with `revise CHECKLIST --previous DIGEST --reason TEXT`. The decision records a successor in the same task history. Keep this command outside the agent's autonomous repair loop.

SQLite reserves the attempt before launching the first checker. An identical submission can reuse the stored result. A crash with an unsettled reservation leaves `OUTCOME_UNKNOWN` and blocks further dispatch. Use `status RUN_ID` or, if the response was lost, `status --request-id REQUEST_ID` to read the original run and its current applicability from the existing database. Run IDs, evidence digests, bounded observation text and timestamps support that inspection. A digest identifies bytes and cannot independently establish that a checker's claim is true.

The local limits allow an initial inspection and three changed submissions. Repeated failure on two successive attempts or a failure returning in an A/B/A sequence stops automatic revision. The cumulative reservation limits are 256 checker invocations, 3,600 seconds of configured checker time and 256 accepted submission requests. Per-command timeout defaults to 30 seconds (maximum 300). Combined stdout and stderr capture is capped at 4 MiB. The agent reads the next action in its current session.

CLI exit codes are 0 for a successful operation or current pass, 1 for a non-passing decision or snapshot issue, and 2 for invalid input or a rejected operation. All decisions apply only to the registered scope and observed inputs.
