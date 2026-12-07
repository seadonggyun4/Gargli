"""Build a reproducible Claude Desktop extension from this Gargli checkout."""
import argparse
import json
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
MODULES = ("__init__", "__main__", "adapters", "browser", "checkpoints", "codex_hook", "compose", "deployment",
           "design_axes", "design_browser", "design_content", "design_controls", "design_external", "design_live", "design_inventory", "design_previews", "design_runner", "design_scope", "design_stability", "design_states", "design_styles", "design_surfaces", "design_toggles", "design_worker", "guidance", "history", "inputs",
           "layout", "mcp", "mcp_tools", "png", "preflight", "progress", "relocation", "repair_crops", "repair_observation", "repair_priority", "service", "visual")
SOURCES = {
    "manifest.json": "packaging/desktop/manifest.json",
    "scripts/launcher.py": "packaging/desktop/launcher.py",
    "assets/icon.png": "plugins/gargli/assets/icon.png",
    "gargli/design_count_probe.js": "gargli/design_count_probe.js",
    "gargli/design_toggle_probe.js": "gargli/design_toggle_probe.js",
    "gargli/layout_probe.cjs": "gargli/layout_probe.cjs",
    "LICENSE": "LICENSE",
    "NOTICE": "NOTICE",
    **{f"gargli/{module}.py": f"gargli/{module}.py" for module in MODULES},
}


def build(output_dir):
    manifest = json.loads((ROOT / SOURCES["manifest.json"]).read_bytes())
    version = manifest["version"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Expected a numeric Gargli release version")
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / f"gargli-{version}.mcpb"
    with NamedTemporaryFile(dir=output_dir, delete=False) as temp:
        temp_path = Path(temp.name)
    try:
        with ZipFile(temp_path, "w") as archive:
            for member, relative in sorted(SOURCES.items()):
                path = ROOT / relative
                if path.resolve() != path or not path.is_file():
                    raise ValueError(f"Expected regular release source: {relative}")
                # ZIP_STORED and fixed metadata keep bytes stable across hosts and zlib versions.
                entry = ZipInfo(member, date_time=(1980, 1, 1, 0, 0, 0))
                entry.create_system = 3
                entry.external_attr = (stat.S_IFREG | 0o644) << 16
                archive.writestr(entry, path.read_bytes())
        temp_path.replace(destination)
    finally:
        temp_path.unlink(missing_ok=True)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    print(build(parser.parse_args().output_dir))
