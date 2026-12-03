"""Start the bundled MCP server using the project selected in Claude Desktop."""
import argparse
import os
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--design-environment", default="")
    args = parser.parse_args()
    if not args.config.is_absolute() or not args.config.is_file():
        parser.error("Choose an existing project QA configuration file by absolute path.")
    # An unset optional setting may be expanded to empty or left uninterpolated.
    if args.design_environment not in ("", "${user_config.design_environment}"):
        environment = Path(args.design_environment)
        python = environment / "bin/python3"
        if (not environment.is_absolute() or not (environment / "pyvenv.cfg").is_file()
                or not python.is_file() or not os.access(python, os.X_OK)):
            parser.error("Choose an existing trusted Python virtual environment by absolute path.")
        # Keep the venv interpreter path intact: resolving its symlink selects system packages.
        os.execv(python, [str(python), "-I", "-B", str(Path(__file__).resolve()),
                         "--config", str(args.config)])
    if sys.version_info < (3, 11):
        parser.error("Gargli requires Python 3.11 or later. Select a supported virtual environment or python3.")

    # Isolated mode excludes the current directory; import only the packaged Gargli.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from gargli.mcp import main as serve

    return serve(["--config", str(args.config)])


if __name__ == "__main__":
    raise SystemExit(main())
