# Verify a reviewed control with two accessible names

A prototype might expose the button name `▶ Next`, while a product renders the same visible text and gives the button the accessible name `Next`. An operator can record both exact names and the expected interaction for this control in a required screen state. The names, appearance and behavior of all other controls continue to be compared under the original rules.

## Pin the two expectations

Use a reviewed design manifest with an explicit screen case under a requirement. Hash the full approved reference HTML bytes, for example with `shasum -a 256 reference/form.html`. Add the following top-level array to the manifest. Replace the example IDs, selectors, source digest and outcome with the values supported by your specification.

```json
{
  "control_contracts": [{
    "id": "advance",
    "parent": "FORM",
    "case": "opened",
    "reference_sha256": "<SHA-256 of reference/form.html>",
    "reference": {
      "selector": "#advance", "position": 1, "role": "button",
      "name": "▶ Next", "visible_text": "▶ Next", "kind": "activate", "key": "Enter",
      "outcome": {"selector": "#current-step", "before": "Stage one", "after": "Stage two"}
    },
    "target": {
      "selector": "#next", "position": 1, "role": "button",
      "name": "Next", "visible_text": "▶ Next", "kind": "activate", "key": "Enter",
      "outcome": {"selector": "#current-step", "before": "Stage one", "after": "Stage two"}
    }
  }]
}
```

`parent` and `case` select one registered requirement and one of its declared screen states. Each side has its own selector, Chromium-computed name and exact visible text. The position is the one-based slot among visible controls in the measured region. For a static reference marker, use the number of preceding visible controls plus one. Core also compares the bounds of the reviewed pair using the case’s original geometry tolerance. Up to eight reviewed controls can belong to one case. Give each its own ID and selectors. A product widget occupies one reviewed slot. Consecutive static reference markers can share a position because the same number of controls precedes them. List those markers in original DOM order, with distinct, increasing target button positions. For example, after five existing controls two static markers can both have reference position 6 and their corresponding product buttons can occupy positions 6 and 7. The collector must observe distinct source nodes that do not contain one another and verify each product button's own interaction.

| Reference → target | What to review |
| --- | --- |
| `activate` → `activate` | Both buttons must be at the reviewed position, reachable by keyboard and activated by the reviewed Enter or Space key. Each side must show its declared outcome before and after the key. |
| `disabled` → `disabled` | Declare `role: "button"` with each exact name. Both buttons must be disabled. Omit `key` and `outcome`. |
| `static` → `activate` | Declare the nonfocusable reference text with `role: "static"`, `name: ""`, its visible text and position. The product button must also establish the reviewed keyboard interaction and outcome. |

A string outcome is the exact visible element text. Use `null` when the reviewed element is absent or hidden in that state. The before and after values must differ. Select a business result that distinguishes the intended destination, for example a record identifier after advancing, instead of an unrelated success message. The measurement must stay in the same document. A navigation, a new window or a download invalidates this keyboard observation. A database write or a pointer-only action needs its own observable functional check. This contract measures a keyboard-driven transition within one document.

For a source button immediately following two static markers, or a control whose effect must be verified through a score or a saved record, see [ordered source markers and business effects](reviewed-workflow-controls.md).

## Collect and interpret the result

Use the grouped state collector's `capture_screen` on both sides. The reviewed contract travels with the frozen case. If one side has several active controls, supply the supported `reset_state(page)` callback to restore the original fixture in the same document between independent actions, for example with its Escape or Close operation. Match the original focus, scroll, controls and pixels. A reload starts a different document and invalidates the observation.

Keep the original pixel thresholds and functional items. At zero pixel difference a wrong accessible name, disabled state, position, keyboard behavior or business outcome can still fail the state. A change outside the reviewed control can also fail the required screen. Missing trusted observations cannot satisfy its evidence requirement. A new reference file requires review of its digest.

For a deployed screen, pass the live page through `capture_target`. If activation loads a record from a service, include that route in the state's required routes and verify the response against the expected deployment and instance. The reference can open its example record locally. [Attribute deployed state observations](design-deployed-states.md)

For a preview opened by the product, have `open_state` click the actual preview control and return the popup from Playwright's `expect_popup()`. List the opener's document route first and the preview's document route second in the child's `required_routes`. Give each a distinct route with `resource_types: ["document"]` and an independently attributable response. The reviewed button's keyboard operation then runs inside the preview. An A4 page count or a matching preview image alone cannot establish that the button opened the intended record.

[Register required screen states](design-states.md) · [Compare accessible controls](design-scope.md#compare-accessible-controls)

## Follow a reviewed control to a roster or printed file

An operator can give an active control a typed outcome inside its existing grouped screen state. Freeze each side's actual accessible name, role, ordinal, visible label and activation key. The original pixel and geometry limits still apply to the whole starting screen. Keep the print preview and the destination workflow under the requirement that owns them.

**Navigation.** Set `outcome.kind` to `navigation` and specify `mode` (`document` or `spa`), an exact relative or site-root `url` including the reviewed query and fragment, a `jurisdiction` selector and expected text, and a `records` selector with the ordered expected identifiers. The reference may use a static document while the target uses a different CMS URL. Bind each to its own independently reviewed destination. Native capture observes activation at the selected control, the actual navigation, and the rendered jurisdiction and record order. One outgoing navigation runs last in a child. Restore its original screen between independent preceding actions.

On a deployment, declare `component_set.navigation[child]` as well. For example:

```json
{
  "control": "go-to-roster",
  "source_documents": ["preview"],
  "arrivals": {"roster-page": ["<ordered-list document request SHA-256>"],
               "records": ["<scoped SIS request SHA-256>"]}
}
```

For an opener and popup, list their two source document routes in that order. Include the arrival fingerprints in the child's `required_requests`. A full navigation requires a new document. An SPA keeps its source document and must obtain a new attributable business response after activation. Core preserves the original screen's receipts and checks the responses produced during the action. An already loaded list cannot certify a fresh lookup. [Chromium deployment examples and negative controls](../tests/test_deployed_navigation_flow.py)

**Print jobs.** Set `outcome` on each side to, for example, `{"kind":"print_job","identity_label":"Registration ID","expected_ids":["A-01","A-02","A-03"]}`. The order is the expected order of physical A4 pages. Supply the operator's trusted virtual-save backend to the grouped screen collector. It must arm a new job for the actual preview document, observe the real native Save as PDF operation initiated by the selected control, and return the original file it saved. For a deployed preview, its save receipt must also identify the actual source-document response. The checker needs Poppler's `pdfinfo`, `pdftotext` and `pdftoppm`. Core checks the file hash, page sizes, ordered page identifiers and rendered page differences on both sides. An incorrect recipient or order can fail even when the page count is correct. A missing, stale or unattributable job leaves the state unverified. Register the existing separate A4 layout state when it is also a planning requirement.

## Compare a form with different approved controls

A settings dialog can show the same visible design while its product uses a named numeric input, a combobox, or separate toggle and remove buttons. To review those differences, an operator can pin a `form_contracts` entry to the existing screen requirement. Register the reference file SHA-256 and the exact parent and case. Record the expected controls and interaction steps separately for the reference and target.

| What to record | What the checker observes |
| --- | --- |
| Each reviewed slot | Selector, one-based position, role, computed accessible name, visible text, placeholder, initial value, disabled and pressed states, and its enclosing control when applicable |
| Keyboard access | Actual Tab traversal, including whether each reviewed control can receive focus |
| An edit or action | A real key, click or text input and the registered DOM values before and after it, such as the ordered item identifiers or selection status |
| Cancel or restore | A separate step that reaches the registered prior values or ordered rows |
| Surrounding screen | The original pixel and geometry limits, and the controls outside the reviewed slots |

For example, a number field can be a textbox in the draft and a spinbutton in the product. Record those roles separately, check the exact initial value on each side, then verify the visible effect of a keyboard edit. A separate product button can correspond to a remove link nested inside a reference toggle. Pin the two control relationships and demonstrate that removing one item changes only the intended ordered list. A functioning pointer path in the reference and keyboard operation in the product can be recorded independently.

The form keeps its existing screen ID. The screen must satisfy its pixel comparison and all required form observations. An observed wrong role, key outcome or row is a failure. Missing trusted evidence leaves the screen unverified. [Runnable registration and repair through MCP](../tests/test_form_contract_flow.py)

### Verify a destination with a closed roster selector

An approved destination may present its ordered roster in a native single-select control. Use the select itself as the selector and specify its options in order:

```json
{
  "kind": "select-options",
  "selector": "#roster",
  "options": [
    {"label": "Record 002", "value": "002", "disabled": false, "hidden": false},
    {"label": "Record 005", "value": "005", "disabled": false, "hidden": false}
  ]
}
```

Use this object for `outcome.records` in the navigation contract. Each side can have independently reviewed labels and values. The checker verifies the actual select's visibility, operability and options after activation, then compares its order and state. The destination URL, jurisdiction and deployed-response requirements still apply. Other list types use their ordinary visible rows. [Print document identity formats](print-identities.md)


### Print job pixel policy

A screen state's `max_changed_fraction` applies to its preview. For a reviewed control that activates a print job on both sides, set `pdf_max_changed_fraction` on the **control entry** alongside `id`, `parent`, `case`, `reference` and `target`. The value applies to each rendered page of the actual print job. New print controls default to `0` when the field is omitted. The operator can explicitly select a finite fraction from 0 through 0.1. Screen and PDF limits are inclusive.

For example, to allow up to 10% of the preview pixels to differ and require an exact printed page, set `"max_changed_fraction": 0.10` on the preview case and `"pdf_max_changed_fraction": 0` on each print control for that state. For each measured screen, `threshold.observed` reports the raw changed fraction and `strict_pixels` reports changed pixels (including unmatched area), compared pixels and exact equality. Changing a single pixel of an issued PDF fails the strict page comparison, even when the screen matches perfectly. Page count, record identity and order, jurisdiction, geometry, approved input and required service receipts retain their own checks. Missing original job evidence leaves the affected state unverified.

Already frozen print controls without the new field keep the original preview-derived threshold. Register or review a successor contract to adopt the new rule; previously recorded verdicts retain their original criteria. Separate A4 layout states continue using the criteria of their own case.
