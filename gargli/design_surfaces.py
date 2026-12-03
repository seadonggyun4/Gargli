"""Require route coverage and a content-surface observation in reviewed HTML manifests."""
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import unicodedata

from .browser import _open_input


_SKIP = {".git", ".golem", ".gargli", ".venv", "node_modules", "__pycache__"}
_PAGE = re.compile(r"(?:body|html|:root)", re.I)
_DIALOG = re.compile(r'''(?:dialog|\[role\s*=\s*["']?(?:dialog|alertdialog)["']?\])''', re.I)


def _reference_inventory(root, raw_cases, baseline):
    declared = set()
    for case in raw_cases:
        name = case.get("reference") if isinstance(case, dict) else None
        if not isinstance(name, str):
            raise ValueError("Expected a design case with a reference HTML path")
        ref = Path(name)
        if (not ref.parts or ref.as_posix() != name or ref.is_absolute() or ".." in ref.parts
                or set(ref.parts) & _SKIP or not any(ref.is_relative_to(p) for p in baseline)):
            raise ValueError("design reference must be exclusively in the selected baseline")
        if ref in declared:
            continue
        try:
            with _open_input(root, name) as handle:
                if not handle.read(1):
                    raise ValueError("DESIGN_SOURCE_REQUIRED: empty reference: " + name)
        except OSError as exc:
            raise ValueError("DESIGN_SOURCE_REQUIRED: cannot open reference: " + name) from exc
        declared.add(ref)

    # Only approved directories containing a declared reference, or explicitly
    # selected peer files, are prototype inputs. Baseline checker dependencies
    # in a separate directory can also contain arbitrary test fixture HTML.
    approved = {Path(name) for name in baseline}
    directories = sorted({base for base in approved if any(base in ref.parents for ref in declared)})
    missing = {p for p in approved if p.suffix.lower() in (".html", ".htm")
               and any(p.parent == ref.parent for ref in declared)} - declared
    # macOS may enumerate decomposed names for a reference opened using the
    # composed spelling from HTML. On case-sensitive filesystems two distinct
    # paths can legitimately be Unicode-normalization equivalents.
    equivalent = defaultdict(list)
    for ref in declared:
        equivalent[unicodedata.normalize("NFC", str(ref))].append(ref)
    inspected = 0
    for base in directories:
        if any(other in base.parents for other in directories):
            continue
        for current, children, files in os.walk(root / base, followlinks=False):
            children[:] = [n for n in children if n not in _SKIP and not (Path(current) / n).is_symlink()]
            inspected += len(children) + len(files)
            if inspected > 20000:
                raise ValueError("DESIGN_COVERAGE_REQUIRED: the selected reference directories exceed 20000 entries")
            for name in files:
                if Path(name).suffix.lower() in (".html", ".htm"):
                    item = (Path(current) / name).relative_to(root)
                    aliases = equivalent[unicodedata.normalize("NFC", str(item))]
                    if item not in declared and not any((root / item).samefile(root / p) for p in aliases):
                        missing.add(item)
    if missing:
        names = sorted(str(p) for p in missing)
        raise ValueError("DESIGN_COVERAGE_REQUIRED: map each reference page to its product route "
                         "(also map pages explicitly excluded in the original request): "
                         + ", ".join(names[:16]) + (" …" if len(names) > 16 else ""))


def _matches_surface(selector, *, dialog=False):
    if not isinstance(selector, str) or not selector.strip():
        return False
    options = [s.strip() for s in selector.split(",")]
    return all(_PAGE.fullmatch(s) or (dialog and _DIALOG.fullmatch(s)) for s in options)


def _covers(case, regions, *, dialog=False):
    selectors = {key: case[key] for key in ("reference_selector", "target_selector")}
    return (all(_matches_surface(s, dialog=dialog) for s in selectors.values())
            or dialog and regions[case["region"]].get("surface_root") == selectors)


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _page_row(prototype, actions, regions, ids, controls):
    region = prototype["region"]
    selectors = {"reference_selector": "body", "target_selector": "body"}
    if actions:
        selectors = regions[region].get("surface_root", selectors)
    fields = {k: prototype[k] for k in ("reference", "target", "viewport")}
    key = hashlib.sha256(_json([*fields.values(), actions, selectors]).encode()).hexdigest()[:24]
    identifier = "surface-" + key
    if identifier in ids:
        raise ValueError("DESIGN_COVERAGE_REQUIRED: generated surface case ID collides with a declared case")
    ids.add(identifier)
    row = {**fields, **selectors, "id": identifier, "region": region,
           "screen": prototype.get("screen", prototype["reference"]), "state": "initial"}
    if actions:
        row.update(actions=actions, state=prototype.get("state", "after interaction"))
    # Preserve trusted route tolerances; when multiple observations share a
    # state only the strictest of their registered allowances is propagated.
    for option, default in (("max_changed_fraction", 0), ("geometry_tolerance_px", 1)):
        options = [c.get(option, default) for c in controls]
        if any(type(n) not in (int, float) for n in options):
            raise ValueError("invalid design tolerance")
        row[option] = min(options)
    return row


def ensure_surfaces(root, raw_cases, regions, baseline, *, excluded_ids=()):
    """Return immutable input cases plus any required independent page observations.

    Call after validating the case list bound and resolving the user's exclusions,
    before compiling runnable items. Explicitly excluded page mappings stay in
    the returned list for the normal suppression and audit path.
    """
    _reference_inventory(Path(root), raw_cases, baseline)
    grouped = defaultdict(list)
    ids = set()
    for case in raw_cases:
        try:
            owner = case["region"]
            if owner not in regions:
                raise ValueError("invalid owning region: " + str(owner))
            ids.add(case["id"])
            for key in ("reference_selector", "target_selector", "target"):
                if not isinstance(case[key], str):
                    raise ValueError("expected a scoped design selector and product path")
            viewport = case["viewport"]
            if not isinstance(viewport, dict):
                raise ValueError("invalid design viewport")
            grouped[case["reference"], case["target"], _json(viewport)].append(case)
        except (KeyError, TypeError) as exc:
            raise ValueError("invalid design case: missing route, viewport, region or selector") from exc

    result = list(raw_cases)
    routes = defaultdict(list)
    for (reference, target, _), bucket in grouped.items():
        routes[reference, target].extend(bucket)
    for (reference, target), bucket in routes.items():
        retained = [c for c in bucket if c["region"] not in excluded_ids]
        if (retained and all(type(c["viewport"].get("width")) is int and c["viewport"]["width"] < 768
                             for c in retained) and not any(_covers(c, regions) for c in retained)):
            desktop = {"width": 1280, "height": 800}
            key = reference, target, _json(desktop)
            # Only a viewport surrogate for deriving a default observation, not
            # another copy of the original mobile component assertion.
            if key not in grouped:
                prototype = dict(sorted(retained, key=lambda c: c["id"])[0], viewport=desktop)
                result.append(_page_row(prototype, [], regions, ids, retained))
    for route, cases in sorted(grouped.items()):
        # Resolve groups per viewport, preserving only actions belonging to actual
        # retained regions. Never dispatch the actions for an omitted login page.
        active = [case for case in cases if case["region"] not in excluded_ids]
        if not active:
            retained = [c for c in routes[route[:2]] if c["region"] not in excluded_ids]
            if retained:
                prototype = dict(sorted(retained, key=lambda c: c["id"])[0], viewport=cases[0]["viewport"])
                result.append(_page_row(prototype, [], regions, ids, retained))
                continue
            if any(_covers(case, regions) for case in routes[route[:2]]):
                continue
            # No retained owning region exists for a mandatory content row. A
            # component such as an excluded top bar cannot waive an entire page.
            raise ValueError("DESIGN_COVERAGE_REQUIRED: map the retained content of " + route[0]
                             + " or declare its complete page as an explicitly excluded region")
        active.sort(key=lambda c: c["id"])
        by_state = defaultdict(list)
        for case in active:
            by_state[_json(case.get("actions", []))].append(case)
        initial = by_state.get("[]", [])
        if not any(_covers(c, regions) for c in initial):
            result.append(_page_row((initial or active)[0], [], regions, ids, initial or active))
        for signature, observed in sorted(by_state.items()):
            if signature != "[]" and not any(_covers(c, regions, dialog=True) for c in observed):
                case = observed[0]
                result.append(_page_row(case, case["actions"], regions, ids, observed))
    if len(result) > 256:
        raise ValueError("DESIGN_COVERAGE_REQUIRED: page and component observations exceed the 256-case limit")
    return result
