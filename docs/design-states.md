# Verify all required states under one checklist ID

A requirement such as `FORM-01` may cover a form at rest and its confirmation dialog during keyboard use. Register both observations under `FORM-01` to count the requirement once. The report retains each state's result so an agent can identify the missing observation or the specific difference to repair.

If a state has its own frozen HTML file, its parent can also own the mandatory whole-page comparison. If the full checklist exceeds one checker's time limit, split the observations across bounded calls in the same submission. [Whole-page ownership](design-surface-ownership.md) · [State batches and reservation](design-state-batches.md)

When a reviewed control has a different accessible name in the product, the manifest can specify both names and the expected keyboard outcome. The screen keeps its original pixel threshold. [Verify specific controls](design-reviewed-controls.md)

## Register the requirement

Add the request, original HTML, manifest and collector code to the reviewed baseline. Include the built page and its assets in the target inventory. In the existing operator configuration, select the local collector. The Python executable in this example must have the matching Gargli and [Chromium environment](mcp.md#enable-chromium-design-comparisons) installed.

```json
{
  "design": {
    "request": "brief.txt",
    "manifest": "views.json",
    "state_checker": "form-states"
  },
  "checkers": {
    "form-states": {
      "target_mode": "local-process",
      "format": "cases-json",
      "version": "1",
      "argv": ["/path/to/qa-python", "checks/form_states.py"],
      "timeout_seconds": 120
    }
  }
}
```

The following `views.json` defines one planning requirement. Its `states[].case` references a case ID. The case's `state` names the user-visible condition. The form and its dialog share an owning region even though their selectors differ.

```json
{
  "regions": [{"id": "form", "label": "Order form", "aliases": []}],
  "cases": [
    {
      "id": "initial", "state": "Ready for entry", "region": "form",
      "reference": "reference/form.html", "target": "dist/form.html",
      "reference_selector": "body", "target_selector": "body",
      "viewport": {"width": 1280, "height": 800}, "max_changed_fraction": 0
    },
    {
      "id": "confirm", "state": "Confirmation dialog", "region": "form",
      "reference": "reference/form.html", "target": "dist/form.html",
      "actions": [{"kind": "click", "reference_selector": "#review", "target_selector": "#review"}],
      "reference_selector": "dialog", "target_selector": "dialog",
      "viewport": {"width": 1280, "height": 800}, "max_changed_fraction": 0
    }
  ],
  "requirements": [{
    "id": "FORM-01",
    "states": [
      {"case": "initial", "kind": "screen"},
      {"case": "confirm", "kind": "keyboard", "keys": ["Tab", "Enter"]}
    ]
  }]
}
```

List each required state explicitly. The IDs of the parent and its cases must be distinct. Each case belongs to at most one parent, and state labels within that parent must be distinct. A group may reference only retained, explicitly declared cases from the same region. Each ungrouped case and any automatically required full-page check still counts separately. If a case uses the native [toggle count proof](design-toggle-evidence.md), leave it ungrouped for the built-in checker. The ordinary checklist supplies the functional items. Gargli adds `FORM-01` from the manifest.

## Collect the observations

The trusted collector receives a path in `GARGLI_DESIGN_STATE_REQUEST`. That JSON identifies the registered cases, the staged source directory, entry hashes, baseline, submitted snapshot and invocation. Use a fresh Chromium context for each side and state, the case's viewport, device scale factor 1 and a reviewed synthetic fixture. The capture helper performs the manifest's setup actions, including the click that opens the dialog above.

Implement the project-specific page opener so it serves the corresponding files under the request's `source_root` and ties the **actual loaded entry** and dependencies to that staged build. For `file://` pages, open the registered entry at its exact staged path. Compute `input_sha256` from the entry bytes actually served. Returning a digest copied from the request would establish nothing about the page under observation. Select the scenario and observe its outcome from the real page or fixture. Uniform constants for different outcomes defeat the purpose of a keyboard check.

The following callback takes a freshly loaded page, its verified main-document response and one of the two cases above. The outcome callback reads the example app's live dialog and confirmation field. Substitute the outcome your own requirement describes.

```python
from hashlib import sha256
from gargli.design_states import capture_keyboard, capture_screen, record_state

def capture_form(request, case_id, side, page, response):
    entry_hash = sha256(response.body()).hexdigest()
    args = (request, "FORM-01", case_id, side, page)
    if case_id == "initial":
        return capture_screen(*args, input_sha256=entry_hash)
    if case_id == "confirm":
        return capture_keyboard(
            *args, input_sha256=entry_hash,
            observe=lambda p: {
                "dialog_open": p.locator("dialog[open]").count() == 1,
                "confirmed": p.locator("#confirmed").is_visible()
            }
        )
    raise ValueError("Unregistered form state")

# reference and current each come from capture_form on the corresponding page.
packet_ref = record_state(request, "FORM-01", case_id,
                          reference=reference, current=current)
```

Collect the packet references under their parent and write one JSON report to stdout. A successful collection uses `"status": "OBSERVED"`. Core calculates the verdict. For a child the collector could not observe, omit its packet reference and preserve the packets that were collected. A nonzero checker exit leaves the whole invocation unverified. See the [self-contained Chromium screen collector](../examples/design-states/collect_screens.py) for request loading, per-side contexts, source verification and report output.

```python
print(json.dumps({"cases": [
    {"id": "FORM-01", "status": "OBSERVED", "states": collected_packet_refs}
]}))
```

| Kind | Required observation |
| --- | --- |
| `screen` | `capture_screen` measures the registered selectors, viewport, pixels, geometry and controls on each side. |
| `keyboard` | `capture_keyboard` measures the screen, sends the registered keys and records focus and the outcome before and after each key. It compares the final screen as well. A reference trace must exercise a change. Omit `keys` for a single Tab, or list up to 32 keys from Tab, Shift+Tab, Enter, Space, Escape, the four arrow keys, Home, End, PageUp and PageDown. |
| `a4` | Pass the original bytes produced by the print flow on each side to `pdf_observation(request, parent_id, case_id, side, raw_pdf, input_sha256=entry_hash)`, then call `record_state`. Core uses native Poppler `pdfinfo` and `pdftoppm` from the operator's PATH to check paper dimensions and compare every page at 96 dpi. Each side supports up to 12 MiB and 32 pages. Supply a separate screen observation for the print toolbar when it is in scope. |

For marginal screen differences, the stability check can use an independent reference and current pair from fresh contexts. Pass both observations as `repeat_reference` and `repeat_current` in the same `record_state` call. When the scorer needs an independent repeat and the collector has none, the state remains unverified.

The collector is operator-reviewed code running with its local account's permissions. For a loopback service, the collector must establish the registered build and fixture that served each side, restrict page traffic to approved sources, and use the project's normal authentication and TLS checks. Keep secrets out of stdout, snapshots and manifests. The per-invocation nonce, source and packet hashes let Core reject evidence from another submission. They do not authenticate a service or constrain the collector's operating-system permissions. A deployment with grouped states uses a component set to attribute the live responses for each child. Existing single-service bindings remain available for ungrouped design cases. [Verify required states on a deployed service](design-deployed-states.md) · [Verify ungrouped design cases](design-scope.md#check-the-same-design-on-a-deployment)

## Interpret a parent result

| Required states | Parent verdict | What to inspect |
| --- | --- | --- |
| Both observed and match | `PASS` | Per-state evidence and the registered tolerances. |
| Both observed, one or both differ | `FAIL` | The affected state's measurements or keyboard/print differences. Passing functional checks cannot clear this failure. |
| A state has missing, stale or ambiguous evidence | `UNVERIFIED` | Restore its observation. If a sibling has a measured failure, the state details retain it for repair. |

## Migrate a local 0.10 contract

Keep the existing task, database, functional checklist, reference files and thresholds. In the successor manifest, give each formerly separate state a unique case ID and state label, and reference those cases from the requirement. Select the reviewed local collector. For example, `design:initial` and `design:confirm` become two states of `FORM-01`. The earlier run IDs keep their original results and denominator.

Use the updated runtime and the existing project configuration. Record the previous contract digest from `snapshot` before editing those files. After reviewing the changes, revise the contract and inspect the new inventory and budget.

```sh
gargli --config gargli.json revise checklist.json --previous "$previous_contract" \
  --reason "Group the initial form and confirmation observations under FORM-01"
gargli --config gargli.json snapshot
gargli --config gargli.json preflight
```

For a new task, use `register checklist.json` in place of `revise`. If the project uses a custom history file, pass the same `--state` path before every subcommand. Verify that registration lists `FORM-01` once, that both children are frozen under it, and that preflight covers the intended item count and reservation. Preflight records no run, invokes no checker and consumes no submission budget.
