"""The CLI uses this service for registration, inspection and read-only status."""
from collections import defaultdict
from datetime import datetime, timezone
import os
from pathlib import Path

from . import checkpoints, guidance, inputs, layout, progress
from .adapters import ADAPTER_VERSION, CHECKER_FAULT_CODES, FORMATS, run_checker
from .history import History, HistoryError
from .visual import PreviewBudget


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


def feedback(rows):
    remaining = []
    for row in rows:
        if row["status"] == "PASS":
            continue
        # This observation stays valid as history after the repair closes. Only
        # the top-level next_action can authorize another automatic submission.
        entry = {"item": row["id"], "expected": row["expectation"],
                 "observed": row["observed"], "code": row["code"], "evidence": row["evidence"]}
        for field in ("browser_evidence", "progress_metrics", "progress_metrics_issue"):
            if field in row:
                entry[field] = row[field]
        remaining.append(entry)
    return remaining


def view(run, current):
    historical = run.get("result") or {}
    decision = current or historical.get("verdict", "UNVERIFIED")
    stop = run.get("stop_reason")
    next_action = "stop"
    if decision == "PASSED" and not stop:
        next_action = "report"
    elif not stop and decision in ("CHANGES_REQUIRED", "UNVERIFIED") and run["state"] == "FINISHED":
        next_action = "revise"
    return {**run, "current_verdict": decision, "next_action": next_action}


class Service:
    def __init__(self, config_path, state_path, *, readonly=False):
        self.path = Path(config_path).absolute()
        self.config, self.root, self.specs = inputs.settings(self.path)
        state = Path(state_path).absolute()
        self.store = state.with_name(state.name + ".checkpoints")
        for name in self.config["target"] + self.config["baseline"]:
            selected = (self.root / name).resolve()
            if (state.resolve().is_relative_to(selected) or self.store.resolve().is_relative_to(selected)
                    or selected.is_relative_to(self.store.resolve())):
                raise ValueError("store QA history and checkpoints outside declared inputs")
        self.task = self.config["task"]
        self.history = History(state, readonly=readonly)

    def _criteria(self, *, selected_files=None, checker_digests=None):
        baselines = [(self.root / path).resolve() for path in self.config["baseline"]]
        checker_files = {}
        hashes = dict(selected_files or {}) if checker_digests is not None else selected_files
        for key, spec in self.specs.items():
            files = inputs.check_file_arguments(spec["argv"], self.root, baselines,
                                                review_files=spec.get("review_files", ()))
            if checker_digests is not None and key in checker_digests:
                checker_files[key] = files
                for file in files:
                    hashes.setdefault(file, None)
        criteria = {
            "adapter_version": ADAPTER_VERSION,
            "config": inputs.digest(self.config),
            "root": str((self.path.parent / self.config["root"]).resolve(strict=True)),
            "baseline": inputs.inventory(self.root, self.config["baseline"], selected_files=hashes),
            "programs": inputs.programs(self.specs, self.root),
        }
        # An older contract could name this format while it was still unsupported.
        # Enabling its execution requires a new registration under explicit review.
        if any(spec["format"] == "playwright-browser" for spec in self.specs.values()):
            criteria["browser_adapter_version"] = 1
        bindings = [spec["service_binding"] for spec in self.specs.values() if "service_binding" in spec]
        if bindings:
            if any("deployment_kind" in binding for binding in bindings):
                criteria["service_binding_version"] = 3
            elif any("environment" in binding for binding in bindings):
                criteria["service_binding_version"] = 2
            else:
                criteria["service_binding_version"] = 1
        # Reuse the frozen baseline read. Only inputs to the implicated command
        # (not other baselines or version labels) can release a checker review.
        for key, files in checker_files.items():
            if any(hashes[file] is None for file in files):
                raise ValueError("checker review input was unavailable during baseline capture")
            checker_digests[key] = inputs.digest({
                "format": self.specs[key]["format"], "argv": self.specs[key]["argv"],
                "program": criteria["programs"][key],
                "files": {file: hashes[file] for file in files},
            })
        if selected_files is not None and hashes is not selected_files:
            selected_files.update({file: hashes[file] for file in selected_files})
        return criteria

    def register(self, contract, *, previous=None, reason=None):
        contract = inputs.checklist(contract)
        inputs.browser_scope(contract["items"], self.config["target"], self.config["baseline"])
        reviewed = dict.fromkeys(self.specs) if previous is not None else None
        frozen = {"checklist": contract, "criteria": self._criteria(checker_digests=reviewed)}
        # Reopening a checklist preserves the exact policy version that was reviewed.
        try:
            _, active = self.history.contract(self.task)
        except HistoryError as exc:
            if exc.code != "UNKNOWN_CONTRACT":
                raise
            active = None
        if previous is None and active and all(active.get(k) == v for k, v in frozen.items()):
            frozen = active
        else:
            frozen["repair_policy"] = progress.repair_policy(self.config.get("repair"))
        signature = inputs.digest(frozen)
        self.history.register(self.task, signature, frozen, previous=previous, reason=reason,
                              checker_digests=reviewed, checker_review_files={
                                  key: sorted(spec.get("review_files", ())) for key, spec in self.specs.items()})
        unknown = sorted({i["checker"] for i in contract["items"]} - self.specs.keys())
        return {"task": self.task, "contract": signature, "unsupported_checkers": unknown,
                "items": len(contract["items"])}

    def _verify_resume_copy(self, source_path, frozen, current):
        """Allow the same configuration in a copied tree, including mirrored checker entrypoints."""
        old, root, _ = inputs.settings(source_path)
        prior = frozen["criteria"]
        if inputs.digest(old) != prior["config"] or str(root) != prior["root"]:
            raise HistoryError("PROGRESS_SOURCE_CONFIG_CHANGED")
        # Reconstruct the original config from the selected one, permitting only
        # argv[0] relocations with the same relative layout and executable bytes.
        checked = dict(self.config, checkers={})
        if old["checkers"].keys() != self.specs.keys():
            raise HistoryError("PROGRESS_CRITERIA_CHANGED")
        for key, spec in self.specs.items():
            original = old["checkers"][key]["argv"][0]
            selected = spec["argv"][0]
            before, after = prior["programs"][key], current["programs"][key]
            if original != selected or before != after:
                if not before or not after or before[2] != after[2]:
                    raise HistoryError("PROGRESS_CRITERIA_CHANGED")
                # An interpreter symlink can select a different virtual environment.
                # Only regular, explicitly mirrored programs may change identity.
                expected = os.path.normpath(self.path.parent / os.path.relpath(before[0], source_path.parent))
                if (before[0] != before[1] or after[0] != after[1] or after[0] != expected
                        or (original != selected and (original != before[0] or selected != after[0]))):
                    raise HistoryError("PROGRESS_CRITERIA_CHANGED")
            checked["checkers"][key] = {**spec, "argv": [original, *spec["argv"][1:]]}
        if inputs.digest(checked) != prior["config"]:
            raise HistoryError("PROGRESS_CRITERIA_CHANGED")

    def resume_progress(self, contract, run_id, snapshot, reason, *, source_config=None, approved=None):
        frozen = self.history.contract_at(self.task, contract)
        current = self._criteria()
        if source_config is not None:
            self._verify_resume_copy(Path(source_config).resolve(strict=True), frozen, current)
        elif current != frozen["criteria"]:
            raise HistoryError("PROGRESS_CRITERIA_CHANGED")
        if (inputs.digest(inputs.load(self.path)) != current["config"] or
                inputs.inventory(self.root, self.config["target"]) != snapshot):
            raise HistoryError("PROGRESS_RESUME_INPUT_CHANGED")
        args = dict(contract=contract, run_id=run_id, snapshot=snapshot,
                    reason=reason, successor_criteria=current)
        reviewed = self.history.resume_progress(self.task, **args)
        if approved is None:
            return reviewed
        if approved != reviewed["contract"]:
            raise HistoryError("PROGRESS_RESUME_DIGEST_MISMATCH")
        return self.history.resume_progress(self.task, **args, apply=True)

    def _current(self, frozen, *, selected_files=None, checker_digests=None):
        try:
            if (inputs.digest(inputs.load(self.path)) != frozen["criteria"]["config"]
                    or self._criteria(selected_files=selected_files, checker_digests=checker_digests)
                    != frozen["criteria"]):
                return None, "CHECKER_CHANGE_REVIEW_REQUIRED"
        except (OSError, ValueError):
            return None, "CHECKER_CHANGE_REVIEW_REQUIRED"
        try:
            return inputs.inventory(self.root, self.config["target"], selected_files=selected_files), None
        except (OSError, ValueError):
            return None, "TARGET_UNAVAILABLE"

    def snapshot(self, *, include_budget_history=False):
        signature, frozen = self.history.contract(self.task)
        target, issue = self._current(frozen)
        budget = self._time_budget(signature, frozen, issue, include_changes=include_budget_history)
        stop = self.history.lineage_stop(self.task, next_seconds=budget["required_seconds"],
                                        next_calls=budget["required_calls"])
        reply = {"contract": signature, "snapshot": target, "issue": issue, "lineage_stop_reason": stop,
                 "time_budget": budget}
        if frozen.get("repair_policy", {}).get("version") == 3 and not include_budget_history:
            resume = self.history.resume_context(self.task, signature)
            if resume:
                unchanged = target == resume["snapshot"]
                action = "stop" if stop or issue or budget["shortfall_seconds"] else ("revise" if unchanged else "submit")
                reply["repair_resume"] = {"previous_contract": resume["previous_contract"],
                                          "run_id": resume["run_id"], "snapshot": resume["snapshot"],
                                          "next_action": action, "remaining_revisions": resume["remaining_revisions"]}
                if action == "revise":
                    source = self.history.status(resume["run_id"])
                    replay = resume["progress"]
                    comparison = self.history.status(replay["compared_to_run_id"]) if replay["compared_to_run_id"] else None
                    advice = dict(source, result={**source["result"], "progress": replay},
                                  stop_reason=None, current_verdict="CHANGES_REQUIRED", next_action=action)
                    reply["repair_guidance"] = guidance.describe(advice, comparison)
        return reply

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
            elif spec["target_mode"] == "external-service" and "service_binding" not in spec:
                code = "SERVICE_SNAPSHOT_UNVERIFIED"
            elif not criteria["programs"][key]:
                code = "RUNNER_UNAVAILABLE"
            else:
                cases[key][item["case"]] = browser
                continue
            unsupported[item["id"]] = code
        return cases, unsupported

    def _reservation(self, cases):
        calls = len(cases)
        seconds = 0
        for key in cases:
            spec = self.specs[key]
            seconds += spec.get("timeout_seconds", 30)
            if "service_binding" in spec:
                calls += 2
                seconds += 2 * spec["service_binding"]["probe_timeout_seconds"]
        return calls, seconds

    def _time_budget(self, signature, frozen, issue, *, include_changes=False):
        budget = self.history.time_budget(self.task, include_changes=include_changes)
        if budget["contract"] != signature:
            raise HistoryError("STALE_CONTRACT")
        if issue:
            return {**budget, "required_calls": None, "required_seconds": None, "shortfall_seconds": None}
        cases, _ = self._plan(frozen)
        calls, required = self._reservation(cases)
        return {**budget, "required_calls": calls, "required_seconds": required,
                "shortfall_seconds": max(0, required - budget["remaining_seconds"])}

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
        calls, seconds = self._reservation(cases)
        fresh, run = self.history.begin(self.task, head, request, target, calls=calls, seconds=seconds)
        if not fresh:
            return self.status(run["run_id"])
        started = now()
        reports = {}
        preview_budget = PreviewBudget()
        layout_budget = layout.Budget()
        uncertain = False
        change = None

        def service_guard():
            # A probe is a separate process. Recheck the registered inputs before
            # dispatching the next phase, even if the deployment itself matched.
            if self.history.contract(self.task)[0] != head:
                return "CONTRACT_CHANGED"
            observed, issue = self._current(frozen)
            if issue or observed != target:
                return issue or "TARGET_CHANGED"
            return None

        for key, selected in cases.items():
            if self.history.contract(self.task)[0] != head:
                change = "CONTRACT_CHANGED"
                break
            spec = self.specs[key]
            options = {}
            hashes = None
            if spec["format"] == "playwright-browser":
                # Bind observations to the exact bytes used in this snapshot. A checker
                # can edit and restore product files within a single invocation.
                hashes = {view[field]: None for view in selected.values()
                          for field in ("target", "reference") if field in view}
                options = {"browser_cases": selected, "browser_hashes": hashes}
            elif "service_binding" in spec:
                options = {"service_snapshot": target, "service_guard": service_guard}
            checker_digest = {key: None}
            observed_target, issue = self._current(frozen, selected_files=hashes, checker_digests=checker_digest)
            if issue or observed_target != target:
                change = issue or "TARGET_CHANGED"
                break
            binary = frozen["criteria"]["programs"][key][0]
            reports[key] = run_checker({**spec, "argv": [binary, *spec["argv"][1:]]}, list(selected),
                                       self.root, preview_budget=preview_budget, layout_budget=layout_budget, **options)
            if any(case["code"] in CHECKER_FAULT_CODES for case in reports[key]["cases"].values()):
                reports[key]["receipt"]["checker_input_digest"] = checker_digest[key]
                reports[key]["receipt"]["checker_review_files"] = sorted(spec.get("review_files", ()))
            reason = reports[key]["receipt"]["reason"]
            if reason in {"CONTRACT_CHANGED", "TARGET_CHANGED", "TARGET_UNAVAILABLE", "CHECKER_CHANGE_REVIEW_REQUIRED"}:
                change = reason
                break
            if reason == "OUTCOME_UNKNOWN":
                uncertain = True
                break
        rows = []
        preview_owners = {}
        layout_owners = {}
        for item in frozen["checklist"]["items"]:
            report = reports.get(item["checker"], {})
            observed = report.get("cases", {}).get(item["case"]) if item["id"] not in unsupported else None
            if observed is None:
                code = unsupported.get(item["id"], "CASE_NOT_OBSERVED")
                observed = {"status": "UNVERIFIED", "code": code, "observed": "", "evidence": ""}
            if "layout_evidence" in observed:
                owner = layout_owners.setdefault((item["checker"], item["case"]), item["id"])
                if owner != item["id"]:
                    observed = {k: v for k, v in observed.items() if k != "layout_evidence"}
                    observed["layout_evidence_item_id"] = owner
            visual = observed.get("visual_evidence", {})
            if "previews" in visual:
                case_key = item["checker"], item["case"]
                owner = preview_owners.setdefault(case_key, item["id"])
                if owner != item["id"]:
                    shared = {k: v for k, v in visual.items() if k != "previews"}
                    observed = {**observed, "visual_evidence": {**shared, "preview_item_id": owner}}
            rows.append({**item, **observed})
        actual, issue = self._current(frozen)
        issue = change or issue
        if self.history.contract(self.task)[0] != head:
            issue = "CONTRACT_CHANGED"
        decision = verdict(rows)
        if actual != target or issue:
            decision = "BLOCKED" if issue == "CHECKER_CHANGE_REVIEW_REQUIRED" else "STALE"
        elif not uncertain and any("checker_input_digest" in report["receipt"] for report in reports.values()):
            decision, issue = "BLOCKED", "CHECKER_REVIEW_REQUIRED"
        if uncertain and decision == "PASSED":
            decision = "UNVERIFIED"
        result = {"verdict": decision, "started_at": started, "finished_at": now(),
                  "snapshot": target, "observed_after": actual, "issue": issue,
                  "scope": frozen["checklist"]["include"], "environment": self.config["environment"],
                  "items": rows, "remaining_items": [r["id"] for r in rows if r["status"] != "PASS"],
                  "feedback": feedback(rows),
                  "receipts": {k: {**v["receipt"], "checker_version": self.specs[k]["version"]}
                               for k, v in reports.items()}}
        if any("service_binding" in report["receipt"] for report in reports.values()):
            result["service_observation_scope"] = "during_run_only"
        if "repair_policy" in frozen and self.history.preview_best(run["run_id"], result, uncertain,
                                                                   include_coverage=True):
            try:
                result["checkpoint"] = checkpoints.capture(self.store, self.root, self.config["target"], target)
            except (OSError, ValueError):
                result.update(verdict="BLOCKED", issue="CHECKPOINT_UNAVAILABLE")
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
        budget = self._time_budget(head, frozen, issue)
        decision = None
        if head != run["contract_digest"]:
            decision, issue = "STALE", "CONTRACT_CHANGED"
        elif issue == "CHECKER_CHANGE_REVIEW_REQUIRED":
            decision = "BLOCKED"
        elif issue or target != run["input_digest"]:
            decision, issue = "STALE", issue or "TARGET_CHANGED"
        stop = self.history.lineage_stop(self.task, next_seconds=budget["required_seconds"],
                                        next_calls=budget["required_calls"])
        if stop == "OUTCOME_UNKNOWN":
            decision = "UNVERIFIED" if decision is None else decision
        if run["stop_reason"] == "TIME_BUDGET" and head == run["contract_digest"] and not stop:
            # The original receipt remains immutable. Its stop governed the old
            # limit; advice for the current run uses the reviewed limit instead.
            run = {**run, "recorded_stop_reason": run["stop_reason"], "stop_reason": None}
        response = view(run, decision)
        response.update(current_issue=issue, lineage_stop_reason=stop, time_budget=budget)
        if stop:
            response["next_action"] = "stop"
        elif "repair_policy" in frozen and response["current_verdict"] == "CHANGES_REQUIRED":
            latest = self.history.latest(self.task, head)
            if latest and latest["run_id"] != run_id:
                response.update(next_action="stop", stop_reason="PREVIOUS_SNAPSHOT",
                                latest_run_id=latest["run_id"],
                                best_run_id=((latest.get("result") or {}).get("progress") or {}).get("best_run_id"))
        result = run.get("result") or {}
        if any("required_input" in f for f in result.get("feedback", [])):
            # Project legacy instructions into observations without rewriting the receipt.
            response["result"] = {**result, "feedback": [
                {k: v for k, v in f.items() if k != "required_input"} for f in result["feedback"]]}
        comparison_id = (result.get("progress") or {}).get("compared_to_run_id")
        compared = self.history.status(comparison_id) if comparison_id else None
        previous = None
        if (response["current_verdict"] == "CHANGES_REQUIRED"
                and any(row.get("layout_evidence") for row in result.get("items", []))):
            if compared and compared["attempt"] == run["attempt"] - 1:
                previous = compared
            else:
                previous = self.history.latest(self.task, run["contract_digest"], before=run["attempt"])
        return {"repair_guidance": guidance.describe(response, compared, previous=previous), **response}

    def recover_best(self, run_id, destination, *, candidate="best"):
        run = self.history.status(run_id)
        if run["lineage"] != self.task:
            raise ValueError("run belongs to another task")
        best = self.history.best_before(self.task, run["contract_digest"], run["attempt"], candidate=candidate)
        if not best:
            raise ValueError(f"no retained {candidate} checkpoint for this run")
        saved = (best["result"] or {}).get("checkpoint")
        if not saved or saved["snapshot"] != best["input_digest"]:
            raise ValueError(f"{candidate} run and checkpoint disagree")
        destination = Path(destination).absolute()
        # Resolve the parent but claim the final component exclusively, even for broken links.
        destination = destination.parent.resolve(strict=True) / destination.name
        if destination.is_relative_to(self.root) or destination.is_relative_to(self.store.resolve()):
            raise ValueError("choose a fresh recovery directory outside the project and checkpoint store")
        checkpoints.recover(self.store, saved, destination)
        return {"run_id": best["run_id"], "snapshot": saved["snapshot"], "destination": str(destination)}

    @staticmethod
    def _refusal(decision, issue):
        return {"state": "NOT_RUN", "current_verdict": decision, "stop_reason": issue, "next_action": "stop"}
