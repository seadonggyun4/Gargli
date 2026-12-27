# Verify the implementation against the requested design

A UI project can register ordinary functional checks and let Gargli add the mandatory visual checks from the original brief. Codex or Claude edits the application. Gargli renders the approved HTML and the submitted local build in Chromium, returns measurable differences and rechecks the same contract after a change.

## Set up a local HTML reference

For an installed Codex plugin or Claude Desktop extension, follow the [browser setup for that client](mcp.md#enable-chromium-design-comparisons). From a Gargli source checkout, install the checker in the Python environment running Gargli and provision its matching browser.

```sh
python -m pip install '.[design]'
python -m playwright install --only-shell chromium
```

In the operator's existing project configuration, add the user's original prompt and the prototype to the baseline. Include the built HTML, CSS, JavaScript and local assets in the target. For example, merge these fields into a configuration that already declares its task, environment, root and functional checkers.

```json
{
  "project_scope": "ui",
  "baseline": ["brief.txt", "template", "checks"],
  "target": ["src", "dist"],
  "design": {
    "request": "brief.txt",
    "reference_root": "template",
    "target_root": "dist"
  }
}
```

Use the unedited user instruction as `brief.txt`. The standard MCP request does not provide independent access to conversation attachments. A project integration must select the permitted original files. After setup the ordinary register, status and submit tools suffice. The operator can declare `project_scope: "api-only"` for a genuinely API-only task; it starts no design browser. If design intent is apparent but its inputs are missing, Gargli reports the missing sources before allowing a new UI completion.

Discovery pairs every HTML file in the selected reference directory with the same relative route in the static build. It adds desktop (1280 × 800) and mobile (390 × 844) observations without asking the agent to list them. It uses explicit shell landmarks and known login page filenames. Use a reviewed manifest for SPA routes, custom shell markup, role-specific screens, different file layouts or interaction states. A declared design scope establishes coverage of those screens and states. Full-page screenshots alone cannot establish the correctness of every workflow or subjective aspect of UX.

## Apply the original prompt

With “시안대로 구현해줘” the entire reference stays in scope. With “CMS에 들어갈 시스템이므로 로그인 페이지·상단 바·우측 메뉴는 구현하지 마, 나머지는 시안대로 구현해줘” those specific shell regions are removed from comparison and repair. An unrelated left navigation or content toolbar remains in scope. Mixed or unresolved instructions return a scope-review diagnostic. Changes to the original brief or design require a reviewed contract revision; previous receipts retain their original scope.

A business requirement and a shell requirement should have distinct cases. For example, split “the left navigation opens the review screen and the top bar shows the officer” into an in-content navigation check and a shell identity check. To bind existing functional checks and adjust reference/target selectors, replace the two root fields in `design` with a project-relative `manifest` in the baseline. Example manifest:

```json
{
  "regions": [
    {"id":"content","label":"신청 본문","aliases":["application content"]},
    {"id":"topbar","label":"상단 바","aliases":["top bar"],"reference_selector":".shell-top","target_selector":"header.site"}
  ],
  "cases": [
    {"id":"application","region":"content","reference":"template/index.html","target":"dist/index.html",
     "reference_selector":"main","target_selector":"main","viewport":{"width":1280,"height":800}},
    {"id":"header","region":"topbar","reference":"template/index.html","target":"dist/index.html",
     "reference_selector":".shell-top","target_selector":"header.site","viewport":{"width":1280,"height":800}}
  ],
  "bindings": [{"checker":"shell","case":"current officer","region":"topbar"}]
}
```

Map every HTML route in the selected prototype and include each required role, viewport and state. Core adds a full-page observation when a manifest lists only selected components, including a main landmark. A missing route mapping blocks registration and names the missing page. States can use `actions` such as `{"kind":"click","reference_selector":"#open","target_selector":"#open"}` before measuring the resulting screen. The four supported actions are click, fill, focus and hover. Keep the reference and target selectors separate when markup differs. A region declared absent in a reviewed manifest can record an exclusion without claiming another existing region. The comparison operates locally; it loads assets from the corresponding declared inventory. External assets, unobservable reference states and missing observations prevent overall success.

Use separate trusted commands when only some regions of a functional suite are in scope. A local `cases-json` checker can instead declare `"case_selection":"requested-v1"`, read the JSON string array in `GARGLI_CASE_IDS`, execute only those cases, and report exactly their IDs. A checker that runs its entire suite and filters its output cannot satisfy this execution contract.

If one planning requirement covers several mandatory states, register its ID once and list each state in the operator manifest. A trusted local checker can supply screen, keyboard and A4 observations for that requirement. [Register and observe a multi-state design requirement](design-states.md)

### Register a content surface inside a host page

A host header or sidebar can set the application's available width. To compare business content in that layout, register the existing content container on each side and identify the host elements that must stay in place. For example, if the user's original brief says “Exclude the site header and side navigation”, the following complete `design.json` records one desktop page.

```json
{
  "regions": [
    {"id": "content", "label": "Application content", "aliases": []},
    {"id": "site-header", "label": "Site header", "aliases": [],
     "reference_selector": "body > header", "target_selector": "#host > header"},
    {"id": "side-navigation", "label": "Side navigation", "aliases": [],
     "reference_selector": ".layout > aside", "target_selector": "#host > aside"}
  ],
  "cases": [
    {"id": "application-desktop", "region": "content",
     "reference": "template/index.html", "target": "dist/index.html",
     "reference_selector": "body", "target_selector": "body",
     "viewport": {"width": 1280, "height": 800},
     "content_surface": {
       "reference_selector": ".layout > main", "target_selector": "#host > main",
       "preserve_regions": ["site-header", "side-navigation"]
     }},
    {"id": "header-desktop", "region": "site-header",
     "reference": "template/index.html", "target": "dist/index.html",
     "reference_selector": "body > header", "target_selector": "#host > header",
     "viewport": {"width": 1280, "height": 800}},
    {"id": "navigation-desktop", "region": "side-navigation",
     "reference": "template/index.html", "target": "dist/index.html",
     "reference_selector": ".layout > aside", "target_selector": "#host > aside",
     "viewport": {"width": 1280, "height": 800}}
  ]
}
```

Include `design.json` and the original brief in the baseline and select `"design": {"request": "brief.txt", "manifest": "design.json"}` in the operator configuration. Use the selectors and exclusions supported by the original pages and user instructions. Both surface selectors must each locate one visible root. They accept element names, IDs, classes, attribute presence or equality, child combinators and descendant combinators. `preserve_regions` accepts 1–64 distinct, explicitly excluded region IDs with reviewed selectors on both sides. Other exclusions keep their existing removal behavior.

Register the initial page with `body` on both case selectors for each required route and viewport. This captures the whole declared content root, including content beyond the visible viewport, subject to capture bounds. Dialog or component cases can reuse that surface with their own case selectors and actions. Review all in-scope siblings before choosing the root. Unexpected visible content outside the root, a missing host, an ambiguous root or a host that paints into the measured pixels can make the observation unverified. Inspect these findings before revising the registered scope.

A preserved CMS skip link may sit above the viewport until it receives keyboard focus. Gargli captures the business pixels in the original state, temporarily suppresses only the reviewed hosts’ opacity, and compares the original crop again after restoring their paint. An idle CSS declaration such as `transition: all .5s` does not make an off-screen link fail. A focused link that intercepts input, a shadow that reaches the content, an active host opacity transition or an unstable crop leaves the screen unverified. The probe preserves the page’s authored transition and current focus.

A standalone print reference can use `body` as its content root to include the toolbar, page controls and document. If the reference contains neither host element and the hosted target contains both, its case can use the following `content_surface` value. Confirm each absence against the original DOM in the registered state. A declared absence requires zero selector matches, including hidden elements. Each region can be absent on only one side. By default, each preserved region must have visible matches on both sides.

```json
{
  "reference_selector": "body",
  "target_selector": "#host > main",
  "preserve_regions": ["site-header", "side-navigation"],
  "absent_regions": {"reference": ["site-header", "side-navigation"]}
}
```

## Check the same design on a deployment

Select one dedicated checker in the **operator's deployment configuration**. Keep the original brief, manifest, case IDs, viewports, CMS exclusions and tolerances. A local contract can continue to render the local build. Its deployment counterpart assigns each generated `design:<id>` to the selected checker exactly once. Functional checks may use their existing checkers.

```json
{
  "environment": "dev",
  "design": {
    "request": "brief.txt",
    "manifest": "design.json",
    "external_checker": "deployed-layout"
  },
  "checkers": {
    "deployed-layout": {
      "format": "cases-json",
      "target_mode": "external-service",
      "argv": ["/path/to/qa-python", "checks/deployed_layout.py"],
      "version": "1",
      "timeout_seconds": 300,
      "service_binding": {
        "service": "equipment-ui",
        "environment": "dev",
        "deployment": "<64 lowercase hex digits from the deployment record>",
        "probe_timeout_seconds": 5
      }
    }
  }
}
```

Merge this example into the reviewed config and set its real deployment digest. For per-container attribution, include the existing Compose `deployment_kind` and `instance` from the [build and running-container binding](compose.md). The checker code, role-to-route map and reference assets belong in the reviewed baseline. Keep credentials in the operator's private authentication mechanism. The submitted checklist supplies ordinary functional items. Gargli generates the design rows.

**Checker interface.** In the `identity` phase, return the service identity observed at the deployment. In the `check` phase, read the JSON file named by `GARGLI_DESIGN_REQUEST`. For each case use a fresh, authenticated Chromium context at its frozen viewport, device scale factor 1, light color scheme, reduced motion and blocked service workers. Open its reviewed route and state. Return the real network response(s) to the helper. It will exercise the design actions and measure the visible product region.

```python
from gargli.design_live import capture_case

row = capture_case(request, case["id"], page,
                   open_case=open_reviewed_route,
                   identity_from_response=read_verified_response_identity)
```

The two callbacks are project code. The first receives the page and frozen case. The second takes a Chromium response and verifies the release that actually served those bytes. Cover the document and its measured dependencies, including styles, scripts and business API responses. A real CMS session can open the module through its menu while the comparison still measures only the approved content. Use dedicated synthetic accounts and data when the frozen actions interact with the product. Enable `probe_toggles=True` only for reviewed live interactions. Isolate a missing route, role or attribution as an `UNVERIFIED` row for that case so independent cases can finish. Emit the resulting rows as `{"cases": [...]}`. The [loopback Chromium checker and its tests](../tests/test_gargli_external_design.py) provide an executable example with synthetic attribution.

Core checks the before/after probes, per-response evidence and frozen case, then scores the captured pixels, geometry and controls with the same comparator used locally. A missing capture or a changed deployment prevents a pass. A borderline result that requires a second stability capture remains unverified when an independent live repeat is unavailable. The report stores bounded evidence and URL digests on the QA workstation. Treat run exports and comparison previews as private product data.

To change an existing deployment contract, review the new config with `revise CHECKLIST --previous DIGEST --reason TEXT`, then use `preflight`, `snapshot`, and the ordinary submit/status flow. Confirm that the generated design-ID list matches the local list and that each ID belongs to just the deployment checker. The existing history and accounting remain in force. [External deployment protocol](qa.md#verify-an-external-deployment)

The live helper supports a single document and finite, attributable HTTP(S) responses. Nested frames, WebSockets and event streams need a dedicated observation contract. A shared hosting shell or independently served asset whose provenance the checker cannot establish leaves the affected case unverified.

### Verify independently deployed services on one screen

A CMS document, a static application bundle and an API container can each have a different release identity. An operator can freeze a **component set** on the external design checker. The same generated design case then records the identities of the responses used to render it.

| Selection in `service_binding` | What to record |
|---|---|
| `environment`, `probe_timeout_seconds` | The common deployment environment and identity-probe timeout. |
| `component_set.target_snapshot` and `members` | The submitted target inventory digest and the independently reviewed identities of 2–6 distinct services. Include each member's `service`, `environment`, `snapshot` and `deployment`. For Compose include the observed `deployment_kind` and `instance`. |
| `component_set.routes` | Named rules with one exact HTTP(S) `origin`, `path`, Chromium `resource_types` entry and `member`. Distinguish the top-level document from a fetch to the same pathname. |
| `component_set.required_routes` | For every original design case ID, select the routes required for that case. Include its active document and a response from a member bound to the submitted target inventory. |

During each pre- and post-check identity probe, read the actual deployment records and return `{"component_identities": {<member>: <observed identity>, ...}}`. For the browser check, use the same `capture_case` interface above. For each material response, the project callback verifies its existing trusted receipt for that URL, status and body, then returns `service_identity`, `body_sha256` and `receipt_sha256`. Obtain the static deployment identity from its reviewed build/deploy record. For Compose, check the running image and instance using the existing read-only container observation and attribute the actual API response to that instance. The CMS needs its own evidence for the served document. Configuration values or copied identity headers cannot establish that the server delivered those bytes. [Deployment binding](qa.md#verify-an-external-deployment) · [Compose build and instance observation](compose.md)

Gargli compares Chromium's actual document and dependency bytes against the verified receipts. The official result includes the route, member, source/release identity and URL/body/receipt digests. Store original deployment evidence privately for audit. A missing case response leaves that case `UNVERIFIED`. An absent or changed before/after member identity prevents the checker from certifying the batch. Local reference, pixel, geometry and control rules retain their original thresholds.

This option supports finite identity-encoded HTTP(S) responses with a valid `Content-Length`, up to 8 MiB per response and 64 MiB per case. Compressed or unbounded/chunked responses remain unverified. The reviewed checker can request `Accept-Encoding: identity` if the target supports it. A trusted component must actually serve that representation with verifiable receipts. The [runnable three-component Chromium fixture](../tests/test_component_visual_live.py) illustrates the callback, config and missing-CMS-evidence case using synthetic loopback data. From the repository root with the design extra and Chromium installed, run:

```sh
python -m unittest discover -s tests -p 'test_component_visual_live.py' -v
```

## Read a result

Registration reports the required design IDs, explicitly excluded regions and suppressed checks. Preflight, submission and the Stop hook all use the resulting list. The browser measures the retained rendering, geometry, visible controls and their states. The default pixel threshold is zero and the default geometry tolerance is one CSS pixel. A reviewed case can select `max_changed_fraction` and `geometry_tolerance_px` appropriate to its design. Measurements and bounded thumbnails locate discrepancies for repair. For unambiguous visible landmarks the response also gives measured reference and current CSS values, such as heading size, colour, padding or bounds. An inaccessible reference or an unavailable dependency remains unverified. When the reference renders but the product throws an uncaught script error and the required UI is missing, Gargli reports a product rendering failure with the observed error class. A marginal pixel mismatch with matching geometry and controls is measured again against the same threshold. If the discrepancy cannot be reproduced, the observation remains unverified. A reproduced body mismatch blocks the overall pass even when every functional case passes.

When several failing design checks show the same measured CSS difference, `repair_guidance.shared_style_differences` groups those observations. Use the referenced design cases to locate a shared component or stylesheet and check the affected pages after editing. Each case still has its own visual verdict. A rendering measured while the submitted files are changing requires a fresh, stable observation. [Submitting and recovering a stable snapshot](mcp.md#agent-instructions)


### Read a retained region’s position

The Chromium checker records the position before the screenshot can scroll the page. For a region anchored to the viewport, including a descendant of a fixed overlay, the position uses viewport CSS pixels. A fixed element inside a transformed containing block follows that block. Ordinary document coordinates include page scroll. When a reviewed shell exclusion applies, a retained document region inside `main` is measured from its content origin. See `visual_evidence.position_space` for the reference and current frames. [CSSOM View on fixed containing blocks and offset parents](https://drafts.csswg.org/cssom-view/#dom-htmlelement-offsetparent)

When the two position frames differ or Chromium cannot identify the frame, Gargli omits positional deltas. An otherwise matching observation becomes `UNVERIFIED / DESIGN_POSITION_UNVERIFIED`. Independently measured pixel, size, scroll extent and control failures still appear in the result. A fixed box entirely outside the viewport cannot supply a region pixel score. Gargli reports which side is offscreen and retains independently measured geometry and control discrepancies. The same rules apply to a deployed design captured with `capture_case`.

Use the same reviewed Core revision for the checker and scorer. The current helper writes a version 2 external capture packet with the observed position frame on each side. A content-surface case requires version 2 and its per-side surface evidence. Earlier version 1 packets remain readable for cases without a declared content surface. Their position frame is unknown, so they cannot verify position. For an existing project, review the changed checker identity through the contract revision procedure above. Previously stored runs remain available with their original results.

### Locate a regression during repair

A screen can meet its pixel and geometry tolerances while its control sequence still fails. In that case, the repair priority can point to the first differing control, keep the two passing axes visible, and identify other retained regions that exhibit the same difference. A control detail crop is centered on its measured bounds. Extra accessible names remain valid. Preserve keyboard and pointer behavior while resolving differences in roles, order or actions.

A failed visual case can differ along three independent axes. Its repair guidance gives the changed pixel area and comparison limit, signed CSS-pixel offsets on geometry that exceeds tolerance, and the first difference in the ordered list of visible controls. Where the checker can identify corresponding tables, it can also report row or column structure to inspect. Use these observations with the current screen and its viewport. A pixel difference alone does not identify the responsible CSS rule.

The MCP response can attach comparison images for two cases. Gargli captures them during the scored observation and gives priority to the selected repair page, lost passes and measured regressions. When possible, the second comparison shows another page. A component and its containing page can have separate verdicts. Shared style guidance counts distinct reference pages when it describes a cross-page pattern.


The repair response groups changed pixels, layout and control evidence by the scored region. Pixel patches carry local coordinates. Control examples indicate whether their measured bounds overlap those patches. For example, differences near the bottom of a table can coexist with extra controls near the top. A comparison with the previous submission shows which measurements persisted after an edit.

For one failed region, Gargli can replay the same local inputs and compare both rendered PNG hashes with the scored pair. A match can supply a native-resolution detail crop, visible control role counts and sampled table row geometry. The result identifies the case and image coordinates. A changed input, a different rendering or a missing capture leaves the stored score and ordinary comparison available. The replay uses a bounded private cache beside the history database. Status reads that cache. [Review a stopped visual repair](qa.md#reopen-a-stopped-visual-repair-with-new-feedback)

### Compare accessible controls

A prototype can leave a control unnamed. If the product supplies a name, Gargli records the addition and continues down the ordered control list. For example, a form can improve the name of its first field and still fail because its final navigation link became a button. The repair response points to the conflicting control so the agent can correct it while keeping the useful name. A missing or changed name that the reference already supplied remains a comparison issue.

The checker reads Chromium’s computed role, name and state. A placeholder or image alternative can already supply a name. When both versions use the same unique field or element identifiers, they also establish whether two similar controls swapped positions. Native form actions, input modes and link destinations provide further comparison points. A matching static control cannot establish that application code completes a business operation. Cover those outcomes with the declared design action and resulting state, or with a registered interaction checker. The page's pixel and layout checks and the required functional cases must also pass. [W3C guidance on names, roles and states](https://www.w3.org/WAI/WCAG22/Understanding/name-role-value.html)

For a prototype choice that gains a button role, Gargli exercises the reference with a pointer and the product with a pointer, Enter and Space. A reviewed `toggle_count` binding can additionally verify a variable numeric badge against its actual filtered rows. [Behavioral evidence, binding example and limits](design-toggle-evidence.md)
