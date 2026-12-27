# Verify ordered source controls and business effects

A prototype can show two static document labels followed by a recheck button. If five visible controls precede them, all three have source position 6. A product can put keyboard-operable controls at positions 6, 7 and 8. Declare the two source labels first. On the recheck control contract add `"after_static": ["document-a", "document-b"]` using their IDs for this case. Its source must be the next reviewed button at the same slot. Register the corresponding target positions consecutively. Core checks the observed source DOM order and each product widget. Independently registered siblings keep their original comparison.

Declare the exact selectors, roles, accessible names, visible text and positions for each required state. Source and target have separate expectations. Derive their expected effects from the approved specification and independent fixture data. A static prototype can change the displayed score locally while the product also saves it. Give the product side a response assertion for each required save and fresh read.

## Review keyboard input and its effects

A `workflow` side can describe a button, checkbox or textbox. For example, this synthetic checkbox contract verifies both directions of a five-point change.

```json
{
  "kind": "workflow", "selector": "#training", "position": 10,
  "role": "checkbox", "name": "Training confirmed", "visible_text": "",
  "workflow": {
    "initial": false, "disabled": false,
    "steps": [
      {"kind":"observe","selector":"#score","property":"text","value":"92"},
      {"kind":"press","target":"self","key":"Space"},
      {"kind":"observe","selector":"#training","property":"checked","value":true},
      {"kind":"observe","selector":"#score","property":"text","value":"97"},
      {"kind":"press","target":"self","key":"Space"},
      {"kind":"observe","selector":"#training","property":"checked","value":false},
      {"kind":"observe","selector":"#score","property":"text","value":"92"}
    ]
  }
}
```

| Control | Observations to register |
| --- | --- |
| Recheck | Reach the registered button, press its key, observe the actual request and the reviewed record's result. A named terminal server-sent event can identify a completed check. |
| Memo | Type into the registered textbox, use Tab and Enter on the reviewed save control, match the write and the fresh readback. Check the record ID and memo value on the responses that carry them. |
| Locked memo or checkbox | Register the completed value, `disabled: true`, and a `{"kind":"lock"}` step. Observe keyboard reachability, attempted edit, before/after value and the count of writes. When persistence is required, also register the readback. |

A response step pins the method, full URL, status and SHA-256 of the actual request body (hash the empty byte string for a bodyless request). Its `fields` map names exact JSON pointers and expected scalar values. For a server-sent event, add `sse_event` and match the fields on the single event of that name. Use isolated synthetic records. The reviewed collector handles original response bodies locally, so keep credentials and unrelated personal data out of the fixtures.

## Connect the collector

Supply `workflow_backend(page, *, context, spec)` to the existing grouped `capture_screen` or deployed `capture_target` path. Inside the callback call `control_effects.collect(context, spec, observe)`. The registered adapter implements `observe` against the current page. It reads the initial value, performs the exact physical inputs, observes the focused control, and captures the resulting DOM values and original responses in order. Give each observed event its own ID and each actual response its own receipt. For a captured response object use `control_effects.response_event(response, event_id=..., receipt_sha256=...)`. Missing adapter or incomplete evidence leaves the state unverified. The input and observation records used by the verifier are illustrated in [workflow tests](../tests/test_control_effects.py).

Use the registered same-document reset between independent edits, restoring the fixture data as well as the visible state. A deployed response must also match the authenticated service transaction, including request and response bytes. An observed wrong score, record, save result or completed-state edit fails its parent. Missing or reused observations cannot certify the parent. The existing screen and PDF pixel thresholds remain separate. For submission from an in-app browser, the host evidence requirements still apply. [Host evidence](in-app-host-evidence.md)
