# Verify required states on a deployed service

A single requirement can cover a screen, a keyboard workflow and an A4 printout on a deployed application. Keep the same parent and child IDs, original HTML, CMS exclusions, viewport and tolerances used in local QA. The deployment checker opens the actual service and supplies evidence for every registered child. The parent counts once. [Register required states](design-states.md)

Existing functional checklist items can also use evidence from independently deployed CMS, frontend and API services. [Verify a business outcome across deployed services](business-components.md)

## Bind the deployment

Select `design.external_checker` in the deployment configuration. Point it at an operator-reviewed `cases-json` checker with `target_mode: "external-service"`. Supply a `service_binding` with an environment, a probe timeout and a `component_set`. Keep the checker, its receipt verifier, route mappings and synthetic scenario under operator control.

| Component-set field | Value to register |
| --- | --- |
| `target_snapshot` | The exact submitted target inventory. At least one component must have that build snapshot. |
| `members` | A named entry for each service, with its own service name, environment, immutable deployment and build snapshot. A Compose member also carries its deployment kind and running instance digest. |
| `routes` | For each material response, its exact origin, pathname, resource type and owning member. Different origins and different component snapshots are supported. |
| `required_routes` | For **each child case ID**, the actual document route and all routes required to establish that state. Include a route for the member bound to the submitted inventory. |
| `required_requests` (optional) | For a child that shares a route with another scenario, pin the exact approved query or request body using an independently derived request fingerprint. |

For example, a CMS may return a document, an asset server the stylesheet, and a reviewed API the selected record. Each is a separate member. The collector must verify the CMS document, CSS and API response actually used by the browser. A container tag, an asset hash on disk or a successful login supplies only part of this evidence. For registry-free Compose, bind the image config, layers and platform at build time and observe the running instance. [Build and observe Compose](compose.md)

The following fragment illustrates the route map inside `component_set` for two required states. Replace the sample origins and paths with routes from the reviewed deployment and register its members and target snapshot.

```json
{
  "routes": {
    "form": {"origin":"https://cms.example.invalid","path":"/forms","resource_types":["document"],"member":"cms"},
    "print": {"origin":"https://cms.example.invalid","path":"/forms/print","resource_types":["document"],"member":"cms"},
    "style": {"origin":"https://assets.example.invalid","path":"/app.css","resource_types":["stylesheet"],"member":"front"},
    "record": {"origin":"https://api.example.invalid","path":"/records/fixture","resource_types":["fetch"],"member":"api"}
  },
  "required_routes": {
    "form-keyboard": ["form", "style", "record"],
    "print-sheet": ["print", "style", "record"]
  }
}
```

A pathname can serve more than one role, record or workflow. In `open_state`, verify the actual synthetic account, selected record and expected business state from trusted evidence before measuring. Freeze these checks with the collector. Distinct form state cannot be established solely by reusing a successful page or assigning it a second case ID.

For a shared route, use the reviewed synthetic fixture to compute fingerprints from the HTTP method, complete URL including its query, and exact encoded request bytes. Freeze them in the operator binding. For example, if the keyboard state must load the reviewed notice and applicant below, add this entry to `required_requests`. The route name must appear in that child's `required_routes`.

```python
from gargli.design_state_service import request_fingerprint

expected = request_fingerprint("POST", "https://api.example.invalid/records/fixture?notice=summer",
                               b'{"applicant":"synthetic-7"}')
component_set["required_requests"] = {"form-keyboard": {"record": [expected]}}
```

Inspect the actual authorized role, notice, operation and rendered outcome independently in the collector. Deriving the expected fingerprint from observed traffic would also accept the wrong notice.

## Collect in an authenticated Chromium context

1. In the checker's identity phase (`GARGLI_SERVICE_PHASE=identity`), obtain each member's current identity independently. Return `{"component_identities": {...}}` from those observations. Gargli probes before and after the checker. An already mismatched pre-probe blocks the browser run.
2. In the measurement phase, read the request file named in `GARGLI_DESIGN_STATE_REQUEST`. Capture the reference from its staged input and use the exact child case. The local state helpers apply the frozen selectors and actions. [Reference, keyboard and PDF helpers](design-states.md)
3. Open a fresh Chromium page with the registered viewport, device scale factor 1, reduced motion, light color scheme and UTC time zone. Use an authorized test account and isolated records. Have `open_state(page, case)` navigate to the real workflow, wait for its business data and return the actual document response. For an A4 workflow that opens a separate print window, click the real print control, wait with Playwright's `expect_popup()`, and return that popup. Register the opener and print document routes and the assets and business responses used by both pages.
4. Implement `verify_response(response)` with the deployment's authenticated receipt or trusted request-correlation mechanism. Check the actual request and response, its status, body hash, issuing member and a transaction-unique receipt. Return `service_identity`, `body_sha256` and `receipt_sha256`. Read the response bytes measured by Chromium. Keep keys, cookies, raw records and credentials in the trusted checker environment.
5. Use the deployment capture helper and the existing state packet writer. A keyboard case requires an observer returning a measured business outcome as the registered keys execute. An A4 case produces PDF bytes from the live page. Gargli checks physical page sizes and rasterizes every page with Poppler. [Example deployment collector and actual browser tests](../tests/test_deployed_state_flow.py)

```python
from gargli.design_state_service import capture_target
from gargli.design_states import record_state

current = capture_target(
    request, parent_id, case_id, page,
    open_state=open_reviewed_state,
    verify_response=verify_component_response,
    observe=read_keyboard_outcome if kind == "keyboard" else None,
)
proof = record_state(request, parent_id, case_id, reference=reference, current=current)
```

Group the returned proofs under each parent using `{"id": parent_id, "status": "OBSERVED", "states": proofs}` inside the normal `cases` result. This preserves the same design denominator locally and on the deployment.

## Check HTTP capture compatibility

Use a fresh context with service workers blocked. Each material document, script, stylesheet, font, image, media or API response must complete directly over HTTP(S) with a 2xx status, a Chromium-observed server address and a transaction-specific component receipt. Redirect chains, service-worker responses and cached responses without direct network provenance leave the affected state unverified. A missing required route or an uncorrelated CMS, asset or API response has the same result even when the screenshots match.

Each response must include a decimal `Content-Length` equal to the number of bytes Chromium supplies, with `Content-Encoding` absent or `identity`. The checker accepts up to 8 MiB per response, 64 material responses and 64 MiB of response bodies per state. A gzip or Brotli response, a response without a usable length, an unfinished request or a digest mismatch leaves that state unverified. Check the actual responses from the deployment, proxy and asset service when preparing the collector. Other parents with complete evidence retain their results.

## Read the verdict

| Evidence | Result |
| --- | --- |
| All required states and their deployed responses match | Parent passes. |
| Complete attributable observations show a pixel, layout, keyboard or print discrepancy | The affected state fails, with its measured difference. |
| A child, material response, required route or authenticated receipt is missing | The affected state and its parent remain unverified. Other fully observed parents keep their results. |
| A submitted packet belongs to another state, snapshot or invocation | It cannot establish the claimed state. |
| A required deployment or running instance changes between the two probes | The affected observations lose deployment attribution. |

Use the normal registration, preflight, submit and result lookup for the deployment project. Preflight inspects configuration and the reservation without visiting the service. Keep the local result and its deployment counterpart as separate runs. The official deployment run supplies the evidence for actual CMS login, menu navigation and live workflow results. [MCP workflow](mcp.md)
