"""Private entry point for the isolated, time-bounded local browser checker."""
import json
from pathlib import Path
import sys


def main(packet, directory):
    from gargli import design_browser, design_previews
    from gargli.visual import PreviewBudget
    cases = packet["cases"]
    results = {}
    route_pairs = {(case["reference"], case["target"]) for case in cases}
    with design_browser.browser_session() as browser:
        for position, case in enumerate(cases):
            results[case["id"]] = design_browser.compare(
                Path.cwd(), case, baseline=packet["baseline"], target_roots=packet["target"],
                excluded_regions=case.get("excluded_regions", []), browser=browser, preview_budget=PreviewBudget(),
                route_pairs=route_pairs)
            design_previews.stage(directory, position, results[case["id"]])
    return results


if __name__ == "__main__":
    # -I drops the working directory. Import only the package next to this worker.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    packet = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    try:
        results = main(packet, Path(sys.argv[1]).parent)
    except (ImportError, RuntimeError, ValueError, OSError) as exc:
        results = {case["id"]: {"status": "UNVERIFIED", "code": "DESIGN_BROWSER_UNAVAILABLE",
                   "observed": f"Cannot inspect the design with Chromium: {str(exc)[:256]}", "evidence": ""}
                   for case in packet["cases"]}
    print(json.dumps(results, ensure_ascii=True, allow_nan=False))
