"""The three MCP operations share the CLI's project, history, and decisions."""
import re
from pathlib import Path

from . import inputs, in_app_observations, in_app_pixels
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
    "items": {"type": "array", "maxItems": 256, "items": _object({**_ITEM_FIELDS, "browser": _BROWSER, "design_region": _TEXT}, _ITEM_FIELDS)},
}, ("request", "include", "exclude", "items"))

TOOLS = [
    {
        "name": "gargli_register",
        "description": "Register the complete inline checklist for this project. The operator "
                       "selects checkers and the design sources in server configuration. The Core adds design checks from the original brief; use design_region for scoped feature cases. Returns contract and snapshot for "
                       "the first submission. Preserve the criteria across repairs.",
        "inputSchema": _object({"checklist": _CHECKLIST}, ("checklist",)),
    },
    {
        "name": "gargli_submit",
        "description": "Run the registered checks on the exact contract and snapshot. Wait for all "
                       "edits and builds to finish first. Submit alone, await the receipt and keep the "
                       "target unchanged until it returns. Give each "
                       "changed submission a fresh request_id. Follow next_action: on revise, use "
                       "repair_guidance.repair_priority first when present. Address its failing axis, check its "
                       "close_when and related cases, and preserve passing interactions and keyboard access. "
                       "If a requirement conflicts, describe the evidence and choose an independently fixable case. "
                       "Use focus_items, measured location, and attached comparisons to fix the product. "
                       "For a design repair, read design_diagnostic and compare the labeled reference, current and difference images. "
                       "Use the measured pixel region, box offsets and control differences to choose an edit. "
                       "Keep added accessible names. Address the reported role, order, state or interaction difference. "
                       "Keep repair_guidance.protect_items passing and the criteria fixed. Call gargli_status with no arguments "
                       "for its fresh snapshot and submit again in this conversation. On resubmit_stable_snapshot, "
                       "confirm snapshot_recovery in current status and submit that snapshot once, without edits. On stop, "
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


_OBSERVATION_ID = {"type": "string", "minLength": 1, "maxLength": 128}
_PNG = {"type": "string", "minLength": 1, "maxLength": in_app_pixels.MAX_ENCODED}
_OBSERVATION = _object({
    "item_id": _OBSERVATION_ID, "state": _OBSERVATION_ID,
    "kind": {"enum": ["visible_value", "focus", "key_result", "pixel_sample", "print_job", "deployment_response"]},
    "observed": {"type": "string", "minLength": 1, "maxLength": 512},
    "interaction": _object({
        "key": {"type": "string", "minLength": 1, "maxLength": 32},
        "before": {"type": "string", "minLength": 1, "maxLength": 256},
        "after": {"type": "string", "minLength": 1, "maxLength": 256},
    }, ("key", "before", "after")),
    "capture_sha256": _DIGEST,
    "pixel_pair": _object({"reference_png": _PNG, "target_png": _PNG}, ("reference_png", "target_png")),
}, ("item_id", "state", "kind", "observed"))
IN_APP_TOOLS = [
    {**TOOLS[0], "description": "Register the checklist for an operator-selected project. "
                                "Returns the local observation context; no checkers are run."},
    {
        "name": "gargli_observe",
        "description": "Record supplemental observations from the Codex in-app browser. Read status "
                       "before observing. Bind every batch to that contract, snapshot and request ID. "
                       "Use only synthetic values. A pixel_sample may include one pair of lossless PNGs "
                       "per batch for exact RGBA comparison. Notes and submitted images carry no host "
                       "attestation. The operation never runs checkers, spends budget or awards a PASS.",
        "inputSchema": _object({"contract": _DIGEST, "snapshot": _DIGEST, "request_id": _OBSERVATION_ID,
                                "batch_id": _OBSERVATION_ID, "observations": {"type": "array", "minItems": 1,
                                "maxItems": 32, "items": _OBSERVATION}},
                               ("contract", "snapshot", "request_id", "observations")),
    },
    {
        "name": "gargli_status", "description": "Read the current observation context or previously "
                  "recorded in-app batches. For a specific batch use both IDs. Reports no formal verdict.",
        "inputSchema": _object({"observation_request_id": _OBSERVATION_ID, "observation_batch_id": _OBSERVATION_ID}),
        "annotations": {"readOnlyHint": True},
    },
]


class ToolSession:
    """Bind to the operator-selected configuration for this stdio connection."""

    def __init__(self, config_path, *, in_app_only=False):
        self.in_app_only = in_app_only
        self.tools = IN_APP_TOOLS if in_app_only else TOOLS
        self.path = Path(config_path).absolute()
        config, self.root, _ = inputs.settings(self.path)
        self.config_digest = inputs.digest(config)
        self.state = self.path.parent / ".gargli" / "history.db"

    def _service(self, *, readonly):
        service = Service(self.path, self.state, readonly=readonly)
        if inputs.digest(service.config) != self.config_digest or service.root != self.root:
            raise ValueError("operator configuration changed; review the connection")
        return service

    def resumed_result(self, value):
        """Recover the archived image owners for the matching, unchanged repair snapshot."""
        grant = value.get("feedback_resume") or value.get("repair_resume") or {}
        guide = value.get("repair_guidance") or {}
        submission = guide.get("submission") or {}
        if (value.get("issue") or value.get("lineage_stop_reason")
                or not grant.get("run_id") or grant.get("next_action") != "revise"
                or guide.get("action") != "revise" or submission.get("run_id") != grant["run_id"]
                or value.get("snapshot") != submission.get("snapshot")):
            return None
        service = self._service(readonly=True)
        record = service.history.status(grant["run_id"])
        if (record["lineage"] == service.task and record["input_digest"] == value["snapshot"]
                and record["contract_digest"] == (grant.get("previous_contract") or value["contract"])
                and record["state"] == "FINISHED"):
            return record["result"]
        return None

    def call(self, name, arguments):
        if self.in_app_only:
            if name == "gargli_status":
                inputs.fields(arguments, (), ("observation_request_id", "observation_batch_id"))
                service = self._service(readonly=True)
                if not arguments:
                    return in_app_observations.context(service)
                if "observation_request_id" not in arguments:
                    raise ValueError("A batch lookup requires observation_request_id.")
                return in_app_observations.lookup(service, arguments["observation_request_id"],
                                                  batch_id=arguments.get("observation_batch_id"))
            if name == "gargli_observe":
                inputs.fields(arguments, ("contract", "snapshot", "request_id", "observations"), ("batch_id",))
                return in_app_observations.append(self._service(readonly=False), **arguments)
            if name != "gargli_register":
                raise ValueError("This in-app connection only records observations; official submission is disabled.")
        if name == "gargli_register":
            inputs.fields(arguments, ("checklist",))
            checklist = inputs.checklist(arguments["checklist"])
            service = self._service(readonly=False)
            registered = service.register(checklist)
            snapshot = in_app_observations.context(service) if self.in_app_only else service.snapshot()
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
