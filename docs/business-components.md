# Verify a business outcome across deployed services

One existing checklist item can depend on three independently deployed services. For example, a CMS sends a roster page, a static server sends its frontend module and a business API supplies the records. Gargli counts the roster item once. It checks which deployment served each response before it accepts the observed business result.

## Register the existing items

Use an operator-owned `cases-json` checker with `target_mode: "external-service"`. Set its `service_binding.environment`, `probe_timeout_seconds` and `component_set`. Keep the checker, receipt verifier and independent fixture expectations in the reviewed baseline.

| Field in `component_set` | Operator input |
| --- | --- |
| `purpose` | `"business-cases-v1"` |
| `target_snapshot`, `members` | The submitted inventory digest and the independently observed service, environment, deployment and build snapshot of each member. A Compose member also needs its deployment kind and running instance digest. |
| `routes` | Map each route name to its exact origin, pathname, Chromium resource type and owning member. In the roster example these are the CMS document, frontend asset and API request. |
| `required_routes` | Map each checker case to every material route needed to observe it. Each case needs a document, at least two members, and a member bound to the submitted snapshot. |
| `required_requests` | For every case and required route, freeze the expected HTTP method, full URL including query, and request-body bytes as fingerprints. Each expected transaction must be observed exactly once. |
| `required_items` | By default the checker case ID is also the planning item ID. When existing names differ, provide a complete one-to-one mapping such as `{"roster":"T-ROSTER","menu":"T-MENU"}`. Register those original item IDs against the named checker and cases. |

Build each fingerprint from the reviewed scenario. For example, the roster fixture requires the selected jurisdiction in the query. An observed request for a different jurisdiction cannot establish this case.

```python
from gargli.design_state_service import request_fingerprint

roster_requests = {
    "roster-doc": [request_fingerprint("GET", cms_origin + "/roster")],
    "module": [request_fingerprint("GET", static_origin + "/app.css")],
    "records": [request_fingerprint("GET", sis_origin + "/records?scope=town")],
}
```

## Collect the business result

1. In the checker's `GARGLI_SERVICE_PHASE=identity` phase, independently probe each deployment and return `{"component_identities": members}`. Gargli probes before and after the check. A replacement invalidates the cases that depend on that member. [Compose build and instance evidence](compose.md)
2. In the check phase, read the JSON file at `GARGLI_BUSINESS_REQUEST`. For each selected case, open a fresh blank Chromium page in a dedicated context with service workers blocked. Supply the authorized role and an isolated synthetic record. `open_state(page, case_id)` navigates to the reviewed document and waits for its business data. `observe(page)` returns the measured `status` and a short non-sensitive `observed` result.
3. Implement `verify_response(response, challenge)` using a trusted issuer or request-correlated service log. Authenticate the fresh case challenge, exact HTTP request and response, issuing service, and transaction-specific receipt. Return `challenge`, `service_identity`, `body_sha256` and `receipt_sha256`. Chromium's response bytes must agree with the authenticated digest. Keep credentials, signing keys, raw URLs and business data inside the operator's environment.
4. Call `business_live.capture` and return its row in the checker's `cases` array. Gargli binds the result to the run, contract, snapshot and case. The row exposes the packet digest. The operator's packet contains transaction fingerprints and an observation digest.

```python
from gargli.business_live import capture

row = capture(request, "roster", page, open_state=open_state,
              observe=observe, verify_response=verify_response)
```

During capture, Gargli checks each intercepted material request against the current case's route, resource type and unused HTTP fingerprint before dispatch. An unregistered query, body or method invalidates that case. Use a disposable context, block service workers, close the context after observation and keep the trusted checker on this browser path. Deployments with outbound network restrictions still need their normal network controls. Chromium can issue its own preflight or redirect traffic, and a checker running a separate HTTP client or using CDP is outside this request check.

The collector measures one actual document and direct, successful HTTP(S) material responses. Each needs a bounded `Content-Length` and absent or `identity` content encoding. Redirects, child frames, popups, unauthenticated responses and missing or reused receipts leave the affected case `UNVERIFIED`. A fully attributable wrong roster or action produces `FAIL`. A verified sibling keeps its result. Use the deployment's dedicated paths for login, print popups or single-service API checks. [HTTP capture limits](design-deployed-states.md#check-http-capture-compatibility)

## Check readiness and run the example

After registration, inspect account, fixture and reservation readiness from the operator's local project. Preflight reads local evidence and consumes zero official submissions or reserved seconds. Only an official submission runs the checker against the selected deployment and uses its existing budget. [Preflight and budget](qa.md#inspect-readiness-before-submission)

```sh
gargli --config "$QA_CONFIG" preflight
```

With Gargli's `design` extra and its Chromium installed, run the isolated integration test from the source checkout. It starts three loopback services and exercises registration, submission and result lookup over MCP. Its signing keys and challenge header belong to the disposable fixture. A deployed service needs its own trusted transaction evidence. [Executable checker](../tests/fixtures/business_component_checker.py) · [Complete fixture and configuration](../tests/test_business_component_flow.py)

```sh
python -m unittest discover -s tests -p 'test_business_component_flow.py' -v
```

## Compare roles, fresh sessions and repeated requests

Use `purpose: "business-cases-v2"` when one existing item depends on several observations. Keep its original `required_items` mapping. In the component set, `required_routes` and `required_requests` contain the union of the reviewed routes and distinct request fingerprints for each case. Add `workflows[case]` with ordered `steps` and `comparisons`. Each occurrence of a request belongs to a particular step. This lets a filter reset issue the same GET as the initial view and prove that a new response restored the original ordered rows.

| Step | Session | Observation | Check |
| --- | --- | --- | --- |
| Initial list | Clerk | Read the original document and scoped records | Ordered IDs match the independent fixture |
| Apply filter | Same clerk session and document | Read the filtered records | IDs and counts match the intersection |
| Clear filter | Same clerk session and document | Fetch the original query again | Ordered list equals the initial list |
| Change role | New reviewer session | Open its own document and fetch its records | Authenticated role, jurisdiction and current roster match |

Pin a role and jurisdiction with `business_workflow.actor_fingerprint(role, jurisdiction)`. Each step declares its `id`, `session`, `actor_sha256`, `identity_route`, exact `requests`, observed `fields` and independent `expected` value digests. Use `value_fingerprint` on bounded JSON values, such as an ordered list of registration IDs, a list of card counts, or a notice identifier. A fixed digest for an empty list or zero count is a legitimate expectation. Add relations such as `{"left":["initial","roster"],"op":"same","right":["restore","roster"]}`. Place any session-specific state in the approved synthetic fixture. The checklist, request and result do not need login secrets.

```python
from gargli.business_workflow import capture

row = capture(request, case_id, new_context=new_context, perform=perform,
              observe=observe, verify_response=verify_response)
```

`new_context(session)` supplies a fresh authenticated Chromium context with no pages and service workers blocked. `perform(page, step_id, challenge)` executes the approved action and waits for its actual outcome. `observe(page, step_id)` reads the declared fields from that state. Configure the independent issuer or request-correlated verifier to authenticate the fresh challenge and complete transaction for each step. On the step's `identity_route`, it must also attest the active role/jurisdiction fingerprint and an opaque digest of the actual session. Copying a role from the submitted configuration cannot establish who received a response. A named session retains its document across consecutive steps. New sessions must have distinct, independently observed session identifiers.

An authenticated wrong value or ordering yields `FAIL`. Missing steps, a different principal, an unverified request or replayed evidence leave the item `UNVERIFIED`. The time and call budget applies to the whole checker invocation; registration keeps its original item count. Run the result through the normal `register` or operator-reviewed `revise`, preflight, submit and status path. [Complete runnable workflow and contract](../tests/test_business_workflow_flow.py) · [Trusted checker example](../tests/fixtures/business_workflow_checker.py)

### Freeze the observed business values

For a filtered list, collect the ordered identifiers and displayed total after each action. Include a partial result, an empty result and the restored original list as separate steps. Returning to the original URL requires a new transaction. For pagination, verify each visible page and bind a final ordered list to the independent fixture. The Chromium regression covers zero, 33 and 470 records, including all 32 pages of the 470-record notice and a second read of its last page. [Pagination regression](../tests/test_business_workflow.py)

For workflows that compare publication stages, record the visible state cards, notice deadline, announced count, eligible count, and ordered identifiers as distinct named fields. Derive the expected values for each notice and jurisdiction from the approved fixture. Give each independent login its own session name. The current limits per case are 64 steps, 64 authenticated transactions in total and 16 named fields per step. A field can hold an ordered list of up to 1,024 values. The official case retains one verdict and its original requirement ID.
