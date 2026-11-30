<p align="center">
  <img src="docs/assets/gargli-banner.webp" width="480" alt="Gargli lunges toward its name beneath a giant shadow.">
</p>

# Gargli

**Your little QA gargoyle.** Gargli checks a submitted code snapshot against a checklist using the project's existing test commands. It returns the expected behavior, the observed result and the case that needs attention.

Golem development is temporarily on hold. QA development continues here in Gargli. [Golem repository](https://github.com/seadonggyun4/Golem)

```text
Agent registers checklist → Gargli runs named cases on the submitted snapshot
                                  ├─ all cases pass → report the checked scope
                                  ├─ fixable issue → return evidence to the agent
                                  └─ drift, uncertainty or budget reached → stop
```

Install the MCP plugin through Styxis. Codex and Claude Code use `gargli@styxis-plugin`. For Claude Desktop Chat, choose the Gargli extension in the same guide. [Styxis installation guide](https://github.com/seadonggyun4/styxis-plugin#install)

Try the local CLI on macOS or Linux with Python 3.11 or later, from the checkout:

```sh
python3 -m gargli --config examples/login/gargli.json register examples/login/checklist.json
python3 -m gargli --config examples/login/gargli.json snapshot
```

The snapshot supplies the two digests for submission. Choose an [API check](docs/qa.md#run-the-example) or a [browser interaction with an optional reference screenshot](docs/qa.md#check-a-screen-or-a-visual-reference). In a development conversation, use the three [Gargli MCP tools](docs/mcp.md) to register, submit and inspect the same checks.

[한국어](README.ko.md) · [Product and transition plan](docs/gargli-product-and-transition-plan.ko.md) · [Apache License 2.0](LICENSE)
