"""Compile the operator's design inventory under the user's original scope instructions."""
import hashlib
import json
from pathlib import Path
import re
import unicodedata

from . import inputs
from .browser import _open_input


# These words name whole shell regions. In particular "menu", "login" and "header"
# alone do not imply one of these regions. Other project names come from the manifest.
_SHELL_ALIASES = (
    ("login-page", "login page", "login screen", "로그인 페이지", "로그인 화면"),
    ("topbar", "top bar", "top-bar", "상단 바", "탑바"),
    ("right-menu", "right menu", "right-hand menu", "우측 메뉴", "오른쪽 메뉴"),
)
_RESERVED = "gargli-design"
_NAVIGATION_KEYS = frozenset({
    "Tab", "Shift+Tab", "Enter", "Space", "Escape", "ArrowUp", "ArrowDown",
    "ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown",
})
_MAX_PROMPT_BYTES = 32 * 1024
_MAX_MANIFEST_BYTES = 256 * 1024
_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}\Z")
_CSS_NAME = r"(?:--[\w-]+|-?[^\W\d][\w-]*)"
_CSS_ATTRIBUTE = rf"""\[\s*{_CSS_NAME}\s*(?:=\s*(?:{_CSS_NAME}|"[^"\\\r\n]*"|'[^'\\\r\n]*')\s*)?\]"""
_CSS_QUALIFIER = rf"(?:[.#]{_CSS_NAME}|{_CSS_ATTRIBUTE})"
_CSS_COMPOUND = rf"(?:{_CSS_NAME}(?:{_CSS_QUALIFIER})*|(?:{_CSS_QUALIFIER})+)"
_SURFACE_PATH = re.compile(rf"{_CSS_COMPOUND}(?:(?:\s*>\s*|\s+){_CSS_COMPOUND})*")
_DOCUMENT_PATH = re.compile(r"(?:html(?:\s*>\s*|\s+))?body|html", re.I)
_PARTICLE = re.compile(r"(?:은|는|을|를|이|가)\Z")
_LIST_SEPARATOR = re.compile(r"\s*(?:,\s*(?:and\s+)?|[·、&]|\band\b|\s(?:및|그리고)\s|(?<=[가-힣])(?:과|와)\s+)\s*")
_CONTEXT = re.compile(
    r"^(?:cms에\s*들어갈\s*시스템(?:이므로|이어서|이라서|이기\s*때문에)|cms(?:가|에서)\s*(?:담당|제공|구성)(?:하므로|하니까|하는|되므로)"
    r"|(?:since|because) this (?:runs in|is for) (?:a |the )?cms|(?:for|in) (?:the )?cms|(?:since|because) (?:the )?cms (?:provides|owns|handles) (?:these|them))\s*[:,]?\s*"
)
_KO_END = r"(?:해\s*줘(?:요)?|해\s*주세요|합니다|한다|하자|하세요|하고|할게|해|하기|됨)?"
_OMIT = (
    re.compile(r"(?P<names>.+?)\s*(?:구현|제작)(?:을|은)?\s*(?:하지\s*(?:마세요|말아\s*줘|마|말고)|할\s*필요(?:가)?\s*(?:없어(?:요)?|없습니다|없다|없음))"),
    re.compile(r"(?P<names>.+?)\s*(?:(?:구현|검수)\s*(?:대상|범위)?에서\s*)?제외" + _KO_END),
    re.compile(r"(?P<names>.+?)\s*(?:이미\s*)?cms(?:가|에서|의)?\s*(?:담당|제공|구성)"
               r"(?:한다|합니다|해|함|이다|입니다|되어\s*있어(?:요)?|됨)?"),
    re.compile(r"cms(?:가|에서)\s*(?P<names>.+?)\s*(?:담당|제공|구성)(?:한다|합니다|해|함)"),
    re.compile(r"(?:the )?cms (?:provides|handles|owns) (?P<names>.+)"),
    re.compile(r"(?:please\s+)?(?:do not implement|don['’]t implement|exclude|omit|skip)\s+(?P<names>.+)"),
    re.compile(r"(?P<names>.+?)\s+(?:is|are)\s+(?:provided|handled|owned) by (?:the )?cms"),
)
_KEEP = (
    re.compile(r"(?P<names>.+?)\s*제외하지\s*(?:마세요|마|말아\s*줘|말고)"),
    re.compile(r"(?P<names>.+?)\s*(?:반드시\s*|꼭\s*)?(?:포함|구현)" + _KO_END),
    re.compile(r"(?:please\s+)?(?:do not exclude|don['’]t exclude|keep|include|implement)\s+(?P<names>.+)"),
)
_SUSPICIOUS = re.compile(r"제외|구현\s*(?:하지|할\s*필요)|(?:\b(?:omit|skip|exclude|exclud\w*)\b|\b(?:do not|don['’]t)\s+implement)|cms\s*(?:담당|소관|가\s*담당|가\s*제공|에서\s*제공)")
_BOUNDARY = re.compile(r"[.!;。！；\n]+|,\s*(?=(?:나머지|그\s*외|다만|그러나|but\b|otherwise\b|(?:please\s+)?(?:keep|include|implement)\b))")
_PROTECTED = {".git", ".gargli", ".golem"}
_VISUAL_CHECK = re.compile(
    r"(?:^|[^\w]|_)(?:visual|screenshot|layout|pixel|css|publishing)(?=$|[^\w]|_)"
    r"|스크린샷|픽셀|시각\s*(?:비교|회귀|검사)|(?:시안|디자인|레이아웃|화면)\s*(?:과\s*)?(?:비교|일치|오차|차이)"
    r"|퍼블리싱|레이아웃", re.I
)


def _key(value):
    return "".join(unicodedata.normalize("NFKC", value).casefold().split())


def _region_aliases(regions):
    known = {}
    labels = {}
    for region in regions:
        names = [region["id"], region["label"], *region["aliases"]]
        keys = {_key(name) for name in names}
        for group in _SHELL_ALIASES:
            if keys & {_key(name) for name in group}:
                names.extend(group)
        labels[region["id"]] = list(dict.fromkeys(names))
        for name in names:
            key = _key(name)
            if key in known and known[key] != region["id"]:
                raise ValueError("DESIGN_SCOPE_REVIEW_REQUIRED: ambiguous region alias: " + name)
            known[key] = region["id"]
    # A prompt may explicitly exclude a stock shell that this design does not have.
    for group in _SHELL_ALIASES:
        if not any(_key(name) in known for name in group):
            known.update({_key(name): None for name in group})
    return known, labels


def _mentions(text, names):
    """Bounded words; do not confuse 'login page' with 'login pageant' or 'submenu'."""
    for name in names:
        pattern = r"(?<![\w])" + r"\s*".join(map(re.escape, name.split()))
        if re.search(pattern + r"(?=$|[^\w]|[은는이가을를와과](?:\s|$))", text, re.I):
            return True
    return False


def _name_list(text, aliases):
    def single(raw):
        token = raw.strip(" \t\"'`“”‘’")
        key = _key(token)
        if key not in aliases:
            key = _PARTICLE.sub("", key)
        if key not in aliases:
            # Allow a descriptive introducer only before a complete known name.
            plain = re.sub(r"^(?:(?:시안|목업)(?:의|에 있는)\s+)?(?:(?:가안|임시|예시)\s+)?", "", token)
            plain = re.sub(r"^(?:the )?(?:(?:mock|placeholder) )?", "", plain)
            key = _key(plain)
            if key not in aliases:
                key = _PARTICLE.sub("", key)
        return (token, aliases[key]) if key in aliases else None

    exact = single(text)
    if exact:
        return [exact]
    return [single(p) for p in _LIST_SEPARATOR.split(text)]


def _decisions(prompt, regions):
    aliases, labels = _region_aliases(regions)
    omitted, kept, absent = {}, set(), []
    for original in _BOUNDARY.split(unicodedata.normalize("NFKC", prompt).casefold()):
        clause = " ".join(original.split()).strip(", ")
        if not clause:
            continue
        clause = _CONTEXT.sub("", clause)
        # Remainder text, conditions and quoted propositions are not directives.
        if not clause:
            continue
        for patterns, removing in ((_KEEP, False), (_OMIT, True)):
            matched = next((m for p in patterns if (m := p.fullmatch(clause))), None)
            if matched:
                names = _name_list(matched["names"], aliases)
                if not all(names):
                    if removing or _SUSPICIOUS.search(clause):
                        raise ValueError("DESIGN_SCOPE_REVIEW_REQUIRED: unresolved design exclusion: " + original[:240])
                    # A longer or qualified positive clause can cancel an earlier exclusion.
                    for key, options in labels.items():
                        if _mentions(matched["names"], options):
                            kept.add(key)
                    break
                for name, key in names:
                    if key is None:
                        if removing:
                            absent.append(name)
                    elif removing:
                        omitted[key] = clause
                    else:
                        kept.add(key)
                break
        else:
            ownership = ("cms" in clause and re.search(r"담당|제공|소관|responsib\w*|handl\w*|provide\w*|own\w*", clause)
                         and any(_mentions(clause, options) for options in labels.values()))
            if ownership or _SUSPICIOUS.search(clause):
                raise ValueError("DESIGN_SCOPE_REVIEW_REQUIRED: clarify the region and scope: " + original[:240])
    if kept & omitted.keys():
        raise ValueError("DESIGN_SCOPE_REVIEW_REQUIRED: conflicting design instructions: "
                         + ", ".join(sorted(kept & omitted.keys())))
    return omitted, list(dict.fromkeys(absent)), labels


def _path(value, allowed, opposite, purpose):
    path = Path(inputs.word(value))
    if (path.is_absolute() or not path.parts or path.as_posix() != value
            or any(part in _PROTECTED | {".."} for part in path.parts)
            or not any(path.is_relative_to(p) for p in allowed)
            or any(path.is_relative_to(p) or Path(p).is_relative_to(path) for p in opposite)):
        raise ValueError(f"design {purpose} must be a canonical path exclusively in its designated inventory")
    return value


def _source(root, name, limit):
    try:
        with _open_input(root, name) as stream:
            blob = stream.read(limit + 1)
    except OSError as exc:
        raise ValueError(f"DESIGN_SOURCE_REQUIRED: cannot open {name}") from exc
    if not blob or len(blob) > limit:
        raise ValueError(f"DESIGN_SOURCE_REQUIRED: {name} is empty or exceeds {limit} bytes")
    return blob


def _identifier(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError("design id must be 1–80 letters, digits, hyphens, underscores or dots")
    return value


def _label(value):
    if len(inputs.word(value)) > 240:
        raise ValueError("design label, alias or selector exceeds 240 characters")
    return value


def _content_surface(surface, regions, omitted):
    """Validate the geometry roots and resolve only explicitly excluded landmarks."""
    inputs.fields(surface, ("reference_selector", "target_selector", "preserve_regions"), ("absent_regions",))
    for side in ("reference_selector", "target_selector"):
        selector = _label(surface[side]).strip()
        if not _SURFACE_PATH.fullmatch(selector) or selector.casefold() == "html":
            raise ValueError("content_surface needs one bounded CSS element path per side")
    ids = inputs.strings(surface["preserve_regions"])
    if len(ids) > 64:
        raise ValueError("content_surface can preserve at most 64 excluded regions")
    for key in ids:
        if _identifier(key) not in omitted:
            raise ValueError("content_surface requires an explicitly excluded region: " + key)
        for side in ("reference_selector", "target_selector"):
            paths = [s.strip() for s in regions[key].get(side, "").split(",")]
            if any(not _SURFACE_PATH.fullmatch(s) or _DOCUMENT_PATH.fullmatch(s) for s in paths):
                raise ValueError("content_surface requires bounded CSS selectors on both sides of " + key)
    preserved = set(ids)
    if "absent_regions" in surface:
        absence = surface["absent_regions"]
        inputs.fields(absence, (), ("reference", "target"))
        if not absence:
            raise ValueError("absent_regions needs a reference or target list")
        already_absent = set()
        for keys in absence.values():
            missing = set(inputs.strings(keys))
            if not missing <= preserved or missing & already_absent:
                raise ValueError("an absent region must be preserved and absent on only one side")
            already_absent.update(missing)
    return preserved


def _regions(raw, *, discovered):
    if not isinstance(raw, list) or not 1 <= len(raw) <= 64:
        raise ValueError("expected 1–64 design regions")
    result = {}
    for region in raw:
        options = ("reference_selector", "target_selector", "present", "surface_root")
        inputs.fields(region, ("id", "label", "aliases"), (*options, "presence") if discovered else options)
        if "presence" in region and (region["presence"] != "runtime" or region.get("present") is False
                                     or "reference_selector" not in region):
            raise ValueError("runtime landmarks require potential scoped selectors")
        key = _identifier(region["id"])
        _label(region["label"])
        if len(inputs.strings(region["aliases"], empty=True)) > 32:
            raise ValueError("too many aliases for a design region")
        for name in region["aliases"]:
            _label(name)
        if key in result or type(region.get("present", True)) is not bool:
            raise ValueError("invalid or duplicate design region")
        if ("reference_selector" in region) != ("target_selector" in region):
            raise ValueError("design region needs both comparison selectors")
        if "reference_selector" in region:
            if region.get("present") is False:
                raise ValueError("absent design regions cannot select content")
            for field in ("reference_selector", "target_selector"):
                selector = _label(region[field])
                if any(part.strip().casefold() in ("body", "html", ":root", "*") for part in selector.split(",")):
                    raise ValueError("whole-document selectors cannot mask retained design content")
        if "surface_root" in region:
            surface = region["surface_root"]
            inputs.fields(surface, ("reference_selector", "target_selector"))
            _label(surface["reference_selector"])
            _label(surface["target_selector"])
        result[key] = region
    return result


def _requirement_rows(requirements, checker, manifest_cases, cases, items, all_ids):
    """Group only explicitly mapped, retained observations; keep every other row mandatory."""
    if not isinstance(requirements, list) or not 1 <= len(requirements) <= 256:
        raise ValueError("expected 1–256 reviewed design requirements")
    declared = {case["id"] for case in manifest_cases}
    retained = {case["id"]: case for case in cases}
    parents = set()
    owner_by_child = {}
    parent_items = {}
    for requirement in requirements:
        inputs.fields(requirement, ("id", "states"))
        parent = _identifier(requirement["id"])
        if parent in parents or parent in all_ids:
            raise ValueError("design requirement ID collides with another requirement or case: " + parent)
        parents.add(parent)
        states = requirement["states"]
        if not isinstance(states, list) or not 1 <= len(states) <= 256:
            raise ValueError("expected 1–256 required states for " + parent)
        regions, labels = set(), set()
        for state in states:
            inputs.fields(state, ("case", "kind"), ("keys",))
            child = _identifier(state["case"])
            if child not in declared or child not in retained:
                raise ValueError("required state needs an explicitly declared, retained design case: " + child)
            if child in owner_by_child:
                raise ValueError("design case belongs to more than one required state: " + child)
            if state["kind"] not in ("screen", "keyboard", "a4"):
                raise ValueError("expected screen, keyboard or a4 evidence for " + child)
            if "keys" in state:
                keys = state["keys"]
                if (state["kind"] != "keyboard" or not isinstance(keys, list) or not 1 <= len(keys) <= 32
                        or any(not isinstance(k, str) or k not in _NAVIGATION_KEYS for k in keys)):
                    raise ValueError("expected 1–32 reviewed navigation keys for a keyboard state: " + child)
            case = retained[child]
            if "toggle_count" in case:
                raise ValueError("toggle_count requires a separate native design case: " + child)
            if "state" not in case:
                raise ValueError("required design case needs an explicit state label: " + child)
            label = unicodedata.normalize("NFC", case["state"]).strip()
            if label in labels:
                raise ValueError("duplicate state label within design requirement " + parent + ": " + label)
            labels.add(label)
            regions.add(case["region"])
            owner_by_child[child] = parent
        if len(regions) != 1:
            raise ValueError("all states of a design requirement must share one retained region: " + parent)
        parent_items[parent] = {"id": parent, "checker": checker, "case": parent,
                                "basis": f"Reviewed design manifest · {parent}",
                                "expectation": f"Match the scoped design in all {len(states)} required states.",
                                "evidence_requirements": ["case_result"]}

    result = []
    for item in items:
        parent = owner_by_child.get(item["case"])
        if parent is None:
            result.append(item)
        elif parent in parent_items:
            result.append(parent_items.pop(parent))
    return result


def compile_scope(root, config):
    """Derive mandatory rows from trusted source files, independent of the submitted checklist."""
    from .design_browser import validate_options

    baseline, target = config["baseline"], config["target"]
    definition = config["design"]
    if not isinstance(definition, dict):
        raise ValueError("DESIGN_SOURCE_REQUIRED: expected a design configuration object")
    discover = "reference_root" in definition or "target_root" in definition
    if discover:
        inputs.fields(definition, ("request", "reference_root", "target_root"), ("external_checker",))
        _path(definition["reference_root"], baseline, target, "reference_root")
        _path(definition["target_root"], target, baseline, "target_root")
    else:
        inputs.fields(definition, ("request", "manifest"), ("external_checker", "state_checker"))
    checker = definition.get("external_checker", _RESERVED)
    state_checker = None
    if "state_checker" in definition:
        state_checker = inputs.word(definition["state_checker"])
        if state_checker == _RESERVED or "external_checker" in definition:
            raise ValueError("design.state_checker needs a distinct local checker for reviewed requirements")
    request_file = _path(definition["request"], baseline, target, "request")
    prompt_bytes = _source(root, request_file, _MAX_PROMPT_BYTES)
    prompt = prompt_bytes.decode("utf-8-sig")
    if not prompt.strip() or "\0" in prompt:
        raise ValueError("DESIGN_SOURCE_REQUIRED: expected nonempty original request text")
    if discover:
        from .design_inventory import discover_manifest
        manifest, linked_pages = discover_manifest(root, definition)
        manifest_sha256 = inputs.digest([manifest, linked_pages])
    else:
        manifest_file = _path(definition["manifest"], baseline, target, "manifest")
        manifest_bytes = _source(root, manifest_file, _MAX_MANIFEST_BYTES)
        manifest = json.loads(manifest_bytes, object_pairs_hook=inputs._unique, parse_constant=inputs.invalid_constant)
        manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
    inputs.fields(manifest, ("regions", "cases"), ("bindings", "requirements"))
    if ("requirements" in manifest) != (state_checker is not None):
        raise ValueError("design requirements and design.state_checker must be selected together")
    regions = _regions(manifest["regions"], discovered=discover)
    omitted, absent, names = _decisions(prompt, regions.values())
    bindings = manifest.get("bindings", [])
    if not isinstance(bindings, list) or len(bindings) > 256:
        raise ValueError("expected up to 256 trusted checker bindings")
    bound = set()
    for binding in bindings:
        inputs.fields(binding, ("checker", "case", "region"))
        pair = inputs.word(binding["checker"]), inputs.word(binding["case"])
        if pair in bound or pair[0] in (_RESERVED, checker, state_checker) or _identifier(binding["region"]) not in regions:
            raise ValueError("invalid or duplicate design checker binding")
        bound.add(pair)
    raw = manifest["cases"]
    if not isinstance(raw, list) or not 1 <= len(raw) <= 256:
        raise ValueError("expected 1–256 design comparison cases")
    if not discover:
        from .design_surfaces import ensure_surfaces
        raw = ensure_surfaces(root, raw, regions, baseline, excluded_ids=omitted)
    excluded = []
    region_masks = []
    for key, instruction in omitted.items():
        region = regions[key]
        excluded.append({"id": key, "label": region["label"], "instruction": instruction,
                         "present": None if "presence" in region else region.get("present", True)})
        if "presence" in region:
            excluded[-1]["presence"] = region["presence"]
        if "reference_selector" in region:
            region_masks.append((key, {part: region[part] for part in ("reference_selector", "target_selector")}))
        elif region.get("present") is False:
            # A shell can be absent from the prototype and already contributed by
            # the host in the submitted page. Mask only its named product landmark.
            from .design_inventory import SHELL
            for shell_id, (label, aliases, selector) in SHELL.items():
                if {_key(s) for s in names[key]} & {_key(s) for s in [shell_id, label, *aliases]}:
                    region_masks.append((key, {"target_selector": selector}))
    masks = [mask for _, mask in region_masks]
    # Preserve all names of explicitly excluded regions for the post-run
    # evidence check, including an explicitly named shell absent from the design.
    excluded_aliases = {key: names[key] for key in omitted}
    shell_names = {_key(name): group[0] for group in _SHELL_ALIASES for name in group}
    for token in absent:
        group_id = _name_list(token, shell_names)[0][1]
        group = next(group for group in _SHELL_ALIASES if group[0] == group_id)
        excluded_aliases[group_id] = list(group)
    cases, items, excluded_cases = [], [], []
    seen, covered, references = set(), set(), set()
    target_regions = {}
    case_options = ("actions", "max_changed_fraction", "geometry_tolerance_px", "screen", "state", "toggle_count")
    if not discover:
        case_options += ("content_surface",)
    for case in raw:
        inputs.fields(case, ("id", "region", "reference", "target", "reference_selector", "target_selector", "viewport"),
                      case_options)
        key, owner = _identifier(case["id"]), _identifier(case["region"])
        if key in seen or owner not in regions or not regions[owner].get("present", True):
            raise ValueError("duplicate design case or invalid owning region: " + key)
        seen.add(key)
        covered.add(owner)
        reference = _path(case["reference"], baseline, target, "reference")
        doc = _path(case["target"], target, baseline, "target")
        target_regions.setdefault(doc, set()).add(owner)
        if reference not in references:
            try:
                with _open_input(root, reference) as handle:
                    if not handle.read(1):
                        raise ValueError("DESIGN_SOURCE_REQUIRED: empty reference: " + reference)
            except OSError as exc:
                raise ValueError("DESIGN_SOURCE_REQUIRED: cannot open reference: " + reference) from exc
            references.add(reference)
        if Path(reference).suffix.casefold() not in {".html", ".htm"}:
            raise ValueError("design reference must be an HTML document")
        for part in ("reference_selector", "target_selector", "state", "screen"):
            if part in case:
                _label(case[part])
        viewport = case["viewport"]
        inputs.fields(viewport, ("width", "height"))
        if any(type(n) is not int or not 1 <= n <= inputs.MAX_VIEWPORT for n in viewport.values()):
            raise ValueError("invalid design viewport")
        validate_options(case)
        preserve = _content_surface(case["content_surface"], regions, omitted) if "content_surface" in case else ()
        if owner in omitted:
            excluded_cases.append(key)
            continue
        label = regions[owner]["label"]
        scoped_masks = masks
        if preserve:
            scoped_masks = [dict(mask, preserve_layout=True, region_id=key) if key in preserve else mask
                            for key, mask in region_masks]
        if discover and "login-page" in omitted:
            scoped_masks = masks + [{"reference_selector": selector, "target_selector": selector}
                                    for selector in linked_pages.get(reference, ())]
        cases.append({**case, "excluded_regions": scoped_masks})
        items.append({"id": "design:" + key, "checker": checker, "case": key,
                      "basis": f"{reference} · {case['reference_selector']}",
                      "expectation": (f"{label} · {case.get('screen', key)} / {case.get('state', 'default')} "
                                      f"({viewport['width']}×{viewport['height']}): match the scoped design."),
                      "evidence_requirements": ["case_result"]})
    missing = {key for key, region in regions.items() if region.get("present", True) and "presence" not in region} - covered
    if missing:
        raise ValueError("DESIGN_COVERAGE_REQUIRED: missing region comparison: " + ", ".join(sorted(missing)))
    if not items:
        raise ValueError("DESIGN_SCOPE_REVIEW_REQUIRED: no in-scope design comparisons remain")
    exclusive_pages = {doc: next(iter(owners)) for doc, owners in target_regions.items() if len(owners) == 1}
    grouped = {}
    if state_checker is not None:
        requirements = manifest["requirements"]
        items = _requirement_rows(requirements, state_checker, manifest["cases"], cases, items, seen)
        grouped["requirements"] = requirements
    return {**grouped, "items": items, "cases": cases, "exclusive_pages": exclusive_pages, "excluded_aliases": excluded_aliases, "excluded": excluded, "excluded_cases": excluded_cases,
            "unmatched_exclusions": absent, "regions": names, "request_sha256": hashlib.sha256(prompt_bytes).hexdigest(),
            "manifest_sha256": manifest_sha256, "bindings": bindings}


def excluded_item(item, scope):
    """Route caller-authored checks; a mixed unscoped requirement must be split rather than lost."""
    region = item.get("design_region")
    bound = False
    for binding in scope.get("bindings", ()):
        if (binding["checker"], binding["case"]) == (item["checker"], item["case"]):
            if region is not None and region != binding["region"]:
                raise ValueError("DESIGN_SCOPE_REVIEW_REQUIRED: design_region conflicts with trusted checker binding")
            region = binding["region"]
            bound = True
            break
    if region is not None and region not in scope["regions"]:
        raise ValueError("DESIGN_SCOPE_REVIEW_REQUIRED: unknown design_region: " + str(region))
    excluded = {e["id"] for e in scope["excluded"]}
    text = unicodedata.normalize("NFKC", " ".join(item.get(k, "") for k in ("id", "case", "expectation"))).casefold()
    if region in excluded:
        if not bound and any(key not in excluded and _mentions(text, names)
                             for key, names in scope["regions"].items()):
            raise ValueError(f"DESIGN_SCOPE_REVIEW_REQUIRED: split the retained and excluded requirements in {item['id']}")
        target = item.get("browser", {}).get("target")
        if not (bound or _mentions(text, scope["regions"][region]) or scope["exclusive_pages"].get(target) == region):
            raise ValueError(f"DESIGN_SCOPE_REVIEW_REQUIRED: {item['id']} has no evidence for excluded "
                             f"design_region {region}; split the check or add its reviewed checker binding")
        return "explicitly excluded design_region: " + region
    if item["checker"] == _RESERVED and item["case"] in scope["excluded_cases"]:
        return "explicitly excluded design case: " + item["case"]
    if any(e["present"] is not False for e in scope["excluded"]):
        # A native Playwright reference compares the entire original viewport. A
        # region tag cannot crop that viewport or prove that a legacy visual
        # reporter honored the prompt. Move this view/state into the trusted
        # design cases and keep separate feature checks in the agent checklist.
        full_reference = "reference" in item.get("browser", {}) or "screenshot" in item.get("evidence_requirements", ())
        if full_reference or _VISUAL_CHECK.search(text):
            raise ValueError(f"DESIGN_SCOPED_COMPARISON_REQUIRED: {item['id']}: move this visual comparison "
                             "to the scoped design cases or remove the duplicate visual check")
    target = item.get("browser", {}).get("target")
    page_region = scope["exclusive_pages"].get(target)
    if page_region in excluded:
        raise ValueError(f"DESIGN_SCOPE_REVIEW_REQUIRED: split {item['id']}; its browser target belongs to {page_region}")
    for key, aliases in scope["excluded_aliases"].items():
        if _mentions(text, aliases):
            raise ValueError(f"DESIGN_SCOPE_REVIEW_REQUIRED: tag or split {item['id']}; it refers to {key}")
    return None


def check_dispatch(original_items, accepted_items, scope, specs):
    """A fixed operator command may execute its whole suite before filtering its output."""
    excluded_regions = {entry["id"] for entry in scope["excluded"]}
    retained_ids = {item["id"] for item in accepted_items}
    shell_checkers = {item["checker"] for item in original_items if item["id"] not in retained_ids}
    shell_checkers.update(binding["checker"] for binding in scope.get("bindings", ())
                          if binding["region"] in excluded_regions)
    retained_checkers = {item["checker"] for item in accepted_items}
    commands = {tuple(specs[key]["argv"]) for key in shell_checkers if key in specs}
    for key in sorted(retained_checkers):
        spec = specs.get(key)
        if spec and tuple(spec["argv"]) in commands and spec.get("case_selection") != "requested-v1":
            raise ValueError(f"DESIGN_CHECKER_SPLIT_REQUIRED: {key} has one fixed command for retained and "
                             "excluded cases; configure separate commands or a reviewed requested-v1 checker")


def guard_observations(cases, excluded_aliases):
    """Keep a legacy checker’s out-of-scope observations out of product repair feedback.

    Its receipt continues to identify the original stdout bytes. A conflicting
    checker result needs operator review before it can score or direct a repair.
    """
    if not excluded_aliases:
        return
    for case, result in cases.items():
        unscoped_visual = (
            any(key in result for key in ("visual_evidence", "layout_evidence", "visual_evidence_issue", "layout_evidence_issue"))
            or "reference_sha256" in result.get("browser_evidence", {})
            or "pixel_difference_fraction" in result.get("progress_metrics", {})
            or {"changedPct", "meanChannelError"} <= result.get("progress_metrics", {}).keys()
        )
        problem = unicodedata.normalize("NFKC", result.get("observed", "")).casefold()
        scope_conflict = result["status"] != "PASS" and any(_mentions(problem, terms)
                                                            for terms in excluded_aliases.values())
        if unscoped_visual or scope_conflict:
            cases[case] = {"status": "UNVERIFIED", "code": "CHECKER_ERROR",
                           "observed": "The checker reported a visual comparison outside the scoped design adapter "
                                       "or a failure referring to an excluded region. Review and split the checker.",
                           "evidence": result.get("evidence", "")}
