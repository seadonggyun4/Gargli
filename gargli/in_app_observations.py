"""Non-grading observations reported by the agent using the Codex in-app browser."""
import json
import re
from contextlib import closing
from datetime import datetime, timezone

from . import inputs
from .history import HistoryError


EVIDENCE_AVAILABILITY = {
    "visible_value": "AGENT_REPORTED",
    "focus": "AGENT_REPORTED",
    "key_result": "AGENT_REPORTED",
    "pixel_sample": "HOST_PROOF_UNAVAILABLE",
    "print_job": "HOST_PROOF_UNAVAILABLE",
    "deployment_response": "HOST_PROOF_UNAVAILABLE",
}
MAX_OBSERVATIONS = 32
MAX_OBSERVED_LENGTH = 512
MAX_ID_LENGTH = 128
_DIGEST = re.compile(r"[0-9a-f]{64}")
_TABLE = """CREATE TABLE IF NOT EXISTS in_app_observations (
    task TEXT NOT NULL, request_id TEXT NOT NULL, batch_id TEXT NOT NULL,
    contract TEXT NOT NULL, snapshot TEXT NOT NULL, body TEXT NOT NULL, receipt_sha256 TEXT NOT NULL,
    PRIMARY KEY (task,request_id,batch_id), FOREIGN KEY (task,contract) REFERENCES contracts(lineage,digest)
)"""


def _text(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or not value.isprintable():
        raise ValueError("in-app observations require bounded single-line text")
    return value


def _state_map(frozen):
    states = {item["id"]: ([item["browser"]["state"]] if "browser" in item else [])
              for item in frozen["checklist"]["items"]}
    for group in frozen.get("design_requirements", ()):
        states[group["id"]] = [child["case"] for child in group["states"]]
    for case in frozen.get("design_cases", ()):
        item_id = "design:" + case["id"]
        if item_id in states and not states[item_id] and case.get("state"):
            states[item_id] = [case["state"]]
    return states


def _snapshot(service, frozen):
    criteria = frozen["criteria"]
    config = inputs.load(service.path)
    if inputs.digest(config) != criteria["config"]:
        raise HistoryError("CONTRACT_CHANGED")
    root = (service.path.parent / config["root"]).resolve(strict=True)
    if (root != service.root or str(root) != criteria["root"]
            or inputs.inventory(root, config["baseline"]) != criteria["baseline"]):
        raise HistoryError("CONTRACT_CHANGED")
    return inputs.inventory(root, config["target"])


def context(service):
    """Identify the current operator inputs without probing a browser, service, or checker."""
    with closing(service.history._connect()) as db:
        db.execute("BEGIN")
        head = service.history._lineage(db, service.task)["head"]
        frozen = service.history._contract_at(db, service.task, head)
        return {"record_type": "IN_APP_OBSERVATION_CONTEXT", "task": service.task, "contract": head,
                "snapshot": _snapshot(service, frozen), "official_readiness": "NOT_EVALUATED",
                "items": [{"item_id": item, "states": states} for item, states in _state_map(frozen).items()],
                "evidence_availability": dict(EVIDENCE_AVAILABILITY)}


def _checked_rows(frozen, observations):
    if not isinstance(observations, list) or not 1 <= len(observations) <= MAX_OBSERVATIONS:
        raise ValueError("expected 1–32 in-app observations")
    if sum(isinstance(row, dict) and "pixel_pair" in row for row in observations) > 1:
        raise ValueError("at most one pixel pair is allowed per batch")
    states = _state_map(frozen)
    checked = []
    seen = set()
    for row in observations:
        inputs.fields(row, ("item_id", "state", "kind", "observed"), ("capture_sha256", "pixel_pair", "interaction"))
        item = _text(row["item_id"], MAX_ID_LENGTH)
        state = _text(row["state"], MAX_ID_LENGTH)
        if item not in states:
            raise ValueError("unknown in-app checklist item")
        if states[item] and state not in states[item]:
            raise ValueError("unknown in-app state for this checklist item")
        kind = _text(row["kind"], MAX_ID_LENGTH)
        if kind not in EVIDENCE_AVAILABILITY:
            raise ValueError("unknown in-app observation kind")
        _text(row["observed"], MAX_OBSERVED_LENGTH)
        if "capture_sha256" in row and (kind != "pixel_sample" or not isinstance(row["capture_sha256"], str)
                                         or not _DIGEST.fullmatch(row["capture_sha256"])):
            raise ValueError("only a pixel sample may carry a reported lowercase SHA-256")
        if "interaction" in row:
            if kind != "key_result":
                raise ValueError("only a key result may include a reported interaction")
            gesture = row["interaction"]
            inputs.fields(gesture, ("key", "before", "after"))
            _text(gesture["key"], 32)
            _text(gesture["before"], 256)
            _text(gesture["after"], 256)
        clean = row.copy()
        clean["state_binding"] = "DECLARED" if states[item] else "CLIENT_LABEL"
        if "pixel_pair" in row:
            if kind != "pixel_sample" or "capture_sha256" in row:
                raise ValueError("a pixel pair must be a pixel sample with no caller-supplied digest")
            from .in_app_pixels import measure

            clean["pixel_comparison"] = measure(clean.pop("pixel_pair"))
        key = inputs.digest(clean)
        if key in seen:
            raise ValueError("duplicate in-app observation")
        seen.add(key)
        checked.append(clean)
    return checked


def _official(db, task, request_id):
    return db.execute("""SELECT r.run_id,r.contract_digest,r.input_digest FROM requests AS q
                         JOIN runs AS r ON r.run_id=q.run_id AND r.lineage=q.lineage
                         WHERE q.lineage=? AND q.id=?""", (task, request_id)).fetchone()


def _link(official, contract, snapshot):
    same = bool(official and (official["contract_digest"], official["input_digest"]) == (contract, snapshot))
    return {"grading_effect": "NONE", "official_outcome": "SEE_LINKED_RUN" if same else "NOT_RUN",
            "linked_run_id": official["run_id"] if same else None}


def _view(row, official):
    body = json.loads(row["body"])
    if inputs.digest(body) != row["receipt_sha256"]:
        raise HistoryError("INVALID_IN_APP_RECEIPT")
    return {**body, "receipt_sha256": row["receipt_sha256"], **_link(official, body["contract"], body["snapshot"]),
            "evidence_availability": dict(EVIDENCE_AVAILABILITY)}


def append(service, contract, snapshot, request_id, observations, *, batch_id="default"):
    """Bind one immutable batch to the live local inventories, without running a checker."""
    _text(request_id, MAX_ID_LENGTH)
    _text(batch_id, MAX_ID_LENGTH)
    if any(not isinstance(value, str) or not _DIGEST.fullmatch(value) for value in (contract, snapshot)):
        raise ValueError("expected lowercase SHA-256 contract and snapshot")
    task = service.task
    head, frozen = service.history.contract(task)
    if head != contract:
        raise HistoryError("STALE_CONTRACT")
    checked = _checked_rows(frozen, observations)
    with service.history._write() as db:
        if service.history._lineage(db, task)["head"] != contract:
            raise HistoryError("STALE_CONTRACT")
        if _snapshot(service, frozen) != snapshot:
            raise HistoryError("TARGET_CHANGED")
        official = _official(db, task, request_id)
        if official and (official["contract_digest"], official["input_digest"]) != (contract, snapshot):
            raise HistoryError("IN_APP_REQUEST_CONFLICT")
        db.execute(_TABLE)
        scope = (task, request_id)
        identity = db.execute("SELECT contract,snapshot FROM in_app_observations WHERE task=? AND request_id=? LIMIT 1",
                              scope).fetchone()
        if identity and tuple(identity) != (contract, snapshot):
            raise HistoryError("IN_APP_REQUEST_CONFLICT")
        prior = db.execute("SELECT * FROM in_app_observations WHERE task=? AND request_id=? AND batch_id=?",
                           (*scope, batch_id)).fetchone()
        if prior:
            value = _view(prior, official)
            if value["observations"] != checked:
                raise HistoryError("IN_APP_REQUEST_CONFLICT")
            return value
        if db.execute("SELECT count(*) FROM in_app_observations WHERE task=? AND request_id=?", scope).fetchone()[0] >= 128:
            raise HistoryError("IN_APP_BATCH_LIMIT")
        body = {"record_type": "IN_APP_OBSERVATION", "source": "AGENT_REPORTED",
                "task": task, "request_id": request_id, "batch_id": batch_id, "contract": contract, "snapshot": snapshot,
                "recorded_at": datetime.now(timezone.utc).isoformat(), "observations": checked}
        stored = {"body": json.dumps(body, ensure_ascii=False, allow_nan=False), "receipt_sha256": inputs.digest(body)}
        db.execute("INSERT INTO in_app_observations (task,request_id,batch_id,contract,snapshot,body,receipt_sha256) "
                   "VALUES (?,?,?,?,?,?,?)", (*scope, batch_id, contract, snapshot, stored["body"], stored["receipt_sha256"]))
        return _view(stored, official)


def lookup(service, request_id, *, batch_id=None):
    """Read the original supplemental receipt, including after the active target changes."""
    _text(request_id, MAX_ID_LENGTH)
    if batch_id is not None:
        _text(batch_id, MAX_ID_LENGTH)
    with closing(service.history._connect()) as db:
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='in_app_observations'").fetchone():
            raise HistoryError("UNKNOWN_IN_APP_OBSERVATION")
        scope = (service.task, request_id)
        official = _official(db, *scope)
        sql = "SELECT * FROM in_app_observations WHERE task=? AND request_id=?"
        rows = db.execute(sql + (" AND batch_id=?" if batch_id is not None else " ORDER BY rowid"),
                          (*scope, batch_id) if batch_id is not None else scope)
        batches = []
        for row in rows:
            value = _view(row, official)
            batches.append({"batch_id": value["batch_id"], "receipt_sha256": value["receipt_sha256"],
                            "recorded_at": value["recorded_at"], "observation_count": len(value["observations"])})
        if not batches:
            raise HistoryError("UNKNOWN_IN_APP_OBSERVATION")
        if len(batches) == 1:
            return value
        return {"record_type": "IN_APP_OBSERVATIONS", "source": "AGENT_REPORTED", "task": service.task,
                "request_id": request_id, "contract": value["contract"], "snapshot": value["snapshot"],
                "batch_count": len(batches), "batches": batches, **_link(official, value["contract"], value["snapshot"]),
                "evidence_availability": dict(EVIDENCE_AVAILABILITY)}
