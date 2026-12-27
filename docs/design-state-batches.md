# Split a required-state design review across bounded checker calls

Use `state_batches` when one reviewed checker cannot observe every required state within its per-process timeout. Register the partition in the same operator-owned design manifest as the requirements. One submission reserves the complete plan, receives one run ID and reports each original requirement once.

For a form with required states `closed`, `keyboard-open` and `print-preview`, and a separate settings requirement, this manifest fragment creates three ordered calls.

```json
{
  "state_batches": [
    {"id":"form-screen","cases":["closed","keyboard-open"],"timeout_seconds":90},
    {"id":"form-print","cases":["print-preview"],"timeout_seconds":120},
    {"id":"settings","parents":["SETTINGS"],"timeout_seconds":80}
  ]
}
```

Each batch selects either the complete contents of named parents or individual retained case IDs. Batch IDs are unique. Every retained case must belong to an explicit design requirement. All required states must be selected exactly once. A [generated whole-page comparison](design-surface-ownership.md) follows its source state into the same batch. Select the source state or its parent. Registration reports missing or overlapping states before a run can reserve any budget.

The optional timeout defaults to the selected checker’s `timeout_seconds` (30 seconds when omitted). Each batch timeout must be positive and within both the checker’s configured limit and 300 seconds. Define a partition that fits the time required for independent reference and target observation, keyboard input and print capture. A project can use the same manifest for local checks and deployed checks. An existing manifest without `state_batches` continues using its original dispatch.

## Reservation and submission

| Selected checker | Calls in the example | Reserved time |
|---|---:|---:|
| Local state checker | 3 | 290 seconds |
| Deployed state checker, 5-second identity probe | 9 | 320 seconds |

Each deployed batch reserves its own before and after identity probes. Separate functional checkers add their usual reservations. Preflight and `gargli_status` use the same calculation as submission. A budget shortfall is reported before running the checker. A timeout or a later input change does not release a portion of the reservation or start another request.

1. Review and register the manifest using the existing operator registration or revision procedure.
2. Run `gargli --config operator/gargli.json preflight` and inspect the required calls and seconds. The registered design scope includes the ordered, expanded case lists and exact timeouts. Check that both the call and time budgets cover the full submission.
3. Use the current contract and target snapshot with one `gargli_submit` request. Inspect the returned run with `gargli_status`. Per-batch receipts are under the design checker’s `receipts.<checker>.batches` array.

The checker reads `GARGLI_DESIGN_STATE_REQUEST` on each invocation. Its `requirements` and `cases` contain the states selected for that call. It must observe those states and return their parent receipts. The projected source paths for reviewed route aliases stay available even if the destination state has a different batch. Each receipt is bound to the run, contract, submitted snapshot, ordered partition digest, batch ID and one fresh challenge. Keep collectors stateless between invocations. For deployed checks, each actual response requires independent attribution in its own batch.

## Reading partial results

A parent passes only after all its frozen states match. A measured mismatch with complete evidence fails the parent. A missing or unverified state leaves the parent unverified and preserves measured differences for its other states. Reusing an external transaction receipt for two observations invalidates both observations, including reuse across batch boundaries. A timeout or unknown outcome stops further batches. A source, checker or contract change stops the old submission under the existing freshness rules. Results from earlier runs cannot fill the remaining states.

For the observation and deployment formats, see [required states](design-states.md) and [deployed states](design-deployed-states.md).
