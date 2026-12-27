"""Validate the operator configuration and fingerprint the declared inputs."""
from contextlib import ExitStack, contextmanager, nullcontext
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON field: {key}")
        obj[key] = value
    return obj


def load(path):
    with Path(path).open("rb") as src:
        data = src.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("JSON exceeds 1 MiB")
    return json.loads(data, object_pairs_hook=_unique, parse_constant=invalid_constant)


def invalid_constant(value):
    raise ValueError(f"invalid JSON number: {value}")


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def fields(value, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys() <= set(required) | set(optional):
        raise ValueError(f"expected fields {sorted(required)}, optional {sorted(optional)}")


def word(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 4096 or '\0' in value:
        raise ValueError("expected non-empty bounded text")
    return value


def strings(value, empty=False):
    if not isinstance(value, list) or (not value and not empty) or len(value) > 256:
        raise ValueError("expected a bounded list of strings")
    for item in value:
        word(item)
    if len(value) != len(set(value)):
        raise ValueError("duplicate list entry")
    return value


@contextmanager
def _directory(path, parent=None):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def inventory(root, paths, *, selected_files=None, copy_to=None):
    """Hash declared inputs, optionally copying the same reads into a fresh private directory."""
    entries = {}
    total = 0
    if copy_to is not None:
        copy_to = Path(copy_to)
        if copy_to.is_symlink() or not copy_to.is_dir() or any(copy_to.iterdir()):
            raise ValueError("inventory copy needs a fresh empty directory")

    def visit(parent, relative):
        nonlocal total
        key = relative.as_posix()
        if relative.name in {".git", ".golem", ".gargli"}:
            raise ValueError(f"protected directory inside inventory: {key}")
        if key in entries:
            return
        if len(entries) >= 20000:
            raise ValueError("inventory exceeds 20000 entries")
        mode = os.stat(relative.name, dir_fd=parent, follow_symlinks=False).st_mode
        destination = copy_to / relative if copy_to is not None else None
        if stat.S_ISDIR(mode):
            entries[key] = ["directory"]
            with _directory(relative.name, parent) as directory:
                if destination is not None:
                    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
                with os.scandir(directory) as children:
                    for child in children:
                        visit(directory, relative / child.name)
        elif stat.S_ISREG(mode):
            h = hashlib.sha256()
            fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, "rb") as src:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise ValueError(f"invalid file: {key}")
                if destination is not None:
                    if st.st_mode & (stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX):
                        raise ValueError(f"cannot copy privileged or sticky file: {key}")
                    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with (destination.open("xb") if destination is not None else nullcontext()) as out:
                    for chunk in iter(lambda: src.read(131072), b""):
                        total += len(chunk)
                        if total > 256 * 1024**2:
                            raise ValueError("inventory exceeds 256 MiB")
                        h.update(chunk)
                        if out is not None:
                            out.write(chunk)
                    if out is not None:
                        out.flush()
                        os.fchmod(out.fileno(), stat.S_IMODE(st.st_mode))
                        os.fsync(out.fileno())
            signature = h.hexdigest()
            entries[key] = ["file", stat.S_IMODE(st.st_mode), signature]
            if selected_files is not None and key in selected_files:
                selected_files[key] = signature
        else:
            raise ValueError(f"links and special files are unsupported: {key}")

    with _directory(root) as root_fd:
        for name in strings(paths):
            relative = Path(name)
            if relative.is_absolute() or not relative.parts or any(
                    p in {"..", ".git", ".golem", ".gargli"} for p in relative.parts):
                raise ValueError(f"expected an explicit relative inventory path: {name}")
            if copy_to is not None and copy_to.resolve().is_relative_to(root.resolve() / relative):
                raise ValueError("cannot copy an inventory into itself")
            with ExitStack() as stack:
                parent = root_fd
                for part in relative.parts[:-1]:
                    if stat.S_ISLNK(os.stat(part, dir_fd=parent, follow_symlinks=False).st_mode):
                        raise ValueError(f"symlink inventory path: {name}")
                    parent = stack.enter_context(_directory(part, parent))
                visit(parent, relative)
    return digest(entries)


def settings(path):
    from .adapters import validate_checker
    from . import design_components

    config = load(path)
    fields(config, ("task", "root", "target", "baseline", "environment", "checkers"), ("repair", "preflight", "design", "project_scope"))
    if config.get("project_scope", "mixed") not in ("ui", "mixed", "api-only"):
        raise ValueError("project_scope must be ui, mixed or api-only")
    if "design" in config and config.get("project_scope") == "api-only":
        raise ValueError("Conflicting design and api-only scopes")
    if "preflight" in config:
        from .preflight import validate_policy
        validate_policy(config["preflight"])
    if "repair" in config:
        from .progress import repair_policy
        if not isinstance(config["repair"], dict):
            raise ValueError("repair must be a policy object")
        repair_policy(config["repair"])
    root = (Path(path).absolute().parent / word(config["root"])).resolve()
    for key in ("task", "environment"):
        word(config[key])
    for key in ("target", "baseline"):
        strings(config[key])
    if not isinstance(config["checkers"], dict) or len(config["checkers"]) > 32:
        raise ValueError("expected up to 32 configured checkers")
    specs = {}
    for key, spec in config["checkers"].items():
        word(key)
        fields(spec, ("format", "argv", "version", "target_mode"),
               ("timeout_seconds", "progress_metrics", "review_files", "layout_diagnostics", "service_binding", "case_selection"))
        word(spec["version"])
        if "review_files" in spec:
            for file in strings(spec["review_files"]):
                relative = Path(file)
                if (not relative.parts or relative.is_absolute() or relative.as_posix() != file
                        or ".." in relative.parts):
                    raise ValueError("review_files must name canonical project-relative files")
        if spec["target_mode"] not in ("local-process", "external-service"):
            raise ValueError("unknown target_mode")
        validate_checker(spec)
        if key == "gargli-design":
            raise ValueError("gargli-design is reserved for source-based comparisons")
        specs[key] = spec.copy()
    design = config.get("design")
    if isinstance(design, dict) and "state_checker" in design:
        checker = word(design["state_checker"])
        spec = specs.get(checker, {})
        if ("external_checker" in design or spec.get("target_mode") != "local-process"
                or spec.get("format") != "cases-json"):
            raise ValueError("design.state_checker requires a trusted local-process cases-json checker")
    if isinstance(design, dict) and "external_checker" in design:
        checker = word(design["external_checker"])
        spec = specs.get(checker, {})
        if (spec.get("target_mode") != "external-service" or spec.get("format") != "cases-json"
                or spec.get("service_binding", {}).get("environment") != config["environment"]):
            raise ValueError("design.external_checker requires a configured cases-json external-service "
                             "checker with a service_binding for this environment")
    for key, spec in specs.items():
        binding = spec.get("service_binding", {})
        if "component_set" not in binding:
            continue
        selected_design = isinstance(design, dict) and design.get("external_checker") == key
        if design_components.business_cases(spec):
            if selected_design or binding["environment"] != config["environment"]:
                raise ValueError("Business component sets need their own checker in the registered environment.")
        elif not selected_design:
            raise ValueError("A component set is restricted to the selected deployed design checker.")
    return config, root, specs


def check_file_arguments(argv, root, baselines, *, review_files=()):
    """Directly named project files must be registered as checker inputs."""
    files = []
    for arg in argv[1:]:
        value = arg.partition("=")[2] if arg.startswith("--") and "=" in arg else arg
        candidate = root / value
        try:
            mode = candidate.stat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as exc:
            if exc.errno == errno.ENAMETOOLONG:
                continue  # Not an existing file argument on this system.
            raise
        if stat.S_ISREG(mode) and candidate.is_relative_to(root):
            file = candidate.resolve()
            if file != candidate.absolute() or not any(file.is_relative_to(b) for b in baselines):
                raise ValueError(f"checker file missing from baseline or linked: {arg}")
            files.append(file.relative_to(root).as_posix())
    for file in review_files:
        selected = root / file
        if (not any(selected.is_relative_to(b) for b in baselines)
                or selected.resolve() != selected or not selected.is_file()):
            raise ValueError(f"review_files entry must be a regular unlinked baseline file: {file}")
        files.append(file)
    return files


def programs(specs, root):
    identities = {}
    for key, spec in specs.items():
        command = spec["argv"][0]
        if "/" in command:
            binary = root / command
        else:
            found = shutil.which(command)
            if not found:
                identities[key] = None
                continue
            binary = Path(found)
        if not binary.is_file() or not os.access(binary, os.X_OK):
            identities[key] = None
            continue
        # A venv interpreter and its base Python often share bytes and inode.
        # Keep the command's invocation path as well as the resolved fingerprint.
        invocation = binary.absolute()
        real = invocation.resolve(strict=True)
        with real.open("rb") as stream:
            signature = hashlib.file_digest(stream, "sha256").hexdigest()
        identities[key] = [str(invocation), str(real), signature]
    return identities


MAX_VIEWPORT = 4096


def browser_descriptor(value):
    fields(value, ("screen", "state", "viewport", "target"), ("reference",))
    for key in ("screen", "state"):
        word(value[key])
    viewport = value["viewport"]
    fields(viewport, ("width", "height"))
    if any(type(n) is not int or not 1 <= n <= MAX_VIEWPORT for n in viewport.values()):
        raise ValueError(f"viewport dimensions must be integers between 1 and {MAX_VIEWPORT}")
    for key in ("target", "reference"):
        if key not in value:
            continue
        path = Path(word(value[key]))
        if (path.is_absolute() or not path.parts or path.as_posix() != value[key]
                or any(p in {"..", ".git", ".golem", ".gargli"} for p in path.parts)):
            raise ValueError(f"browser {key} needs a canonical relative project path")
        if key == "reference" and path.suffix.lower() != ".png":
            raise ValueError("visual reference must be a PNG")


def browser_scope(items, target, baseline):
    """Bind each model-selected file to its operator-designated inventory."""
    for item in items:
        if "browser" not in item:
            continue
        view = item["browser"]
        for key, allowed, other in (("target", target, baseline), ("reference", baseline, target)):
            if key not in view:
                continue
            file = Path(view[key])
            if (not any(file.is_relative_to(root) for root in allowed)
                    or any(file.is_relative_to(root) or Path(root).is_relative_to(file) for root in other)):
                raise ValueError(f"browser {key} must belong exclusively to its declared inventory")


def checklist(value):
    fields(value, ("request", "include", "exclude", "items"))
    word(value["request"])
    strings(value["include"])
    strings(value["exclude"], empty=True)
    if set(value["include"]) & set(value["exclude"]):
        raise ValueError("overlapping scope")
    items = value["items"]
    if not isinstance(items, list) or len(items) > 256:
        raise ValueError("expected up to 256 checklist items")
    ids = set()
    views = {}
    for item in items:
        fields(item, ("id", "expectation", "basis", "checker", "case", "evidence_requirements"), ("browser", "design_region"))
        if "design_region" in item:
            word(item["design_region"])
        for name in ("id", "expectation", "basis", "checker", "case"):
            word(item[name])
        strings(item["evidence_requirements"])
        if item["id"] in ids:
            raise ValueError(f"duplicate item ID: {item['id']}")
        ids.add(item["id"])
        if "browser" in item:
            browser_descriptor(item["browser"])
        case = item["checker"], item["case"]
        view = item.get("browser")
        if views.setdefault(case, view) != view:
            raise ValueError("one checker case cannot represent different browser observations")
    return value


def tool_error(exc):
    code = getattr(exc, "code", type(exc).__name__)
    result = {"error": code, "detail": str(exc), "next_action": "stop"}
    design_action = str(exc).partition(":")[0]
    if isinstance(exc, ValueError) and design_action in {
        "DESIGN_SOURCE_REQUIRED", "DESIGN_REFERENCE_REQUIRED", "DESIGN_COVERAGE_REQUIRED",
        "DESIGN_SCOPE_REVIEW_REQUIRED", "DESIGN_SCOPED_COMPARISON_REQUIRED", "DESIGN_CHECKER_SPLIT_REQUIRED",
    }:
        result.update(error=design_action, next_action={
            "DESIGN_SOURCE_REQUIRED": "provide_design_sources",
            "DESIGN_REFERENCE_REQUIRED": "provide_design_sources",
            "DESIGN_COVERAGE_REQUIRED": "complete_checklist",
            "DESIGN_SCOPE_REVIEW_REQUIRED": "review_scope",
            "DESIGN_SCOPED_COMPARISON_REQUIRED": "complete_checklist",
            "DESIGN_CHECKER_SPLIT_REQUIRED": "complete_checklist",
        }[design_action])
    if code == "TIME_BUDGET" and getattr(exc, "details", None):
        result["time_budget"] = exc.details
    return result
