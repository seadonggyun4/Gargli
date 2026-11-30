"""Start the bundled MCP server using the project selected in Claude Desktop."""
import argparse
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--config", required=True, type=Path)
    config = parser.parse_args().config
    if not config.is_absolute() or not config.is_file():
        parser.error("Choose an existing project QA configuration file by absolute path.")
    if sys.version_info < (3, 11):
        parser.error("Gargli requires Python 3.11 or later on the Claude Desktop PATH.")

    # Isolated mode excludes the current directory; import only the packaged Gargli.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from gargli.mcp import main as serve

    return serve(["--config", str(config)])


if __name__ == "__main__":
    raise SystemExit(main())
