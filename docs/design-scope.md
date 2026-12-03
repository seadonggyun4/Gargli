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

## Read a result

Registration reports the required design IDs, explicitly excluded regions and suppressed checks. Preflight, submission and the Stop hook all use the resulting list. The browser measures the retained rendering, geometry, visible controls and their states. The default pixel threshold is zero and the default geometry tolerance is one CSS pixel. A reviewed case can select `max_changed_fraction` and `geometry_tolerance_px` appropriate to its design. Measurements and bounded thumbnails locate discrepancies for repair. For unambiguous visible landmarks the response also gives measured reference and current CSS values, such as heading size, colour, padding or bounds. An inaccessible reference or an unavailable dependency remains unverified. When the reference renders but the product throws an uncaught script error and the required UI is missing, Gargli reports a product rendering failure with the observed error class. A marginal pixel mismatch with matching geometry and controls is measured again against the same threshold. If the discrepancy cannot be reproduced, the observation remains unverified. A reproduced body mismatch blocks the overall pass even when every functional case passes.

When several failing design checks show the same measured CSS difference, `repair_guidance.shared_style_differences` groups those observations. Use the referenced design cases to locate a shared component or stylesheet and check the affected pages after editing. Each case still has its own visual verdict. A rendering measured while the submitted files are changing requires a fresh, stable observation. [Submitting and recovering a stable snapshot](mcp.md#agent-instructions)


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
