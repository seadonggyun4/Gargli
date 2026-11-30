"""The CLI uses this service for registration, inspection and read-only status."""
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from . import inputs
from .adapters import ADAPTER_VERSION, FORMATS, run_checker
from .history import History


def now():
    return datetime.now(timezone.utc).isoformat()


def verdict(rows):
    states = {row["status"] for row in rows}
    if not states:
        return "NO_CHECKS"
    if "NEEDS_JUDGMENT" in states:
        return "BLOCKED"
    if "FAIL" in states:
        return "CHANGES_REQUIRED"
    if states == {"PASS"}:
        return "PASSED"
    return "UNVERIFIED"


def feedback(rows, decision, issue):
    remaining = []
    for row in rows:
        if row["status"] == "PASS" and decision not in ("STALE", "BLOCKED"):
            continue
        if decision == "STALE":
            needed = "Submit the current snapshot and collect fresh results."
        elif issue == "CHECKER_CHANGE_REVIEW_REQUIRED":
            needed = "Review the changed checker or restore the registered baseline."
        elif row["status"] == "FAIL":
            needed = "Correct the target behavior and submit the changed snapshot."
        elif row["status"] == "NEEDS_JUDGMENT":
            needed = "Review the expectation and the observed result."
        elif row["status"] == "PASS":
            continue
        else:
            needed = "Supply a supported, non-skipped result for the named case."
        entry = {"item": row["id"], "expected": row["expectation"],
                 "observed": row["observed"], "code": row["code"],
                 "evidence": row["evidence"], "required_input": needed}
        if "browser_evidence" in row:
            entry["browser_evidence"] = row["browser_evidence"]
        remaining.append(entry)
    return remaining


def view(run, current):
    historical = run.get("result") or {}
    decision = current or historical.get("verdict", "UNVERIFIED")
    stop = run.get("stop_reason")
    next_action = "stop"
    if decision == "PASSED":
        next_action = "report"
    elif not stop and decision in ("CHANGES_REQUIRED", "UNVERIFIED") and run["state"] == "FINISHED":
        next_action = "revise"
    return {**run, "current_verdict": decision, "next_action": next_action}


class Service:
    def __init__(self, config_path, state_path, *, readonly=False):
        self.path = Path(config_path).absolute()
        self.config, self.root, self.specs = inputs.settings(self.path)
        state = Path(state_path).absolute()
        for name in self.config["target"] + self.config["baseline"]:
            if state.resolve().is_relative_to((self.root / name).resolve()):
                raise ValueError("store QA history outside declared inputs")
        self.task = self.config["task"]
        self.history = History(state, readonly=readonly)

    def _criteria(self, *, selected_files=None):
        baselines = [(self.root / path).resolve() for path in self.config["baseline"]]
        for spec in self.specs.values():
            inputs.check_file_arguments(spec["argv"], self.root, baselines)
        criteria = {
            "adapter_version": ADAPTER_VERSION,
            "config": inputs.digest(self.config),
            "root": str((self.path.parent / self.config["root"]).resolve(strict=True)),
            "baseline": inputs.inventory(self.root, self.config["baseline"], selected_files=selected_files),
            "programs": inputs.programs(self.specs, self.root),
        }
        # An older contract could name this format while it was still unsupported.
        # Enabling its execution requires a new registration under explicit review.
        if any(spec["format"] == "playwright-browser" for spec in self.specs.values()):
            criteria["browser_adapter_version"] = 1
        return criteria

    def register(self, contract, *, previous=None, reason=None):
        contract = inputs.checklist(contract)
        inputs.browser_scope(contract["items"], self.config["target"], self.config["baseline"])
        frozen = {"checklist": contract, "criteria": self._criteria()}
        signature = inputs.digest(frozen)
        self.history.register(self.task, signature, frozen, previous=previous, reason=reason)
        unknown = sorted({i["checker"] for i in contract["items"]} - self.specs.keys())
        return {"task": self.task, "contract": signature, "unsupported_checkers": unknown,
                "items": len(contract["items"])}

    def _current(self, frozen, *, selected_files=None):
        try:
            if (inputs.digest(inputs.load(self.path)) != frozen["criteria"]["config"]
                    or self._criteria(selected_files=selected_files) != frozen["criteria"]):
                return None, "CHECKER_CHANGE_REVIEW_REQUIRED"
        except (OSError, ValueError):
            return None, "CHECKER_CHANGE_REVIEW_REQUIRED"
        try:
            return inputs.inventory(self.root, self.config["target"], selected_files=selected_files), None
        except (OSError, ValueError):
            return None, "TARGET_UNAVAILABLE"

    def snapshot(self):
        signature, frozen = self.history.contract(self.task)
        target, issue = self._current(frozen)
        return {"contract": signature, "snapshot": target, "issue": issue}

    def _plan(self, frozen):
        cases = defaultdict(dict)
        unsupported = {}
        criteria = frozen["criteria"]
        for item in frozen["checklist"]["items"]:
            key = item["checker"]
            spec = self.specs.get(key)
            browser = item.get("browser")
            requirements = set(item["evidence_requirements"])
            if not spec or spec["format"] not in FORMATS:
                code = "UNSUPPORTED_CHECKER"
            elif (spec["format"] == "playwright-browser") != (browser is not None):
                code = "BROWSER_CONTRACT_MISMATCH"
            elif (requirements != {"case_result"}
                  and not (browser and "reference" in browser and requirements == {"case_result", "screenshot"})):
                code = "UNSUPPORTED_EVIDENCE"
            elif spec["target_mode"] == "external-service":
                code = "SERVICE_SNAPSHOT_UNVERIFIED"
            elif not criteria["programs"][key]:
                code = "RUNNER_UNAVAILABLE"
            else:
                cases[key][item["case"]] = browser
                continue
            unsupported[item["id"]] = code
        return cases, unsupported

    def submit(self, signature, snapshot, request):
        inputs.word(request)
        head, frozen = self.history.contract(self.task)
        if head != signature:
            return self._refusal("STALE", "CONTRACT_CHANGED")
        target, issue = self._current(frozen)
        if issue:
            return self._refusal("BLOCKED" if issue.startswith("CHECKER") else "STALE", issue)
        if snapshot != target:
            return self._refusal("STALE", "TARGET_CHANGED")
        cases, unsupported = self._plan(frozen)
        # The contract already binds environment, commands, baselines and runner bytes.
        fresh, run = self.history.begin(self.task, head, request, target, calls=len(cases),
                                        seconds=sum(self.specs[k].get("timeout_seconds", 30) for k in cases))
        if not fresh:
            return self.status(run["run_id"])
        started = now()
        reports = {}
        uncertain = False
        change = None
        for key, selected in cases.items():
            if self.history.contract(self.task)[0] != head:
                change = "CONTRACT_CHANGED"
                break
            spec = self.specs[key]
            browser_options = {}
            hashes = None
            if spec["format"] == "playwright-browser":
                # Bind observations to the exact bytes used in this snapshot. A checker
                # can edit and restore product files within a single invocation.
                hashes = {view[field]: None for view in selected.values()
                          for field in ("target", "reference") if field in view}
                browser_options = {"browser_cases": selected, "browser_hashes": hashes}
            observed_target, issue = self._current(frozen, selected_files=hashes)
            if issue or observed_target != target:
                change = issue or "TARGET_CHANGED"
                break
            binary = frozen["criteria"]["programs"][key][0]
            reports[key] = run_checker({**spec, "argv": [binary, *spec["argv"][1:]]}, list(selected),
                                       self.root, **browser_options)
            if reports[key]["receipt"]["reason"] == "OUTCOME_UNKNOWN":
                uncertain = True
                break
        rows = []
        for item in frozen["checklist"]["items"]:
            report = reports.get(item["checker"], {})
            observed = report.get("cases", {}).get(item["case"]) if item["id"] not in unsupported else None
            if observed is None:
                code = unsupported.get(item["id"], "CASE_NOT_OBSERVED")
                observed = {"status": "UNVERIFIED", "code": code, "observed": "", "evidence": ""}
            rows.append({**item, **observed})
        actual, issue = self._current(frozen)
        issue = change or issue
        if self.history.contract(self.task)[0] != head:
            issue = "CONTRACT_CHANGED"
        decision = verdict(rows)
        if actual != target or issue:
            decision = "BLOCKED" if issue == "CHECKER_CHANGE_REVIEW_REQUIRED" else "STALE"
        if uncertain and decision == "PASSED":
            decision = "UNVERIFIED"
        result = {"verdict": decision, "started_at": started, "finished_at": now(),
                  "snapshot": target, "observed_after": actual, "issue": issue,
                  "scope": frozen["checklist"]["include"], "environment": self.config["environment"],
                  "items": rows, "remaining_items": [r["id"] for r in rows if r["status"] != "PASS"],
                  "feedback": feedback(rows, decision, issue),
                  "receipts": {k: {**v["receipt"], "checker_version": self.specs[k]["version"]}
                               for k, v in reports.items()}}
        failures = [(r["id"], r["checker"] + "@" + self.specs.get(r["checker"], {}).get("version", "?"),
                     r["code"]) for r in rows if r["status"] != "PASS"]
        finished = self.history.finish(run["run_id"], result, failures=failures, uncertain=uncertain)
        return self.status(finished["run_id"])

    def status(self, run_id):
        run = self.history.status(run_id)
        if run["lineage"] != self.task:
            raise ValueError("run belongs to another task")
        head, frozen = self.history.contract(self.task)
        target, issue = self._current(frozen)
        decision = None
        if head != run["contract_digest"]:
            decision, issue = "STALE", "CONTRACT_CHANGED"
        elif issue == "CHECKER_CHANGE_REVIEW_REQUIRED":
            decision = "BLOCKED"
        elif issue or target != run["input_digest"]:
            decision, issue = "STALE", issue or "TARGET_CHANGED"
        stop = self.history.lineage_stop(self.task)
        if stop == "OUTCOME_UNKNOWN":
            decision = "UNVERIFIED" if decision is None else decision
        response = view(run, decision)
        if stop and response["next_action"] == "revise":
            response["next_action"] = "stop"
        return {**response, "current_issue": issue, "lineage_stop_reason": stop}

    @staticmethod
    def _refusal(decision, issue):
        return {"state": "NOT_RUN", "current_verdict": decision, "stop_reason": issue, "next_action": "stop"}
