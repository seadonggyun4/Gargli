# Keep whole-page evidence under its owning requirement

A reviewed design can include a separate HTML file for a state that the product reaches on the same route. For example, the reference file might open with a dialog already visible. Comparing just the dialog misses changes to the surrounding page. Gargli automatically requires a whole-surface comparison when the registered cases do not cover that surface.

Use `surface_ownership` in the operator’s design manifest to assign that additional observation to an existing required state. The checklist counts its parent once. The collector must still capture the focal region and the full surface separately.

## Register an assignment

Suppose the existing `FORM` requirement includes the `opened` case with selectors `dialog` and a 1280×800 viewport. That case uses `ref/selected.html` and `app/index.html`, with no registered actions. Hash the actual approved reference file, for example with `shasum -a 256 ref/selected.html`. Replace the placeholder with the resulting 64 lowercase hexadecimal characters.

```json
{
  "surface_ownership": [
    {
      "parent": "FORM",
      "state": "opened",
      "reference": "ref/selected.html",
      "reference_sha256": "<SHA-256 of the approved reference HTML>",
      "target": "app/index.html",
      "viewport": {"width": 1280, "height": 800},
      "reference_selector": "body",
      "target_selector": "body",
      "actions": []
    }
  ]
}
```

`state` is the ID of the declared case. Use the exact ordered actions on both sides when that sequence generated the supplemental surface. Registration matches a single automatic observation by region, reference, target, viewport, actions and both surface selectors. A changed reference, a duplicate claim, a selector for a smaller region or a different transition invalidates the assignment. The operator must review the new source before registering a revision. Other automatic surfaces retain their own mandatory rows.

## Collect and interpret the result

Read the compiled `requirements[].states` from the collector request. Each supplemental entry has the generated `case` ID, `kind: "screen"` and `surface_for` set to its owning case. Open the reviewed state on each side and produce a fresh full-surface receipt using the registered case and viewport. The capture checks that the owning selector resolves to a visible element inside the measured surface. The original screenshot dimensions, control ordering, geometry, exclusions and pixel allowances still apply. A private content region that the existing automatic comparison does not select cannot be substituted for the full page.

A passing dialog with different pixels outside it yields a failed parent. A missing supplemental receipt leaves the parent unverified, and an ambiguous or hidden state cannot provide verified full-surface evidence. With `state_batches`, include the declared owning case in its batch. Gargli schedules its assigned supplemental observation in that batch as well. For a deployed comparison, freeze component routes for the generated observation too and supply fresh, attributable responses for its capture.

[Register and collect required states](design-states.md) · [Split a state collector into reviewed batches](design-state-batches.md) · [Verify deployed states](design-deployed-states.md)
