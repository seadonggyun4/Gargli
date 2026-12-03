"""Compare independently rendered, operator-selected regions of two local web builds."""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from itertools import islice
import math
import mimetypes
import os
from pathlib import Path
import re
import struct
from urllib.parse import quote, unquote, urlsplit

from . import design_axes, design_controls, design_stability, design_styles, design_toggles, png
from .browser import _open_input

ORIGIN = "https://gargli.invalid"
MAX_PIXELS = 4 * 1024 * 1024
MAX_ASSET = 8 * 1024 * 1024
MAX_CONTROLS = 512
TIMEOUT_MS = 3500


class DesignObservationError(ValueError):
    """Expected design evidence could not be obtained."""


class _MissingTarget(ValueError):
    """A rendered product lacks a required, unambiguous observable affordance."""


class _TargetRenderFailed(ValueError):
    """The reference rendered, but an uncaught product error coincided with missing UI."""


def validate_options(case):
    fraction = case.get("max_changed_fraction", 0)
    tolerance = case.get("geometry_tolerance_px", 1)
    if type(fraction) not in (float, int) or not 0 <= fraction <= 0.1:
        raise ValueError("max_changed_fraction must be between 0 and 0.1")
    if type(tolerance) not in (float, int) or not 0 <= tolerance <= 16:
        raise ValueError("geometry_tolerance_px must be between 0 and 16")
    if "toggle_count" in case:
        binding = case["toggle_count"]
        if not isinstance(binding, dict) or set(binding) != {"buttons", "value", "rows", "key", "basis"}:
            raise ValueError("toggle_count requires selectors for buttons, value, rows and key, and a source basis")
        if any(not isinstance(v, str) or not v.strip() or len(v) > 512 or "\0" in v for v in binding.values()):
            raise ValueError("toggle_count requires bounded, nonempty selectors and source basis")
    actions = case.get("actions", [])
    if not isinstance(actions, list) or len(actions) > 12:
        raise ValueError("expected at most 12 design actions")
    for action in actions:
        if not isinstance(action, dict) or action.get("kind") not in ("click", "fill", "focus", "hover"):
            raise ValueError("unsupported design action")
        fields = {"kind", "reference_selector", "target_selector"}
        if action["kind"] == "fill":
            fields.add("value")
            if not isinstance(action.get("value"), str) or len(action["value"]) > 512:
                raise ValueError("expected a bounded design action value")
        if set(action) != fields:
            raise ValueError("unexpected design action fields")
        for key in ("reference_selector", "target_selector"):
            value = action[key]
            if not isinstance(value, str) or not value.strip() or len(value) > 512 or "\0" in value:
                raise ValueError("expected a bounded design action selector")


@contextmanager
def browser_session(executable_path=None):
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as exc:
        raise DesignObservationError("Install Gargli's design extra and its Chromium browser.") from exc
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=executable_path, timeout=10000)
            try:
                yield browser
            finally:
                browser.close()
    except Error as exc:
        raise DesignObservationError("The selected Playwright Chromium could not complete the observation.") from exc


class _Assets:
    """Fulfil same-origin GETs directly from this side's inventory. No network listener."""
    def __init__(self, root, entry, selected):
        self.root = root
        self.selected = tuple(map(Path, selected))
        document = Path(entry)
        if document.is_absolute() or not document.parts or ".." in document.parts:
            raise DesignObservationError("Expected a relative HTML entry in the selected design inputs.")
        # Preserve the entry's site-relative pathname (e.g. screens/app.html):
        # sibling and root-relative assets must resolve inside the same virtual
        # site. Explicit peer files still require their own inventory grants.
        roots = [base for base in self.selected if document.is_relative_to(base) and base != document]
        peers = [base for base in self.selected if base.parts[:1] == document.parts[:1]]
        if roots:
            site = min(roots, key=lambda path: len(path.parts))
            # A selected sibling asset tree may live beside a selected page tree.
            directories = [p for p in peers if (root / p).is_dir()]
            self.mount = Path(os.path.commonpath([site, *directories]))
        elif peers:
            self.mount = Path(os.path.commonpath([document.parent, *peers])) if document.parent.parts else Path()
        else:
            self.mount = document.parent
        self.entry_url = ORIGIN + "/" + quote(document.relative_to(self.mount).as_posix())
        self.issue = None
        self.page_error = None
        self.served = set()
        self.bytes_read = 0
        self.requests = 0

    def record_page_error(self, error):
        if self.page_error:
            return
        # A JS error/message/stack can contain product or user data. Retain
        # only its error class and a source location among files actually read.
        kind = getattr(error, "name", None)
        if kind not in {"TypeError", "ReferenceError", "SyntaxError", "RangeError", "URIError", "Error"}:
            kind = "JavaScriptError"
        self.page_error = kind
        stack = (getattr(error, "stack", None) or "")[:4096]
        match = re.search(re.escape(ORIGIN) + r"(/[^?#\s():]+)(?:\?[^\s():]*)?:(\d{1,8}):(\d{1,8})", stack)
        if match:
            path = unquote(match[1][1:])
            if path in self.served and path.isprintable():
                self.page_error += f" at {path[:120]}:{match[2]}:{match[3]}"

    def serve(self, route):
        request = route.request
        url = urlsplit(request.url)
        self.requests += 1
        try:
            path = unquote(url.path.lstrip("/"), errors="strict")
            relative = self.mount / path
            if (self.requests > 512 or request.method != "GET" or url.scheme != "https"
                    or url.netloc != "gargli.invalid" or not path or "\\" in path
                    or Path(path).is_absolute() or ".." in relative.parts
                    or not any(relative.is_relative_to(base) for base in self.selected)):
                raise ValueError("Resource outside the selected design inputs.")
            with _open_input(self.root, relative) as source:
                content = source.read(MAX_ASSET + 1)
            self.bytes_read += len(content)
            if len(content) > MAX_ASSET or self.bytes_read > 64 * 1024 * 1024:
                raise ValueError("Design asset budget exceeded.")
        except (ValueError, OSError):
            self.issue = "A required local resource was missing, blocked, or beyond the design asset budget."
            route.abort()
            return
        self.served.add(path)
        mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
        # Scripted HTML is a product input. Keep all traffic inside the selected
        # local origin, including transports that Playwright request routes omit.
        policy = ("default-src 'self'; script-src 'self' 'unsafe-inline'; "
                  "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
                  "font-src 'self' data:; connect-src 'self'; worker-src 'none'; "
                  "object-src 'none'; frame-src 'none'; form-action 'self'; base-uri 'self'")
        route.fulfill(body=content, content_type=mime,
                      headers={"Content-Security-Policy": policy, "Cache-Control": "no-store"})


@dataclass
class _Observation:
    box: dict
    pixels: object
    controls: list
    content_origin: dict
    scroll_extent: dict
    masked: bool
    styles: dict
    content_observed: bool
    control_boxes: list = field(default_factory=list)
    tables: list | None = None
    action_effects: list = field(default_factory=list)
    toggle_scene: tuple | None = None
    png_bytes: bytes | None = None


def _scope_locator(page, selector):
    # Use CSS consistently. Playwright's own selector DSL and named-frame syntax
    # do not constitute selectors in the frozen reference manifest.
    return page.locator("css=" + selector)


def _visible(page, selector, side, excluded, assets, description, origin=ORIGIN):
    from playwright.sync_api import TimeoutError
    candidates = _scope_locator(page, selector)
    # Print templates and responsive variants often keep non-rendered copies.
    # Filter before choosing a locator so a hidden first match cannot delay,
    # redirect or invalidate the observation/action on the one visible instance.
    locator = candidates.filter(visible=True)
    try:
        locator.first.wait_for(state="visible", timeout=1500)
    except TimeoutError:
        pass
    if (assets.issue or page.evaluate("() => Boolean(window.__gargliBlocked)")
            or page.url.split("/", 3)[:3] != origin.split("/")):
        raise DesignObservationError(f"{side}: a required resource or page was unavailable.")
    count = locator.count()
    if count > 1:
        raise DesignObservationError(f"{side}: ambiguous selector for {description}.")
    if excluded:
        considered = locator if count else candidates
        if considered.evaluate_all("""(nodes, selectors) =>
            nodes.length > 0 && nodes.every(node => selectors.some(s => node.closest(s)))""", excluded):
            raise DesignObservationError(f"{side}: a retained {description} overlaps an excluded ancestor.")
    if side == "reference" and assets.page_error:
        raise DesignObservationError("reference: uncaught error in the selected reference page.")
    if count == 0 or not locator.is_visible():
        if side == "target" and assets.page_error:
            raise _TargetRenderFailed(f"Product raised {assets.page_error} and did not render "
                                      f"the required {description} at {selector!r}. Check product initialization.")
        if side == "target":
            raise _MissingTarget(f"The rendered product lacks the retained {description} at {selector!r}.")
        raise DesignObservationError(f"reference: retained {description} is missing or hidden.")
    return locator


def _has_content(region):
    # A canvas, icon, CSS-drawn component or accessible non-text control can
    # constitute a valid UI. Only classify an evidently empty mount as blank.
    return region.evaluate("""root => {
      if ((root.innerText || '').trim()) return true;
      const tag = 'button,input,select,textarea,img,canvas,svg,video,audio,iframe,object,[role=img]';
      if (root.matches(tag) || root.querySelector(tag)) return true;
      for (const node of [root, ...root.querySelectorAll('*')].slice(0,513)) {
        if (!node.getClientRects().length) continue;
        const style = getComputedStyle(node);
        if (style.backgroundImage !== 'none' || node.getAnimations().length) return true;
        if (node !== root && node !== document.body && node !== document.documentElement &&
            style.backgroundColor !== 'rgba(0, 0, 0, 0)') return true;
      }
      return root.querySelectorAll('*').length > 512;
    }""")


def _measure_page(page, assets, case, side, exclusions, pairs, *, expected_content,
                  keep_scene, keep_png=False, origin_url=ORIGIN):
    """Measure the same retained region, actions and pixels on either rendering path."""
    key = side + "_selector"
    effects = []
    masked = False
    excluded = [region[key] for region in exclusions if region.get(key)]
    if excluded:
        # Validate each selector before combining it and applying it across
        # navigations. CSS insertion follows document creation for each action.
        for selector in excluded:
            _scope_locator(page, selector).count()
    actions = case.get("actions", [])
    for action in [*actions, None]:
        if excluded:
            applied = page.evaluate("""selectors => {
              let count = 0;
              for (const selector of selectors)
                for (const node of document.querySelectorAll(selector)) {
                  node.style.setProperty('display', 'none', 'important');
                  count++;
                }
              return count;
            }""", excluded)
            masked = masked or bool(applied)
        if action is None:
            break
        selector = action[key]
        control = _visible(page, selector, side, excluded, assets, "interaction", origin_url)
        previous_url = page.url
        if action["kind"] == "fill":
            control.fill(action["value"])
        else:
            getattr(control, action["kind"])()
        effects.append(design_controls.action_effect(page, selector, action["kind"],
                                                    previous_url, pairs))
    region = _visible(page, case[key], side, excluded, assets, "region", origin_url)
    # Preserve document-relative coordinates even when screenshot automation
    # later scrolls to the element. Paint only the selected region.
    page.evaluate("() => document.fonts.ready")
    box = region.evaluate("""e => {
      const b = e.getBoundingClientRect();
      return {x:b.x+scrollX,y:b.y+scrollY,width:b.width,height:b.height};
    }""")
    whole_page = region.evaluate("e => e === document.body || e === document.documentElement")
    extent = region.evaluate("""e => {
      if (e === document.body || e === document.documentElement) e = document.documentElement;
      return {scrollWidth:e.scrollWidth,scrollHeight:e.scrollHeight};
    }""")
    content_observed = _has_content(region)
    if assets.page_error and expected_content and not content_observed and not assets.issue:
        if not page.evaluate("() => Boolean(window.__gargliBlocked)"):
            raise _TargetRenderFailed(f"Product raised {assets.page_error} and the required "
                                      f"{case[key]!r} region is empty. Check product initialization.")
    width, height = math.ceil(box["width"]), math.ceil(box["height"])
    if whole_page:
        width, height = extent["scrollWidth"], extent["scrollHeight"]
    if min(width, height) <= 0 or max(width, height) > 8192 or width * height > MAX_PIXELS:
        raise DesignObservationError(f"{side}: retained region exceeds the design observation bounds.")
    # When CMS supplies the shell, a retained content area can move in the
    # host document. Its children must still keep their positions *within*
    # that area. An unrelated missing selector confers no offset exception.
    origin = region.evaluate("""e => {
      const main = e.closest('main, [role="main"]');
      if (!main) return {x:0,y:0};
      const b = main.getBoundingClientRect();
      return {x:b.x+scrollX,y:b.y+scrollY};
    }""")
    controls, control_boxes = design_controls.capture(page, region, MAX_CONTROLS, pairs)
    mask_style = "\n".join(f":is({s}) {{display:none!important}}" for s in excluded)
    options = dict(animations="disabled", caret="hide", scale="css", style=mask_style or None)
    if whole_page:
        data = page.screenshot(full_page=True, **options)
    else:
        data = region.screenshot(**options)
    if len(data) > MAX_ASSET or len(data) < 24:
        raise DesignObservationError(f"{side}: captured region exceeds the screenshot limit.")
    w, h = struct.unpack_from(">II", data, 16)
    if w*h > MAX_PIXELS or abs(w-width) > 1 or abs(h-height) > 1:
        raise DesignObservationError(f"{side}: region moved or resized during capture.")
    if assets.issue or page.evaluate("() => Boolean(window.__gargliBlocked)"):
        raise DesignObservationError(f"{side}: local rendering has a missing or blocked resource.")
    if assets.page_error:
        raise DesignObservationError(f"{side}: uncaught script error; its effect on the retained UI is unverified.")
    scene = None
    if keep_scene:
        initial_url = page.url
        forbidden = []
        page.on('download', lambda _: forbidden.append('download'))
        page.context.on('page', lambda _: forbidden.append('popup'))
        page.on('dialog', lambda dialog: (forbidden.append('dialog'), dialog.dismiss()))
        def clean():
            return (page.url == initial_url and not forbidden and not assets.issue and not assets.page_error
                    and not page.evaluate('() => Boolean(window.__gargliBlocked)'))
        scene = (region, case[key], clean)
    return _Observation(box, png.parse(data, {"width": w, "height": h}), controls, origin, extent, masked,
                        design_styles.collect(region), content_observed, control_boxes,
                        design_axes.collect_tables(region), effects, scene, data if keep_png else None)


def _observe(browser, root, case, side, selected, exclusions, *, route_pairs=(), expected_content=False, retained_contexts=None, keep_png=False):
    from playwright.sync_api import Error
    entry = case[side]
    assets = _Assets(root, entry, selected)
    # Translate reviewed route aliases to a shared reference identity on each side.
    destinations = {}
    for ref_entry, target_entry in route_pairs:
        relative = Path(ref_entry if side == "reference" else target_entry)
        if relative.is_relative_to(assets.mount):
            url = ORIGIN + "/" + quote(relative.relative_to(assets.mount).as_posix())
            destinations.setdefault(url, set()).add(ref_entry)
    pairs = {url: next(iter(paths)) for url, paths in destinations.items() if len(paths) == 1}
    pairs[assets.entry_url] = case["reference"]
    context = browser.new_context(viewport=case["viewport"], device_scale_factor=1,
                                  reduced_motion="reduce", color_scheme="light",
                                  service_workers="block", accept_downloads=False, timezone_id="UTC")
    try:
        context.set_default_timeout(TIMEOUT_MS)
        context.route("**/*", assets.serve)
        def block_socket(ws):
            assets.issue = "WebSocket service is outside this local observation."
            ws.close()
        context.route_web_socket("**/*", block_socket)
        context.add_init_script("addEventListener('securitypolicyviolation',()=>window.__gargliBlocked=true)")
        page = context.new_page()
        page.on("pageerror", assets.record_page_error)
        page.goto(assets.entry_url, wait_until="load")
        return _measure_page(page, assets, case, side, exclusions, pairs, expected_content=expected_content,
                             keep_scene=retained_contexts is not None, keep_png=keep_png)
    except Error as exc:
        raise DesignObservationError(f"{side}: could not render the selected local state or compare its region.") from exc
    finally:
        if retained_contexts is None:
            context.close()
        else:
            retained_contexts.callback(context.close)


def _overlap(image, w, h):
    if image.width == w and image.height == h:
        return image
    rows = (row.cast("B")[:4*w].tobytes() for row in image.rgba_rows())
    data = png._encoded(islice(rows, h), w, h, 6)
    return png.parse(data, {"width": w, "height": h})


def _difference(reference, target, case, preview_budget, *, promotions=(), promotion_issues=()):
    a, b = target.pixels, reference.pixels
    w, h = min(a.width, b.width), min(a.height, b.height)
    diff = None
    changed = 0
    if a.sha256 != b.sha256:
        diff = png.ComparisonBudget(MAX_PIXELS).compare(
            _overlap(a, w, h), _overlap(b, w, h),
            with_previews=preview_budget is not None and preview_budget.remaining > 0)
        changed = diff["changed_pixels"]
    union = a.width*a.height + b.width*b.height - w*h
    unmatched = union - w*h
    fraction = (changed + unmatched) / union
    delta = {key: target.box[key] - value for key, value in reference.box.items()}
    if reference.masked or target.masked:
        for axis in ("x", "y"):
            delta[axis] -= target.content_origin[axis] - reference.content_origin[axis]
    delta.update({key: target.scroll_extent[key] - value for key, value in reference.scroll_extent.items()})
    delta = {key: round(value, 4) for key, value in delta.items()}
    box_error = max(abs(n) for n in delta.values())
    controls = design_controls.compare(reference.controls, target.controls, reference.control_boxes,
                                      target.control_boxes, actions=case.get("actions", ()),
                                      reference_effects=reference.action_effects, current_effects=target.action_effects,
                                      verified_promotions=promotions)
    if promotion_issues:
        controls['promotion_diagnostics'] = list(promotion_issues)[:8]
        if any(issue['reason'] == 'collection_not_proved' for issue in promotion_issues):
            controls['match'] = False
    control_error = not controls["match"]
    passed = (fraction <= case.get("max_changed_fraction", 0)
              and box_error <= case.get("geometry_tolerance_px", 1) and not control_error)
    details = (f"{case['region']}: {fraction:.4%} changed pixels, target minus reference "
               f"CSS px {delta}. Control comparison {'failed' if control_error else 'passed'} "
               f"({len(target.controls)}/{len(reference.controls)} visible controls, "
               f"{controls['mismatch_count']} mismatched positions, "
               f"{len(controls.get('declared_action_mismatches', []))} differing declared actions, "
               f"{controls['name_additions']['count']} added names retained).")
    evidence = {"coordinate_space": "retained region CSS pixels",
                "viewport": {"width": w, "height": h}, "reference_sha256": b.sha256,
                "current_sha256": a.sha256, "bbox": diff["bbox"] if diff else None,
                "patches": diff["patches"] if diff else [], "changed_pixels": changed,
                "unmatched_extent_pixels": unmatched, "controls_match": not control_error,
                "control_comparison": controls,
                "geometry_within_tolerance": box_error <= case.get("geometry_tolerance_px", 1),
                "threshold": {"metric":"changed_fraction", "maximum":case.get("max_changed_fraction", 0),
                              "observed":fraction}}
    if not passed:
        tolerance = case.get("geometry_tolerance_px", 1)
        # Pixel bounds describe the common crop. Unmatched area contributes to
        # the score even when the overlapping pixels match.
        axes = {
            "pixels": {"within_tolerance": fraction <= case.get("max_changed_fraction", 0),
                       "reference_size": {"width": b.width, "height": b.height},
                       "current_size": {"width": a.width, "height": a.height},
                       "overlap_size": {"width": w, "height": h}, "unmatched_extent_pixels": unmatched},
            "geometry": {"tolerance_px": tolerance, "current_minus_reference_px":
                         {axis: n for axis, n in delta.items() if abs(n) > tolerance}},
            "controls": controls,
        }
        structure = design_axes.table_difference(reference.tables, target.tables)
        if structure:
            axes["table_structure"] = structure
        evidence["repair_axes"] = axes
        if "reference" in case:
            evidence["reference_page"] = case["reference"]
        if diff is None and preview_budget is not None and preview_budget.remaining > 0:
            # A geometry or accessibility mismatch can fail even with identical
            # captured pixels. Provide the same three measured views in this case.
            diff = png.ComparisonBudget(MAX_PIXELS).compare(a, b, with_previews=True)
        differences = design_styles.differences(reference.styles, target.styles)
        if differences:
            evidence["style_differences"] = differences
    if not passed and diff and "previews" in diff:
        preview_budget.attach(evidence, diff["previews"])
    return {"status": "PASS" if passed else "FAIL", "code": "DESIGN_MATCH" if passed else "DESIGN_MISMATCH",
            "observed": details, "evidence": f"sha256:{b.sha256}/{a.sha256}",
            "visual_evidence": evidence,
            "progress_metrics": {"changed_fraction": {"value": fraction, "direction": "minimize", "min_delta": .001}}}


def compare(root, case, *, baseline, target_roots, excluded_regions=(), browser=None, executable_path=None,
            preview_budget=None, route_pairs=()):
    """Return one normalized observation. Input paths and actions come from the trusted manifest."""
    try:
        validate_options(case)
        if browser is None:
            with browser_session(executable_path) as running:
                return compare(root, case, baseline=baseline, target_roots=target_roots,
                               excluded_regions=excluded_regions, browser=running, preview_budget=preview_budget,
                               route_pairs=route_pairs)
        with ExitStack() as contexts:
            ref = _observe(browser, root, case, "reference", baseline, excluded_regions,
                           route_pairs=route_pairs, retained_contexts=contexts)
            actual = _observe(browser, root, case, "target", target_roots, excluded_regions,
                              expected_content=ref.content_observed, route_pairs=route_pairs, retained_contexts=contexts)
            promotions, issues = (), ()
            if len(actual.controls) > len(ref.controls) or case.get('toggle_count'):
                promotions, issues = design_toggles.prove(ref.toggle_scene, actual.toggle_scene,
                    actual.controls, case.get('toggle_count'))
            result = _difference(ref, actual, case, preview_budget, promotions=promotions, promotion_issues=issues)
        return design_stability.classify(result, ref, actual,
            lambda: _observe(browser, root, case, "reference", baseline, excluded_regions, route_pairs=route_pairs),
            lambda: _observe(browser, root, case, "target", target_roots, excluded_regions,
                             expected_content=ref.content_observed, route_pairs=route_pairs))
    except _TargetRenderFailed as exc:
        return {"status": "FAIL", "code": "DESIGN_TARGET_RENDER_FAILED", "observed": str(exc)[:500],
                "evidence": "Chromium observed a product page error and absent UI after rendering the reference."}
    except _MissingTarget as exc:
        return {"status": "FAIL", "code": "DESIGN_TARGET_MISSING",
                "observed": str(exc), "evidence": "Rendered reference and observed target locator."}
    except (DesignObservationError, OSError, ValueError) as exc:
        return {"status": "UNVERIFIED", "code": "DESIGN_NOT_OBSERVED",
                "observed": str(exc)[:500], "evidence": ""}
