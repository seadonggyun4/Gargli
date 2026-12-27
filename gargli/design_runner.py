"""Run a batch of immutable design observations through the normal checker budget."""
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import sys
import tempfile
import time

from . import adapters, design_previews, inputs

CHECKER = "gargli-design"


def runtime_identity(*, external=False, states=False):
    """Bind a design contract to the measuring code and browser driver it reviewed."""
    package = Path(__file__).parent
    modules = ("design_axes", "design_browser", "design_content", "design_controls", "design_inventory", "design_scope", "design_stability", "design_styles", "design_surfaces", "design_toggles",
               "design_previews", "design_runner", "design_worker", "png", "visual")
    if external:
        modules += ("adapters", "design_live", "design_external", "design_components")
    if states:
        modules += ("adapters", "control_effects", "control_form_browser", "control_forms", "control_navigation", "control_print", "design_batches",
                    "design_reviewed_controls", "design_states", "design_live", "design_external", "design_components")
    if external and states:
        modules += ("control_delivery", "design_state_service")
    files = {name: hashlib.sha256((package / (name + ".py")).read_bytes()).hexdigest()
             for name in modules}
    for probe in ("design_toggle_probe.js", "design_count_probe.js"):
        files[probe] = hashlib.sha256((package / probe).read_bytes()).hexdigest()
    if states:
        from .design_states import pdf_tools_identity
        files["pdf_tools"] = pdf_tools_identity()
    try:
        driver = metadata.distribution("playwright")
    except metadata.PackageNotFoundError:
        return {"modules": files, "playwright": None}
    browser_list = driver.locate_file("playwright/driver/package/browsers.json")
    return {"modules": files, "playwright": driver.version,
            "browser_manifest": hashlib.sha256(browser_list.read_bytes()).hexdigest() if browser_list.is_file() else None}


def checker_spec():
    return {"format": "cases-json", "version": "design-html-v1", "target_mode": "local-process",
            "argv": [sys.executable, "-I", str(Path(__file__).with_name("design_worker.py").resolve())],
            "timeout_seconds": 180}


def run(root, config, spec, cases, expected_baseline, expected_target, *, preview_packets):
    started = time.monotonic()
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    reason = "DESIGN_OBSERVATION_UNAVAILABLE"
    rows = {}
    try:
        with tempfile.TemporaryDirectory(prefix="gargli-design-") as temp:
            # Stage both sides from the exact inventoried bytes. A later change
            # to a JS/CSS dependency cannot be mixed into either browser view.
            staged = Path(temp) / "project"
            staged.mkdir()
            inputs.inventory(root, config["baseline"] + config["target"], copy_to=staged)
            if inputs.inventory(staged, config["baseline"]) != expected_baseline:
                reason = "CONTRACT_CHANGED"
            elif inputs.inventory(staged, config["target"]) != expected_target:
                reason = "TARGET_CHANGED"
            else:
                packet = Path(temp) / "observations.json"
                packet.write_text(json.dumps({"baseline": config["baseline"], "target": config["target"],
                                              "cases": cases}, allow_nan=False), encoding="utf-8")
                argv = [*spec["argv"], str(packet)]
                code, reason = adapters._execute({**spec, "argv": argv}, staged, buffers,
                    browser_cache=os.environ.get("PLAYWRIGHT_BROWSERS_PATH"))
                if code == 0 and reason == "EXITED":
                    result = adapters._parse_report(buffers["stdout"])
                    expected = {case["id"] for case in cases}
                    if set(result) != expected or any(
                        row.get("status") not in ("PASS", "FAIL", "UNVERIFIED")
                        or not isinstance(row.get("observed"), str) or not row["observed"]
                        for row in result.values()
                    ):
                        raise ValueError("Incomplete design observations")
                    rows = result
                    preview_packets.update(design_previews.collect(Path(temp), cases, rows))
                elif reason == "EXITED":
                    reason = "DESIGN_OBSERVATION_UNAVAILABLE"
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        reason = "DESIGN_OBSERVATION_UNAVAILABLE"
    digest = hashlib.sha256(buffers["stdout"]).hexdigest()
    for case in cases:
        rows.setdefault(case["id"], {"status": "UNVERIFIED", "code": reason,
            "observed": f"No verified design comparison ({reason}).", "evidence": ""})
    return {"cases": rows, "receipt": {"reason": reason, "format": "design-html",
            "stdout_sha256": digest, "elapsed_seconds": time.monotonic() - started,
            "outcome_unknown": reason == "OUTCOME_UNKNOWN"}}
