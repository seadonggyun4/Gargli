"""The three MCP operations share the CLI's project, history, and decisions."""
import re
from pathlib import Path

from . import inputs
from .preflight import inspect_readiness
from .service import Service


def _object(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required),
            "additionalProperties": False}


_TEXT = {"type": "string", "minLength": 1, "maxLength": 4096}
_DIGEST = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
_STRINGS = {"type": "array", "maxItems": 256, "uniqueItems": True, "items": _TEXT}
_DIMENSION = {"type": "integer", "minimum": 1, "maximum": inputs.MAX_VIEWPORT}
_BROWSER = _object({
    "screen": _TEXT, "state": _TEXT,
    "viewport": _object({"width": _DIMENSION, "height": _DIMENSION}, ("width", "height")),
    "target": {**_TEXT, "description": "Document path within the operator's product inventory."},
    "reference": {**_TEXT, "description": "Optional PNG path within the operator's baseline inventory."},
}, ("screen", "state", "viewport", "target"))
_ITEM_FIELDS = {"id": _TEXT, "basis": _TEXT, "expectation": _TEXT, "checker": _TEXT,
                "case": _TEXT, "evidence_requirements": {**_STRINGS, "minItems": 1}}
_CHECKLIST = _object({
    "request": _TEXT, "include": {**_STRINGS, "minItems": 1}, "exclude": _STRINGS,
    "items": {"type": "array", "maxItems": 256, "items": _object({**_ITEM_FIELDS, "browser": _BROWSER}, _ITEM_FIELDS)},
}, ("request", "include", "exclude", "items"))

TOOLS = [
    {
        "name": "gargli_register",
        "description": "Register the complete inline checklist for this project. The operator "
                       "selects checkers in server configuration. Returns contract and snapshot for "
                       "the first submission. Preserve the criteria across repairs.",
        "inputSchema": _object({"checklist": _CHECKLIST}, ("checklist",)),
    },
    {
        "name": "gargli_submit",
        "description": "Run the registered checks on the exact contract and snapshot. Give each "
                       "changed submission a fresh request_id. Follow next_action: on revise, use "
                       "repair_guidance.focus_items, measured location, and attached comparisons to fix the product. "
                       "Keep repair_guidance.protect_items passing and the criteria fixed. Call gargli_status with no arguments "
                       "for its fresh snapshot and submit again in this conversation. On stop, "
                       "report the blocker. For TIME_BUDGET, report the required and remaining reserved seconds "
                       "to the operator. On report, verify current status and summarize.",
        "inputSchema": _object({"contract": _DIGEST, "snapshot": _DIGEST, "request_id": _TEXT},
                               ("contract", "snapshot", "request_id")),
    },
    {
        "name": "gargli_status",
        "description": "Read only. With no arguments, return the active contract and current target "
                       "snapshot for submission, with the task's time budget and cost of a fresh reservation. "
                       "With preflight=true, inspect checker prerequisites and reservation shortfalls offline. "
                       "With run_id or request_id, return that run and "
                       "its verdict for the registered snapshot. External deployment observations apply only "
                       "to the recorded run; status does not contact the service. After a lost submit response, "
                       "look up the original request_id and stop if the outcome is uncertain.",
        "inputSchema": {**_object({"run_id": _TEXT, "request_id": _TEXT,
                                   "preflight": {"type": "boolean", "enum": [True]}}), "maxProperties": 1},
        "annotations": {"readOnlyHint": True},
    },
]


class ToolSession:
    """Bind to the operator-selected configuration for this stdio connection."""

    def __init__(self, config_path):
        self.path = Path(config_path).absolute()
        config, self.root, _ = inputs.settings(self.path)
        self.config_digest = inputs.digest(config)
        self.state = self.path.parent / ".gargli" / "history.db"

    def _service(self, *, readonly):
        service = Service(self.path, self.state, readonly=readonly)
        if inputs.digest(service.config) != self.config_digest or service.root != self.root:
            raise ValueError("operator configuration changed; review the connection")
        return service

    def call(self, name, arguments):
        if name == "gargli_register":
            inputs.fields(arguments, ("checklist",))
            checklist = inputs.checklist(arguments["checklist"])
            service = self._service(readonly=False)
            registered = service.register(checklist)
            snapshot = service.snapshot()
            if snapshot["contract"] != registered["contract"]:
                raise ValueError("contract changed during registration")
            return {**registered, **snapshot}
        if name == "gargli_submit":
            inputs.fields(arguments, ("contract", "snapshot", "request_id"))
            for key in ("contract", "snapshot"):
                if not re.fullmatch(r"[0-9a-f]{64}", inputs.word(arguments[key])):
                    raise ValueError(f"expected a SHA-256 digest for {key}")
            request = inputs.word(arguments["request_id"])
            return self._service(readonly=False).submit(arguments["contract"], arguments["snapshot"], request)
        if name == "gargli_status":
            inputs.fields(arguments, (), ("run_id", "request_id", "preflight"))
            if len(arguments) > 1:
                raise ValueError("choose one status query")
            if "preflight" in arguments:
                if arguments["preflight"] is not True:
                    raise ValueError("preflight must be true")
                return inspect_readiness(self.path, self.state, expected_config_digest=self.config_digest)
            service = self._service(readonly=True)
            if "request_id" in arguments:
                run_id = service.history.request_run(service.task, inputs.word(arguments["request_id"]))
                return service.status(run_id)
            if "run_id" in arguments:
                return service.status(inputs.word(arguments["run_id"]))
            return service.snapshot()
        raise ValueError(f"unknown tool: {name}")
