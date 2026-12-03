# Run a local QA check

The operator selects a project and its trusted commands. The agent registers the intended cases, submits a specific snapshot and consumes the resulting item-level feedback. A login API checklist runs only its configured API checker.

To use the same service in Codex or in a regular chat in Claude Desktop on macOS, follow the [MCP guide](mcp.md).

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

- The operator sets the project root, task identity, environment label, target paths, baseline paths, and each checker's exact argument list, format, version, target mode and timeout. Each selected checker runs from the project root. A bound external checker also runs two identity probes.
- Put product inputs under `target`. Put test scripts, expectations, runner configuration, lockfiles, mocks, reference data and relevant transitive test inputs under `baseline`. Directories include their descendants and untracked files. Keep generated reports, bytecode, dependencies and history outside these inventories. Up to 20,000 entries and 256 MiB per inventory are supported.
- The operator is responsible for dependency coverage, the trusted runner and its actual execution environment. For `local-process`, the command must test the specified checkout or start its own target from it. For a running service, use `external-service` and review its [deployment binding](#verify-an-external-deployment). An unbound checker stays unverified and makes no calls.
- Each checklist item names its basis, expectation, checker, exact case and required evidence. Use `["case_result"]` for command and behavior checks. A browser item with a registered reference can also request `"screenshot"`. The checker reports observations and the agent decides how to repair the target.
- Commands execute with the local OS user's permissions. Run project code only in an environment approved for it. Process timeout and captured-output limits apply to the checker. Gargli provides no OS sandbox.

**Existing command.** Select `cases-json` and have the command write one JSON object to stdout. A passing case needs a unique ID, a supported status and a nonempty observation. A bare successful exit, a skipped case, or a report with duplicate case IDs cannot certify the corresponding item.

```json
{"cases":[{"id":"invalid","status":"FAIL","observed":"HTTP 401 with a session cookie"}]}
```

A checker that detects its own invalid measurement can report the affected case explicitly:

```json
{"cases":[{"id":"amount","status":"UNVERIFIED","code":"CHECKER_ERROR","observed":"The checker selected a checkbox for a numeric fill operation."}]}
```

Preserve the case code through any reporting wrapper. A wrong computed amount or an absent required control with a valid locator is an observed product failure. A checker fault leaves the affected case unverified and pauses automated repairs for operator review. Inspect `repair_guidance.checker_errors` for the affected measurements and `product_failures` for independently observed failures. A checker review preserves the previous best and stagnation count.

If a command imports helper files, register them in its checker configuration before the run, for example `"review_files": ["checks/behavior.cjs"]`. Each path must be a regular file in the declared baseline. After correcting an implicated checker input, the operator runs the existing `revise` command with the previous contract and a reason. Keep the declared helper paths fixed for that review. A change only to the product, checklist wording or checker version label leaves the stop in force. The next submission remains subject to the task's existing limits.

**Playwright Test.** Install the project's Node and Playwright dependencies separately. Select `playwright-json` and configure the existing runner with the JSON reporter writing to stdout, for example `["./node_modules/.bin/playwright", "test", "--reporter=json", "--workers=1", "--retries=0"]`. Bind an item to an exact, unique test title. Multiple projects with the same title, flaky or retried tests, and skipped tests do not supply a passing case. Browser tests additionally need the browsers required by the project. Report import from an earlier run is unsupported.

## Recover a moved Node checker

If a local Node checker moves or an update replaces its executable, Gargli can report `CHECKER_CHANGE_REVIEW_REQUIRED` before the next submission. An operator who retains the original executable bytes at another path can restore the existing contract. The last submission, its protected passes, the pending repair and the remaining revisions and time all stay on the same task.

Use the registered absolute Node path and SHA-256, the current contract digest, and the absolute path to the retained executable. Preview the selection first.

```sh
python -m gargli --config gargli.json relocate-executable \
  --contract "$contract" --from "$original_node" --to "$retained_node" \
  --sha256 "$registered_sha256" --reason "Use the retained Node after a runtime update"
```

Review the checker names and paths in the output. Run the same command with `--apply "$review_sha256"` using the digest from that preview. The selection is immutable for that executable and contract. Choose a persistent location. Reapplying the same reviewed selection is idempotent. Inspect the selection and read the last run before editing.

```sh
python -m gargli --config gargli.json executable-relocations
python -m gargli --config gargli.json status "$last_run"
```

This recovery covers POSIX local `cases-json` checks using a regular native `node` executable. Keep the retained copy in an operator-controlled location outside the product project. Each recovered launch uses a verified private copy of the selected bytes, the original checker arguments and the project working directory. Check the behavior of any dependency that discovers resources relative to `process.execPath`. The executable digest covers the binary itself. Scripts, browser assets and dependencies still rely on their registered inputs and the operator’s environment. MCP and the Stop hook can use an applied selection. The local operator CLI owns its creation.

## Verify an external deployment

For each independently deployed service, configure a trusted `cases-json` checker. The operator selects its endpoint and transport in the checker’s registered configuration. For example, a deployment pipeline can record the immutable image or release-manifest SHA-256 together with the Gargli inventory digest of the source it built. The running service must expose trustworthy evidence of that mapping. An editable version label or a healthy endpoint cannot establish it.

An example checker entry follows. Substitute the actual deployment digest and include the checker, its endpoint selection and relevant dependencies in the reviewed baseline.

```json
{
  "format": "cases-json",
  "argv": ["python3", "checks/service_checks.py"],
  "version": "1",
  "target_mode": "external-service",
  "timeout_seconds": 30,
  "service_binding": {
    "service": "equipment-api",
    "deployment": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "probe_timeout_seconds": 5
  }
}
```

1. With `GARGLI_SERVICE_PHASE=identity`, the checker reads deployment metadata from the selected service and prints exactly one JSON object, then exits successfully. Its only field is `service_identity`, an object with `service`, `deployment` and `snapshot`. The service name and deployment digest must match the operator’s binding. The reported snapshot must equal the submitted Gargli target inventory SHA-256. Each probe has its own 1–30 second timeout and a combined 4 KiB output limit.
2. On a match, Gargli invokes the same command with `GARGLI_SERVICE_PHASE=check`. Each product observation carries its own `service_identity` alongside the ordinary case ID, status and observation. Derive it from the actual response or other trusted provenance covering that case. In a multi-request case, confirm the same identity for every response used in its verdict. Leave the case unverified when the endpoint, replica or dependency that produced its result cannot be identified. Copying the expected configuration or the earlier probe into every result cannot establish provenance.
3. After the checker exits, Gargli probes again. If its identity changed or cannot be read, product observations from that checker become `UNVERIFIED`; independent checkers keep their results. When both probes match, only cases lacking matching evidence lose their product verdict. Missing evidence prevents an overall pass; a verified product failure remains visible even alongside an unverified sibling. An unsettled process outcome retains the existing `OUTCOME_UNKNOWN` stop.

`result.receipts[checker].service_binding` records the expected identity and the outcome of each probe. `result.service_observation_scope` is `during_run_only`. Reading status or repeating a submitted contract and snapshot returns the recorded observation without contacting the service. To inspect a new deployment, review its binding and use the existing contract revision workflow. Existing task limits and history continue to apply. A fresh reservation for the example costs three calls and 40 seconds.

The [loopback regression fixture](../tests/test_gargli_external_service.py) includes a checker that reads identity from response metadata and covers mixed case outcomes. The same CLI and MCP submission entry points apply.

For required visual cases, select a dedicated external checker on the existing design definition. Gargli then measures the deployed Chromium page under the original generated IDs and tolerances. [Check the same design on a deployment](design-scope.md#check-the-same-design-on-a-deployment)

### Record the source used by a deployment

In the build job, freeze the checkout and capture the exact product paths selected by the QA configuration **before** running the build. The target inventory covers relative paths, ordinary file modes and file contents. Include the inputs the build actually consumes. Keep generated artifacts and evidence outside the target and baseline. The build job must use the captured checkout throughout the build.

```sh
gargli --config "$QA_CONFIG" build-capture --service equipment-api --environment dev \
  --output "$EVIDENCE_DIR/build.json"
```

Retain the returned `capture_sha256` in the build system's protected job outputs. After the build, connect the capture to the artifact delivered by that job. For an image, use the exact raw manifest bytes and digest returned by the registry for the deployed manifest. For a static site, use the immutable release bundle and its SHA-256 from the delivery system.

```sh
gargli --config "$QA_CONFIG" deployment-bind --service equipment-api --environment dev --capture "$EVIDENCE_DIR/build.json" \
  --capture-sha256 "$CAPTURE_SHA256" --kind oci-manifest \
  --artifact "$RAW_IMAGE_MANIFEST" --deployed-digest "$REGISTRY_DIGEST" \
  --output "$EVIDENCE_DIR/identity.json"
```

For static assets, replace `oci-manifest` with `static-bundle`, and supply the deployed bundle bytes and their digest. Both commands use fresh output paths. Use a distinct environment name and binding for production. For rolling deployments, retain a separate identity for each active release.

Serve the generated `identity.json` envelope from metadata tied to that release. Keep it outside the bytes whose digest it contains. A CDN or API must also attribute **each observed response** to the release that served it, for example by attaching the identity from the selected backend or immutable asset revision. A shared header injected from the latest release alone cannot identify a cached response. The application, deployment system and trusted checker provide that provenance. Gargli itself does not deploy the artifact or authenticate a registry.

Set `service_binding.environment` to the same name. The probe envelope and case identity now contain the four fields `service`, `environment`, `deployment` and `snapshot`. The existing three-field 0.7.0 contract still applies to bindings without an environment. In an environment-bound run, missing evidence yields `SERVICE_SNAPSHOT_UNVERIFIED`, conflicting identity yields `SERVICE_SNAPSHOT_MISMATCH`, and an observed switch of deployment in the same service and environment during a check yields `SERVICE_SNAPSHOT_CHANGED`.

For Docker Compose builds delivered and run on a local engine, use the [registry-free Compose workflow](compose.md). It verifies an image configuration and container instance, including restarts.

### Keep the records on the QA workstation

Store run history, build captures and exports on the operator's workstation. The MCP server keeps its existing SQLite history at `.gargli/history.db` beside the selected local `gargli.json`. When the configuration and product checkout are in different directories, the configuration's `root` can point to the checkout. Keep using the same configuration and database for an existing task. The CLI's global `--state` selects an existing history at a custom path.

From the local QA project, the following paths keep build, deployment and run records together:

```sh
(umask 077 && mkdir -p .gargli/builds .gargli/deployments .gargli/exports)
```

For each release, pass fresh paths such as `.gargli/builds/build-001.json` and `.gargli/deployments/release-001.json` to the build and deployment commands above. Put these directories under the local config or product project and outside its registered input trees. Deploy only the release identity metadata needed to attribute responses, for example through the delivery system's release metadata. The target server does not need the workstation's SQLite database, exported runs or per-run files.

After a formal submission returns its run ID, inspect it or save its recorded result:

```sh
gargli --config "$QA_CONFIG" status "$RUN_ID"
gargli --config "$QA_CONFIG" export-run "$RUN_ID" --output ".gargli/exports/$RUN_ID.json"
```

The export contains the stored contract, snapshot, verdict, items, receipts and reserved calls/seconds. It preserves an uncertain run with its original state. The export reports its SHA-256 and refuses to overwrite an existing file. Treat it as private project evidence because the stored observations can include product data. Export and status do not contact the tested service.

### Inspect readiness before submission

Run `gargli --config "$QA_CONFIG" preflight` or call `gargli_status({"preflight":true})`. The report identifies affected checklist items, unmet requirements, shortfalls in the next reservation and actions the operator can take. It inspects local evidence and registered inputs. It opens no service connection, executes no checker, and reserves no run or budget. Readiness describes the time of inspection. Official submission still checks current inputs, limits and deployment identity.

The operator can declare prerequisites in the QA configuration by checklist item ID. For an external item that genuinely needs no account or fixture, explicitly use an empty requirements object. The service identity still needs fresh evidence. Keep the evidence file beside the protected configuration, outside the product target and baseline.

```json
{
  "preflight": {
    "evidence_file": "preflight-evidence.json",
    "requirements": {
      "EQ-01": {"role": "reviewer", "jurisdiction": "region-a", "fixture": "isolated-case"},
      "EQ-02": {}
    }
  }
}
```

Derive an offline summary from a trusted, independently obtained observation of the actual account scope, fixture and release. Use synthetic aliases. Do not put login details, tokens, account names, customer records or raw authentication responses in the file. The following template shows one item. Replace placeholders with actual digests and timezone-qualified observation times. Each required external item needs its own entry. The source digest is a traceable reference supplied by the operator; Gargli does not retrieve the referenced document or turn this summary into proof of a live login.

```json
{
  "version": 1,
  "task": "equipment-qa",
  "contract": "<registered contract SHA-256>",
  "snapshot": "<submitted inventory SHA-256>",
  "observed_at": "<RFC3339 time>",
  "expires_at": "<RFC3339 time, at most 24 hours after observation>",
  "source_digest": "<SHA-256 of the trusted upstream evidence>",
  "items": {
    "EQ-01": {
      "service_identity": {
        "service": "equipment-api", "environment": "dev",
        "deployment": "<artifact SHA-256>", "snapshot": "<submitted inventory SHA-256>"
      },
      "account": {"available": true, "role": "reviewer", "jurisdiction": "region-a"},
      "fixture": {"available": true, "id": "isolated-case", "synthetic": true, "isolated": true}
    }
  }
}
```

Changing a registered policy requires the ordinary operator review. Refreshing the observation file at its selected path does not change that policy. A local checker without declared prerequisites can be assessed using its registered inputs and budgets alone. Where a prior submission exists for the same contract and snapshot, inspect that recorded run before requesting another check. Only the normal submission transaction can reserve a fresh run.

## Check a screen or a visual reference

For a rendered page, select `playwright-browser` and add a `browser` object to the checklist item. Register the screen, state, viewport in CSS pixels and the project-relative main document under `target`. To compare the rendered viewport, also register a PNG path under `baseline` as the item's `reference`. A registered reference always requires a screenshot. The command and the exact Playwright title come from the same checklist and config used by the CLI and MCP. [Example checklist](../examples/browser/checklist.json) · [Checker configuration](../examples/browser/gargli.json)

The trusted Playwright test exercises the submitted checkout and attaches the following **inline bodies** to the matching test attempt. Use one unique test title per observation. To make an optional visual check run independently, give its operator command a separate test filter, as in the example. Gargli runs the configured command for each selected checker and projects the returned report onto the registered cases. [Example Playwright tests](../examples/browser/checks/indicator.spec.cjs) · [Playwright attachments](https://playwright.dev/docs/api/class-testinfo#test-info-attach)

| Attachment | Required contents |
| --- | --- |
| `gargli-browser` (`application/json`) | The observed `screen`, `state`, `viewport` with integer `width` and `height` (1–4096), and `target_sha256` of the actual document bytes used by the browser. |
| `gargli-screenshot` (`image/png`) | Required for a reference comparison. Capture the full registered viewport at CSS scale. Use the same rendering environment as the reference. |
| `gargli-elements` (`application/json`, optional) | The checker may supply `viewport`, `reference_sha256`, `current_sha256` and `elements` measured in both renders. Use the element shape below. Both image digests and the viewport must match the comparison. |

The visual check compares **encoded PNG bytes exactly**. It supports non-interlaced 8-bit RGB/RGBA screenshots up to 2 MiB with the registered dimensions. A different encoding of the same pixels can produce `VISUAL_MISMATCH`. The history records the observed document and screenshot digests. When encoded images differ and the comparison fits the pixel budget, Gargli also records their decoded pixel differences. Missing or malformed attachments, different document bytes, or a different screen, state or viewport yield `UNVERIFIED`. A change to an existing reference requires baseline review. [Playwright guidance on screenshot environments](https://playwright.dev/docs/test-snapshots)

The example exercises a self-contained HTML page and checks the main navigation response. For a page that loads scripts, styles or an API, the trusted checker must also bind these dependencies to the submitted checkout. The main-document digest alone establishes only that document's identity. A separately running deployment with unknown inputs uses `external-service` and yields `UNVERIFIED`.

### Locate a visual failure

On a browser mismatch, inspect the item's `visual_evidence`. The `bbox` encloses every changed RGBA pixel. Coordinates start at the top left of the registered viewport. Up to eight disjoint `patches` locate the tiles with the most changed pixels. Each patch has its own count. The global count includes the whole viewport even when only eight patches fit. An encoding-only mismatch has zero changed pixels, an empty patch list and a null bounding box. The browser computes `diff_sha256` over a full-resolution grayscale PNG mask with changes in white and equal pixels in black.

For an existing `cases-json` grader, add an optional `visual` object to its reported case. The following fields describe that same case in the current checker invocation.

| Field | Value |
| --- | --- |
| `viewport` | Integer CSS pixel `width` and `height`, each 1–4096. Capture at one image pixel per CSS pixel. |
| `reference_sha256`, `current_sha256`, `diff_sha256` | Lowercase SHA-256 digests of the grader's original reference, candidate and difference images. |
| `changed_pixels`, `bbox`, `patches` | Count of changed pixels, their exact bounding rectangle and up to eight disjoint tile rectangles with a `changed_pixels` count each. Use integer `x`, `y`, `width`, `height`. For zero changes use `null` and `[]`. |
| `elements` (optional) | Up to eight unique, observed labels with `reference` and `current` rectangles, in viewport CSS pixels. Fractional DOM coordinates are accepted. Omit ambiguous matches. |
| `threshold` (optional) | The grader may report the `metric`, its numeric `observed` value and its `maximum` in the same unit. The checker still supplies the case verdict. |
| `previews` (optional) | Three full-viewport thumbnails under `reference`, `current`, `diff`. Each entry contains integer `width`, `height` and a base64 PNG `body`. All three share dimensions and viewport proportions. Each PNG must be non-interlaced 8-bit RGB/RGBA, at most 128 × 128 pixels and 12 KiB. |

For example, if the checker measures a heading at `(16, 28, 80, 20)` in the reference and `(16, 34, 80, 20)` in the current render, the returned element offset is `{"x":0,"y":6,"width":0,"height":0}`. Inspect that heading and its surrounding layout in the product source. Screenshot differences alone establish where pixels changed. The CSS cause requires inspecting the implementation.

Gargli labels a built-in comparison `source=browser` and a grader observation `source=checker`. Optional DOM bounds come from the checker in both paths. The grader attests to the relationship between its full images and its thumbnails. Gargli validates the thumbnail PNGs, hashes their bytes and binds the case to the checker's stdout receipt. The payload accepts inline bytes only. Malformed grader geometry produces `visual_evidence_issue=INVALID_VISUAL_EVIDENCE`. A 128 KiB budget per submission covers the encoded thumbnail bodies of failed cases. If a triplet exceeds the remaining budget, `preview_issue=PREVIEW_BUDGET` accompanies the geometry. The registered checks determine acceptance. [Viewing previews in an agent conversation](mcp.md#read-a-repair-response)

### Supply DOM measurements for a layout failure

An operator can enable `"layout_diagnostics": true` on a trusted `cases-json` checker. This gives an existing visual test a way to report where geometry and computed styles differ. The checker continues to grade the screenshot using its registered algorithm. It can report an ordinary visual result even when the DOM comparison is unavailable.

1. Capture the scored case at a reproducible viewport and state. Bind the optional observations to the same case ID, viewport, checker basis, state, reference PNG and current PNG. If diagnostics render a separate page, check that its screenshots match the scored capture before and after measuring. A stale reference, changed screen, font-loading transition or different viewport can otherwise produce plausible measurements for the wrong pixels.
2. Call the optional Chromium helper's `captureLayout(page)` for each page in the same checker process. Pass both captures to `compareLayout(reference, current, context)`. The context contains `case_id`, `state_sha256`, `basis_sha256`, `reference_sha256` and `current_sha256`. It returns a report for comparable captures; a null result leaves that measurement unavailable. Up to 16 matching nodes identify their tag, geometry, ancestry, line count and selected computed CSS properties. The visibility field records viewport intersection. Overlapping elements can obscure a box that intersects the viewport. Treat absent or ambiguous matches as unknown.
3. Emit the helper's `layout` together with its case's `visual` record. Gargli checks the envelope and image identities, applies size limits, and binds the evidence to the checker output receipt. The agent receives observations and possible explanations separately. A narrower flex child or a change in numeric typography is a lead to investigate. Only the registered checker can verify a repair on a new submission. [Playwright helper](../gargli/layout_probe.cjs) · [Repair response](mcp.md#read-a-repair-response)

Gargli limits layout data to 16 KiB per case and 96 KiB per submission. The layout format excludes raw DOM text, selectors and paths. The separate image previews can show visible product data; enable them only for material approved for the active client. A valid visual failure without a layout report is marked `LAYOUT_NOT_REPORTED` when diagnostics are enabled.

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

## Continue repairs while the product improves

A new checklist allows an initial submission plus 12 changed submissions by default. The default patience is two consecutive comparable submissions without a new best. The coverage rule below allows a targeted continuation when a submission reaches that limit. To choose different limits **before registration**, set `"repair": {"max_revisions": 12, "patience": 2}` in the operator config. The supported ranges are 0–64 revisions and 1–16 consecutive non-improvements. The lineage allows up to 256 checker invocations and 256 accepted submission requests. Its cumulative reservation limit defaults to 3,600 checker-seconds. The per-command timeout defaults to 30 seconds (maximum 300). Captured stdout and stderr together are capped at 4 MiB.

A new best must preserve the passing cases of the retained best and improve at least one case or measured failure without a meaningful regression elsewhere. For example, 14/15 can remain actionable across several submissions while the last screen moves closer to its reference. A tie, a trade-off or a return to the previous best spends patience. The full checklist must pass on the **current** snapshot. Missing evidence, a judgment call, a changed baseline or an uncertain invocation ends automatic dispatch. A nonzero suite exit attributed to an observed failed case may also mark a sibling case unverified; that sibling must be observed passing before acceptance.

The version 2 policy can retain a second checkpoint, `coverage_candidate`, for the set of passing cases. For example, a layout repair might add a passing mobile screen while increasing the measured error on a still-failing desktop screen. A mixed submission qualifies when its passing set strictly contains the passing sets of the retained coverage candidate, the best, and the preceding submission. The compared runs must have complete case observations and comparable measurements. If this happens at or beyond the patience limit, `targeted_continuation=true` permits a further repair within the remaining budget. The stagnant count keeps accumulating. The next submission must earn its own continuation, improve the best, or finish. A mixed submission that loses an earlier pass spends the usual patience.

For a `cases-json` checker, add this field **to its operator-selected checker definition**:

```json
"progress_metrics": {"changed_fraction": {"direction": "minimize", "min_delta": 0.001}}
```

Return the matching case row, for example `{"id":"dashboard","status":"FAIL","observed":"2.891% of pixels differ","metrics":{"changed_fraction":0.02891}}`. Here 0.001 is an absolute change of 0.1 percentage points. A checker can select `maximize` for a score where higher is better. Only declared, finite, typed measurements count. A missing previous measurement cannot demonstrate improvement. Browser references supply the built-in `pixel_difference_fraction` for decoded RGB/RGBA pixels, with a 0.001 minimum change. Differing images share an 8,388,608-pixel measurement budget per checker invocation. The encoded PNG equality requirement still determines visual acceptance. A decoded match with unequal PNG bytes therefore reports distance zero and still fails the exact-image check.

Read `result.progress` for the passed and total counts, the previous comparison run, the retained best run, changed items and the number of consecutive submissions without improvement. Gargli keeps private, digest-verified copies of the declared target files for the best and the retained coverage candidate next to the history database. Preserve that directory with the database. To retrieve the best known to a **particular run**, including the last completed best before an interrupted reservation, choose a new directory outside the project:

```sh
gargli --config /path/to/gargli.json recover-best RUN_ID /path/to/new-best-directory
gargli --config /path/to/gargli.json recover-best --candidate coverage RUN_ID /path/to/new-coverage-directory
```

Recovery checks the snapshot digest before and after copying, includes declared target files and their ordinary permission bits, and never overwrites the live target. It does not reconstruct dependencies outside the target inventory. An incomplete copy is reported at the requested destination. A checkpoint failure during submission stops the loop and preserves the checker observations. The coverage command requires a saved candidate for the selected run. Snapshots shared by both checkpoints use the same stored files. Each distinct retained target can use up to the 256 MiB inventory limit. A submission that returns to a previously inspected failing snapshot stops with `PREVIOUS_SNAPSHOT`. The response includes the original receipt and the latest run ID for recovery.

Reopening an existing checklist preserves its digest and reviewed policy. Older contracts retain their recorded policy. Use `revise` for reviewed changes to the criteria. To continue a stopped version 2 repair with its measured history, use the [reviewed resume procedure](#resume-a-measured-mixed-repair). Already consumed attempts and lineage caps carry forward. [Design rationale and sources (Korean)](progress-aware-repair.ko.md)

CLI exit codes are 0 for a successful operation or current pass, 1 for a non-passing decision or snapshot issue, and 2 for invalid input or a rejected operation. All decisions apply only to the registered scope and observed inputs.

## Manage the task's reserved checker time

Inspect the registered task using the same configuration and history database as its MCP server. If the server uses a separate history file, pass `--state /path/to/history.db` before the subcommand. Each admitted submission reserves the sum of its checker timeouts. Finishing early retains that reservation. `time-budget` shows usage, the current limit and revision, the next plan's cost and any shortfall.

```sh
gargli --config /path/to/gargli.json time-budget
```

For example, a task with 3,540 seconds used and a 1,590-second next plan needs an absolute limit of at least 5,130 seconds. After reviewing the task and contract, an operator can authorize that limit with the local CLI:

```sh
gargli --config /path/to/gargli.json set-time-budget \
  --contract "$CONTRACT" --expect-limit 3600 --expect-used 3540 --expect-revision 0 \
  --limit 5130 --change-id review-window-01 --reason "Approved one full verification of the revised requirements"
```

Use the contract and numbers returned by the inspection. The write compares them in the same database transaction as the amendment. A stale value requires a fresh inspection. Repeating the exact change ID and inputs returns the original receipt. A conflicting reuse is rejected. The local audit records the reason, prior usage and limit, new limit and revision. Each task retains its own usage across checklist revisions. An amendment does not submit a run or change the separate call and submission limits.

Reading earlier histories uses the existing schema. The first successful amendment upgrades that database transactionally. Point all clients that share it to a compatible runtime before amending it. Preserve the database and its checkpoints together.

## Resume a measured mixed repair

New checklists use repair policy version 3. The strict best still has to protect passing cases and improve an observed result without a material regression. A candidate can earn another repair when an older regression remains, all protected passes survive, and it demonstrates a new, material gain against both the previous submission and the retained progress for that coverage. A fresh regression, a return to prior measurements or missing evidence earns no credit. The registered metric deltas and acceptance thresholds are unchanged. Every admitted run still consumes one attempt and its checker reservations.

An operator can review a version 2 task whose last finished run stopped at `NO_PROGRESS`. Use the exact contract, run and target digest from that receipt. Preview reads the existing history and replays its observed results under version 3. It issues a successor digest only for an eligible continuation with remaining resources.

```sh
gargli --config "$CONFIG" resume-progress --contract "$OLD" --run-id "$RUN" \
  --snapshot "$SNAPSHOT" --reason "Review measured progress on the retained target"
```

To proceed, repeat the arguments and append `--apply "$SUCCESSOR"`, using the exact `contract` from the preview. This records the reviewed policy and ancestry. Prior run receipts retain their original verdicts, stops and contract IDs. Existing attempts, reservations, request IDs and recoverable checkpoints carry forward.

For an isolated copy, copy the target, operator configuration, consistent SQLite history and corresponding checkpoint store together. Use the copy's configuration for `--config`, and supply `--source-config /original/operator/gargli.json` on both calls. The configuration and registered inputs must match the original, except for the reviewed root and byte-identical checker entrypoints in the same relative layout. Preserve the checker's own dependencies, working environment and execution restrictions, including any separately pinned checker runtime. Configure the MCP and Stop hook to use the reviewed Core runtime and copied project. Update the hook's contract pin to the returned successor.

Before the first repair, `gargli_status({})` returns `repair_resume` and guidance for the measured starting snapshot. The agent edits that target before submitting. Under the successor contract a previously measured source snapshot cannot consume another attempt. An amendment does not certify the starting target or grant a new budget.

## Compare a CMS content area

Supply the original design brief once in the trusted project configuration. Gargli compares the retained content in Chromium on each submission and returns scoped visual feedback to the active agent. [Set up the design comparison](design-scope.md)

## Reopen a stopped visual repair with new feedback

An operator can review a finished version 3 design repair that stopped at `NO_PROGRESS` before the new diagnostic was available. The target, contract and protected passes must still match the stored result. Preview the measured evidence and the remaining reservations:

```sh
gargli --config "$CONFIG" resume-feedback --contract "$CONTRACT" --run-id "$RUN" \
  --snapshot "$SNAPSHOT" --reason "Review the newly available visual evidence"
```

Repeat the exact command with `--apply "$REVIEW_SHA256"` from the preview. The grant is available once per contract. Read the original run with `gargli_status` to receive the repair guidance, then submit a changed target through the usual MCP flow. The prior stop remains in the historical receipt. A new run must earn further repairs under the same progress policy. Earlier passes, spent reservations, remaining attempts and acceptance thresholds carry forward.
