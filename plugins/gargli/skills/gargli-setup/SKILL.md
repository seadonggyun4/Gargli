---
name: gargli-setup
description: Select or clear the trusted local QA configuration for the Gargli Codex or Claude Code plugin installed from vero-mcp. Use for setup or changing projects.
---

Gargli exposes `gargli_register`, `gargli_submit`, and `gargli_status`. A submission may execute the checkers in the selected file with the client's local privileges. Before setting up a project, confirm the client and the operator's explicit choice of an absolute path to a trusted Gargli configuration. Review its target, baseline, working directory, and checker commands with the operator if needed.

From the installed plugin root (two directories above this skill), run the following command with the chosen path. Use `claude-code` in place of `codex` for Claude Code.

```sh
python3 -I -B scripts/launcher.py select --client codex --config "/absolute/path/to/gargli.json"
```

The selection applies to that client's Gargli connections. Reconnect the plugin to load it. For separate simultaneous projects, start separate server processes with their own explicit `GARGLI_CONFIG` environment value. This override takes precedence over the saved selection. Keep the selection and config outside directories the product is allowed to edit.

For a project using Gargli's built-in HTML design comparison, the plugin includes the pinned Playwright Python package. Install its matching Chromium headless shell once under the account that runs the plugin. From the installed plugin root, run:

```sh
uv run --no-config --no-env-file --frozen python -I -m playwright install --only-shell chromium
```

If the client sets `PLAYWRIGHT_BROWSERS_PATH`, use that same path for installation. API-only projects can skip this step.

To disconnect the saved project, run `python3 -I -B scripts/launcher.py clear --client codex` from the plugin root. An environment-selected project is detached by removing the variable from the server configuration and reconnecting. Installation and setup never run project checks.

For automatic QA in a Codex implementation project, the pinned runtime also provides `gargli-codex-hook`. After registering the checklist, use its exact contract digest and this selected config to configure and trust a project-scoped Stop hook. Apply hook settings only when the operator requests automatic QA for that project. [Codex Stop hook setup](https://github.com/seadonggyun4/Gargli/blob/main/docs/mcp.md#codex-stop-hook)
