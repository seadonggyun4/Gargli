"""The CLI uses this service for registration, inspection and read-only status."""
from collections import defaultdict
from contextlib import nullcontext
from datetime import datetime, timezone
import hashlib
import os
import tempfile
import time
from pathlib import Path

from . import checkpoints, design_components, design_inventory, design_previews, design_runner, design_scope, guidance, inputs, layout, progress, relocation
from . import repair_observation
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
        if "state_results" in row:
            entry["states_to_review"] = [
                {k: state[k] for k in ("case", "kind", "status", "code")}
                for state in row["state_results"] if state["status"] != "PASS"
            ]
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
        design = self.config.get("design")
        self.external_design_checker = design.get("external_checker") if isinstance(design, dict) else None
        self.state_checker = design.get("state_checker") if isinstance(design, dict) else None
        if "design" in self.config and self.external_design_checker is None:
            self.specs[design_runner.CHECKER] = design_runner.checker_spec()
        state = Path(state_path).absolute()
        self.store = state.with_name(state.name + ".checkpoints")
        for name in self.config["target"] + self.config["baseline"]:
            selected = (self.root / name).resolve()
            if (state.resolve().is_relative_to(selected) or self.store.resolve().is_relative_to(selected)
                    or selected.is_relative_to(self.store.resolve())):
                raise ValueError("store QA history and checkpoints outside declared inputs")
        self.task = self.config["task"]
        self.history = History(state, readonly=readonly)

    def _criteria(self, *, selected_files=None, checker_digests=None, relocations=()):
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
        affected = {}
        for record in relocations:
            relocation.verify(record)
            for key in record["checkers"]:
                # Preserve the registered logical identity only after independently
                # verifying the replacement's bytes. The actual path goes in the run receipt.
                affected[key] = [record["original"], record["original"], record["sha256"]]
        programs = inputs.programs({k: v for k, v in self.specs.items() if k not in affected}, self.root)
        criteria = {
            "adapter_version": ADAPTER_VERSION,
            "config": inputs.digest(self.config),
            "root": str((self.path.parent / self.config["root"]).resolve(strict=True)),
            "baseline": inputs.inventory(self.root, self.config["baseline"], selected_files=hashes),
            "programs": {**programs, **affected},
        }
        if "design" in self.config:
            criteria["design_adapter_version"] = 1
            vector_design = (self.external_design_checker is not None and
                             "component_set" in self.specs[self.external_design_checker].get("service_binding", {}))
            criteria["design_runtime"] = design_runner.runtime_identity(
                external=self.external_design_checker is not None,
                states=self.state_checker is not None or vector_design)
            if "in_app_host" in self.config["design"]:
                package = Path(__file__).parent
                criteria["in_app_host_runtime"] = {
                    module: hashlib.sha256((package / (module + ".py")).read_bytes()).hexdigest()
                    for module in ("in_app_host", "in_app_relay")
                }
                verifier = Path("/usr/bin/ssh-keygen")
                if not verifier.is_file():
                    raise ValueError("In-app host verification requires /usr/bin/ssh-keygen.")
                criteria["in_app_host_runtime"]["ssh-keygen"] = hashlib.sha256(verifier.read_bytes()).hexdigest()
        # An older contract could name this format while it was still unsupported.
        # Enabling its execution requires a new registration under explicit review.
        if any(spec["format"] == "playwright-browser" for spec in self.specs.values()):
            criteria["browser_adapter_version"] = 1
        bindings = [spec["service_binding"] for spec in self.specs.values() if "service_binding" in spec]
        if bindings:
            if any(binding.get("component_set", {}).get("purpose") == design_components.WORKFLOW
                   for binding in bindings):
                criteria["service_binding_version"] = 6
                package = Path(__file__).parent
                criteria["business_workflow_runtime"] = {
                    name: hashlib.sha256((package / (name + ".py")).read_bytes()).hexdigest()
                    for name in ("business_workflow", "business_evidence", "business_live",
                                 "design_components", "design_state_service", "design_live")
                }
            elif any(design_components.business_cases(spec) for spec in self.specs.values()):
                criteria["service_binding_version"] = 5
            elif any("component_set" in binding for binding in bindings):
                criteria["service_binding_version"] = 4
            elif any("deployment_kind" in binding for binding in bindings):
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

    def executable_relocations(self):
        head, _ = self.history.contract(self.task)
        records = self.history.executable_relocations(self.task, head)
        return {"contract": head, "relocations": [{**r, "review_sha256": inputs.digest(r)} for r in records]}

    def relocate_executable(self, contract, original, replacement, sha256, reason, *, approved=None):
        head, frozen = self.history.contract(self.task)
        if contract != head:
            raise HistoryError("STALE_CONTRACT")
        if inputs.digest(inputs.load(self.path)) != frozen["criteria"]["config"]:
            raise HistoryError("CHECKER_CHANGE_REVIEW_REQUIRED")
        record = relocation.selection(self.task, head, self.specs, frozen["criteria"],
                                      original, replacement, sha256, reason)
        existing = self.history.executable_relocations(self.task, head)
        prior = next((r for r in existing if r["original"] == record["original"]), None)
        if prior and prior != record:
            raise HistoryError("RELOCATION_CONFLICT")
        if self._criteria(relocations=existing if prior else [*existing, record]) != frozen["criteria"]:
            raise HistoryError("CHECKER_CHANGE_REVIEW_REQUIRED")
        review = inputs.digest(record)
        if approved is not None:
            if approved != review:
                raise HistoryError("RELOCATION_DIGEST_MISMATCH")
            self.history.record_executable_relocation(record)
        return {**record, "review_sha256": review, "applied": bool(prior or approved)}

    def register(self, contract, *, previous=None, reason=None):
        contract = inputs.checklist(contract)
        reviewed = dict.fromkeys(self.specs) if previous is not None else None
        selections = []
        if previous is None:
            try:
                active_head, _ = self.history.contract(self.task)
            except HistoryError as exc:
                if exc.code != "UNKNOWN_CONTRACT":
                    raise
            else:
                selections = self.history.executable_relocations(self.task, active_head)
        criteria = self._criteria(checker_digests=reviewed, relocations=selections)
        if any(item["checker"] in (design_runner.CHECKER, self.external_design_checker, self.state_checker) or item["id"].startswith("design:")
               for item in contract["items"]):
            raise ValueError("Design cases are generated from the original design sources")
        reserved_checker = self.external_design_checker or self.state_checker
        if reserved_checker:
            # An alias for the same process could score the same deployed observation twice
            # under another item ID, or execute it before the identity probes.
            argv = self.specs[reserved_checker]["argv"]
            if any(self.specs.get(item["checker"], {}).get("argv") == argv for item in contract["items"]):
                raise ValueError("The selected design command is reserved for generated design cases")
        frozen = {"checklist": contract, "criteria": criteria}
        if "design" in self.config:
            with tempfile.TemporaryDirectory(prefix="gargli-design-scope-") as stage:
                baseline = inputs.inventory(self.root, self.config["baseline"], copy_to=stage)
                if baseline != criteria["baseline"]:
                    raise ValueError("Design inputs changed during registration")
                scope = design_scope.compile_scope(Path(stage).resolve(strict=True), self.config)
            if "in_app_host" in scope:
                frozen["in_app_host"] = scope["in_app_host"]
            groups = scope.get("requirements", [])
            if groups:
                ids = {group["id"] for group in groups}
                if any(item["id"] in ids for item in contract["items"]):
                    raise ValueError("A caller checklist item duplicates a generated design requirement")
                frozen["design_requirements"] = groups
                if (any("print_identity" in s for group in groups for s in group["states"])
                        or any(side.get("outcome", {}).get("kind") == "print_job"
                               for case in scope["cases"] for control in case.get("control_contracts", ())
                               for side in (control["reference"], control["target"]))):
                    from . import control_print

                    tools = control_print.tools_identity()
                    if not all(tools.values()):
                        raise ValueError("Native print job review requires pdfinfo, pdftotext and pdftoppm.")
                    frozen["print_tools"] = tools
                if "state_batches" in scope:
                    frozen["design_state_batches"] = scope["state_batches"]
            accepted, suppressed = [], []
            for item in contract["items"]:
                exclusion = design_scope.excluded_item(item, scope)
                if exclusion:
                    suppressed.append({"id": item["id"], "reason": exclusion})
                else:
                    accepted.append(item)
            design_scope.check_dispatch(contract["items"], accepted + scope["items"], scope, self.specs)
            contract = inputs.checklist({**contract, "items": accepted + scope["items"]})
            frozen["checklist"] = contract
            frozen["design_cases"] = scope["cases"]
            frozen["design_excluded_aliases"] = scope["excluded_aliases"]
            frozen["design_scope"] = {
                key: scope[key] for key in ("request_sha256", "manifest_sha256", "excluded",
                                            "unmatched_exclusions", "excluded_cases")
            }
            if self.external_design_checker:
                frozen["design_scope"]["external_checker"] = self.external_design_checker
                definition = self.specs[self.external_design_checker]["service_binding"].get("component_set")
                if definition and set(definition["required_routes"]) != {c["id"] for c in scope["cases"]}:
                    raise ValueError("Review required component routes for exactly the generated design cases.")
                if definition:
                    from . import control_delivery

                    control_delivery.register(scope["cases"], definition)
                if definition and definition.get("required_requests"):
                    grouped_ids = {state["case"] for group in groups for state in group["states"]}
                    if set(definition["required_requests"]) - grouped_ids:
                        raise ValueError("Request fingerprints require explicitly grouped deployment states.")
            if self.state_checker:
                frozen["design_scope"]["state_checker"] = self.state_checker
            if groups:
                frozen["design_scope"]["requirements"] = groups
                if "state_batches" in scope:
                    frozen["design_scope"]["state_batches"] = scope["state_batches"]
            frozen["design_scope"].update(required_items=[item["id"] for item in scope["items"]],
                                          suppressed_items=suppressed)
            if criteria != self._criteria(relocations=selections):
                raise ValueError("Design inputs changed during registration; review the new sources")
        elif design_inventory.needs_sources(self.config, contract):
            raise ValueError("DESIGN_SOURCE_REQUIRED: select the original request and design reference "
                             "in the project configuration before reporting UI completion")
        elif any("design_region" in item for item in contract["items"]):
            raise ValueError("DESIGN_SOURCE_REQUIRED: design_region requires design inputs")
        design_components.check_business_items(self.specs, contract["items"])
        inputs.browser_scope(contract["items"], self.config["target"], self.config["baseline"])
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
            frozen["repair_policy"] = progress.repair_policy(self.config.get("repair"),
                                                            scoped_design=bool(frozen.get("design_cases")))
        signature = inputs.digest(frozen)
        self.history.register(self.task, signature, frozen, previous=previous, reason=reason,
                              checker_digests=reviewed, checker_review_files={
                                  key: sorted(spec.get("review_files", ())) for key, spec in self.specs.items()})
        unknown = sorted({i["checker"] for i in contract["items"]} - self.specs.keys())
        registered = {"task": self.task, "contract": signature, "unsupported_checkers": unknown,
                      "items": len(contract["items"])}
        if "design_scope" in frozen:
            registered["design_scope"] = frozen["design_scope"]
        return registered

    def _verify_resume_copy(self, source_path, frozen, current):
        """Allow the same configuration in a copied tree, including mirrored checker entrypoints."""
        old, root, _ = inputs.settings(source_path)
        prior = frozen["criteria"]
        if inputs.digest(old) != prior["config"] or str(root) != prior["root"]:
            raise HistoryError("PROGRESS_SOURCE_CONFIG_CHANGED")
        # Reconstruct the original config from the selected one, permitting only
        # argv[0] relocations with the same relative layout and executable bytes.
        checked = dict(self.config, checkers={})
        if (old["checkers"].keys() != self.config["checkers"].keys()
                or prior["programs"].get(design_runner.CHECKER) != current["programs"].get(design_runner.CHECKER)):
            raise HistoryError("PROGRESS_CRITERIA_CHANGED")
        for key, spec in self.config["checkers"].items():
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

    def resume_feedback(self, contract, run_id, snapshot, reason, *, approved=None):
        """Review newly available feedback on a settled design repair without revising its contract."""
        head, frozen = self.history.contract(self.task)
        if head != contract:
            raise HistoryError("STALE_CONTRACT")
        target, issue = self._current(frozen)
        if issue or target != snapshot:
            raise HistoryError(issue or "TARGET_CHANGED")
        review = self.history.resume_feedback(self.task, contract, run_id, snapshot, reason, approved=approved)
        if approved is not None:
            self._capture_repair_detail(frozen, self.history.status(run_id))
        return review

    def _current(self, frozen, *, selected_files=None, checker_digests=None, relocations=None):
        try:
            if "print_tools" in frozen:
                from . import control_print

                if control_print.tools_identity() != frozen["print_tools"]:
                    return None, "CHECKER_CHANGE_REVIEW_REQUIRED"
            if relocations is None:
                relocations = self.history.executable_relocations(self.task, inputs.digest(frozen))
            if (inputs.digest(inputs.load(self.path)) != frozen["criteria"]["config"]
                    or self._criteria(selected_files=selected_files, checker_digests=checker_digests,
                                      relocations=relocations)
                    != frozen["criteria"]):
                return None, "CHECKER_CHANGE_REVIEW_REQUIRED"
        except (OSError, ValueError):
            return None, "CHECKER_CHANGE_REVIEW_REQUIRED"
        if "design_scope" not in frozen and design_inventory.needs_sources(self.config, frozen["checklist"]):
            return None, "DESIGN_SOURCE_REQUIRED"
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
        if not issue and not stop:
            latest = self.history.latest(self.task, signature)
            if latest and latest["stop_reason"] == "NO_PROGRESS":
                review = self.history.active_feedback_review(self.task, signature, latest["run_id"])
                if review:
                    unchanged = target == latest["input_digest"]
                    reply["feedback_resume"] = {"run_id": latest["run_id"], "review_sha256": review["review_sha256"],
                                                "next_action": "revise" if unchanged else "submit"}
                    if unchanged:
                        reply["repair_guidance"] = self._repair_guidance(view({**latest, "stop_reason": None}, None))
            recovery = self._snapshot_recovery(signature, target, budget, latest)
            if recovery:
                reply["snapshot_recovery"] = recovery
        if "design_scope" in frozen:
            reply["design_scope"] = frozen["design_scope"]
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

    def _snapshot_recovery(self, signature, target, budget, run):
        if not run or (run.get("result") or {}).get("snapshot_recovery_allowed") is not True:
            return None
        if run["state"] != "FINISHED" or run["contract_digest"] != signature or target == run["input_digest"]:
            return None
        _, issues = self.history.preview_reservation(self.task, signature, target,
            calls=budget["required_calls"], seconds=budget["required_seconds"])
        if issues:
            return None
        return {"run_id": run["run_id"], "submitted_snapshot": run["input_digest"],
                "observed_after": run["result"]["observed_after"], "snapshot": target,
                "next_action": "resubmit_stable_snapshot"}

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

    def _reservation(self, cases, frozen):
        from .design_batches import reservation
        selected = frozen.get("design_scope", {})
        checker = selected.get("state_checker") or selected.get("external_checker")
        calls = seconds = 0
        for key in cases:
            plan = frozen.get("design_state_batches") if key == checker else None
            n, duration = reservation(plan, self.specs[key])
            calls += n
            seconds += duration
        return calls, seconds

    def _time_budget(self, signature, frozen, issue, *, include_changes=False):
        budget = self.history.time_budget(self.task, include_changes=include_changes)
        if budget["contract"] != signature:
            raise HistoryError("STALE_CONTRACT")
        if issue:
            return {**budget, "required_calls": None, "required_seconds": None, "shortfall_seconds": None}
        cases, _ = self._plan(frozen)
        calls, required = self._reservation(cases, frozen)
        return {**budget, "required_calls": calls, "required_seconds": required,
                "shortfall_seconds": max(0, required - budget["remaining_seconds"])}

    def submit(self, signature, snapshot, request):
        inputs.word(request)
        head, frozen = self.history.contract(self.task)
        if head != signature:
            return self._refusal("STALE", "CONTRACT_CHANGED")
        target, issue = self._current(frozen)
        if issue:
            if issue == "DESIGN_SOURCE_REQUIRED":
                return {**self._refusal("BLOCKED", issue), "next_action": "provide_design_sources"}
            return self._refusal("BLOCKED" if issue.startswith("CHECKER") else "STALE", issue)
        if snapshot != target:
            return self._refusal("STALE", "TARGET_CHANGED")
        cases, unsupported = self._plan(frozen)
        # The contract already binds environment, commands, baselines and runner bytes.
        calls, seconds = self._reservation(cases, frozen)
        recovery_parent = None
        previous = self.history.latest(self.task, head)
        if previous and (previous.get("result") or {}).get("snapshot_recovery_allowed") is True:
            # The initial current inventory and this second inventory bound a
            # short quiet interval. During and after execution the usual checks
            # still detect later writes. A failed sample spends no reservation.
            time.sleep(0.25)
            settled, issue = self._current(frozen)
            if issue or settled != target:
                return self._refusal("STALE" if not issue else "BLOCKED", issue or "TARGET_NOT_STABLE")
            recovery_parent = previous["run_id"]
        fresh, run = self.history.begin(self.task, head, request, target, calls=calls, seconds=seconds,
                                        recovery_run_id=recovery_parent)
        if not fresh:
            return self.status(run["run_id"])
        # The reservation and operator publication both use the history writer
        # lock. An active or uncertain attempt prevents a new selection.
        relocations = self.history.executable_relocations(self.task, head)
        executions = {key: record for record in relocations for key in record["checkers"]}
        started = now()
        reports = {}
        design_packets = {}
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
                if design_components.business_cases(spec) is not None:
                    options.update(service_contract=head, service_run=run["run_id"])
            checker_digest = {key: None}
            observed_target, issue = self._current(frozen, selected_files=hashes, checker_digests=checker_digest,
                                                   relocations=relocations)
            if issue or observed_target != target:
                change = issue or "TARGET_CHANGED"
                break
            binary = frozen["criteria"]["programs"][key][0]
            external_design_checker = frozen.get("design_scope", {}).get("external_checker")
            if key == design_runner.CHECKER and "design_cases" in frozen:
                native_cases = [case for case in frozen["design_cases"] if case["id"] in selected]
                reports[key] = design_runner.run(self.root, self.config, spec, native_cases,
                                                 frozen["criteria"]["baseline"], target, preview_packets=design_packets)
            else:
                record = executions.get(key)
                try:
                    with (relocation.staged(record, self.root) if record else nullcontext(binary)) as executable:
                        selected_spec = {**spec, "argv": [executable, *spec["argv"][1:]]}
                        grouped_remote = key == external_design_checker and bool(frozen.get("design_requirements"))
                        if (key == self.state_checker or grouped_remote) and frozen.get("design_state_batches"):
                            from .design_batches import execute
                            reports[key] = execute(self.root, self.config, frozen, selected_spec, target, head,
                                                   run["run_id"], service_guard, run_checker, options,
                                                   request_id=request)
                        elif key == self.state_checker or grouped_remote:
                            from . import design_states
                            groups = frozen["design_requirements"]
                            state_cases = frozen["design_cases"]
                            binding_args = {}
                            if "in_app_host" in frozen:
                                binding_args.update(authority=frozen["in_app_host"], request_id=request,
                                                    run_id=run["run_id"])
                            if grouped_remote:
                                binding_args["service_binding"] = selected_spec["service_binding"]
                                # Preserve the original raw checker key and official design:<id> row for ungrouped screens.
                                parent_ids = {group["id"] for group in groups}
                                groups = [*groups, *({"id": name, "states": [{"case": name, "kind": "screen"}]}
                                                     for name in selected if name not in parent_ids)]
                                state_cases = [{**case, "state": case.get("state", "initial")} for case in state_cases]
                            try:
                                with design_states.invocation(
                                    self.root, self.config["baseline"], self.config["target"],
                                    frozen["criteria"]["baseline"], target, head,
                                    groups, state_cases, **binding_args,
                                ) as state_request:
                                    reports[key] = run_checker(selected_spec, list(selected), self.root,
                                                               state_invocation=state_request, **options)
                            except (ValueError, OSError):
                                reason = "DESIGN_STATES_NOT_OBSERVED"
                                reports[key] = {
                                    "cases": {k: {"status": "UNVERIFIED", "code": reason, "evidence": "",
                                                  "observed": "The reviewed design inputs could not be staged."}
                                              for k in selected},
                                    "receipt": {"reason": reason, "outcome_unknown": False},
                                }
                        elif key == external_design_checker:
                            from . import design_external
                            try:
                                with design_external.invocation(self.root, self.config["baseline"],
                                        frozen["criteria"]["baseline"], frozen["design_cases"],
                                        component_set=selected_spec["service_binding"].get("component_set")) as invocation:
                                    reports[key] = run_checker(selected_spec, list(selected), self.root,
                                        preview_budget=preview_budget, layout_budget=layout_budget,
                                        design_invocation=invocation, **options)
                            except design_external.ReferenceUnavailable:
                                reason = "DESIGN_EXTERNAL_NOT_OBSERVED"
                                receipt = reports.get(key, {}).get("receipt", {"reason": reason, "outcome_unknown": False})
                                reports[key] = {
                                    "cases": {k: {"status": "UNVERIFIED", "code": reason, "evidence": "",
                                                  "observed": "The staged design source could not be verified."}
                                              for k in selected},
                                    "receipt": {**receipt, "design_source_issue": reason},
                                }
                        else:
                            reports[key] = run_checker(selected_spec, list(selected), self.root,
                                                       preview_budget=preview_budget, layout_budget=layout_budget, **options)
                except relocation.RelocationError as exc:
                    change = exc.issue
                    break
                if record:
                    reports[key]["receipt"]["executable_relocation"] = relocation.receipt(record)
                if key not in (external_design_checker, self.state_checker):
                    design_scope.guard_observations(reports[key]["cases"], frozen.get("design_excluded_aliases", {}))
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
        issue = issue or change or ("TARGET_CHANGED" if actual != target else None)
        if self.history.contract(self.task)[0] != head:
            issue = "CONTRACT_CHANGED"
        decision = verdict(rows)
        if actual != target or issue:
            decision = "BLOCKED" if issue in {"CHECKER_CHANGE_REVIEW_REQUIRED", "CHECKER_STAGING_UNAVAILABLE"} else "STALE"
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
        if "design_scope" in frozen:
            result["design_scope"] = frozen["design_scope"]
            result["design_observation_scope"] = ("external-service" if frozen["design_scope"].get("external_checker")
                                                  else "local-build")
            # This submission already benefits from retained design-repair diagnostics.
            result["design_feedback_revision"] = 1
        if any("service_binding" in report["receipt"] for report in reports.values()):
            result["service_observation_scope"] = "during_run_only"
        if "repair_policy" in frozen and self.history.preview_best(run["run_id"], result, uncertain,
                                                                   include_coverage=True):
            try:
                result["checkpoint"] = checkpoints.capture(self.store, self.root, self.config["target"], target)
            except (OSError, ValueError):
                actual, issue = self._current(frozen)
                if not issue and actual != target:
                    result.update(verdict="STALE", issue="TARGET_CHANGED", observed_after=actual)
                else:
                    result.update(verdict="BLOCKED", issue=issue or "CHECKPOINT_UNAVAILABLE")
        if design_packets and result["verdict"] == "CHANGES_REQUIRED" and not issue and not uncertain:
            comparison, assessed_stop = self.history.preview_progress(run["run_id"], result)
            if comparison and comparison.get("state") != "blocked":
                # The reservation remains OUTCOME_UNKNOWN until finish commits. Choose
                # images from the settled assessment; this view never authorizes a retry.
                provisional = {**run, "state": "FINISHED", "stop_reason": assessed_stop,
                               "result": {**result, "progress": comparison}}
                priority = self._repair_guidance(view(provisional, None)).get("repair_priority")
                preview_order = comparison
                if priority:
                    # Give the chosen case the first available overview without modifying progress or the grant.
                    preview_order = {**comparison, "design_repair": {"items": [priority["item"]]}}
                design_previews.retain(rows, frozen["design_cases"], design_packets, preview_order,
                                       previous, run["attempt"])
        failures = [(r["id"], r["checker"] + "@" + self.specs.get(r["checker"], {}).get("version", "?"),
                     r["code"]) for r in rows if r["status"] != "PASS"]
        settled_target_change = (
            result["verdict"] == "STALE" and result["issue"] == "TARGET_CHANGED" and not uncertain
            and bool(cases) and not unsupported
            and all(self.specs[key]["target_mode"] == "local-process" for key in cases)
            and all(self._settled_local_report(report) for report in reports.values()))
        finished = self.history.finish(run["run_id"], result, failures=failures, uncertain=uncertain,
                                       settled_target_change=settled_target_change)
        if not finished["stop_reason"]:
            self._capture_repair_detail(frozen, finished)
        return self.status(finished["run_id"])

    def _capture_repair_detail(self, frozen, run):
        """Replay one local failed region for repair feedback after the score is final."""
        result = run.get("result") or {}
        if (run["state"] != "FINISHED" or result.get("verdict") != "CHANGES_REQUIRED"
                or result.get("issue") or not frozen.get("design_cases")
                or "external_checker" in frozen.get("design_scope", {})):
            return
        try:
            guide = self._repair_guidance(view({**run, "stop_reason": None}, None))
            regions = (guide.get("design_diagnostic") or {}).get("regions", [])
            if not regions:
                return
            priority = guide.get("repair_priority") or {}
            region = priority.get("item", regions[0]["item"])
            if region not in {r["item"] for r in regions}:
                return
            row = next(r for r in result["items"] if r["id"] == region)
            store = self.history.path.with_name(self.history.path.name + ".repair-evidence")
            # Older projects may locate state next to an inventoried directory.
            if any(store.resolve().is_relative_to((self.root / name).resolve())
                   for name in self.config["target"] + self.config["baseline"]):
                return
            repair_observation.replay(self.root, self.config, frozen, row,
                                      snapshot=run["input_digest"], destination=store, axis=priority.get("axis"))
        except (OSError, ValueError, RuntimeError):
            # Optional diagnostics cannot invalidate an already committed score.
            return

    @staticmethod
    def _settled_local_report(report):
        receipt = report["receipt"]
        if receipt.get("outcome_unknown") or "checker_input_digest" in receipt:
            return False
        if receipt["reason"] == "TARGET_CHANGED":
            # The built-in scorer rejected its staging copy before observation.
            return receipt.get("format") == "design-html"
        if receipt["reason"] != "EXITED":
            return False
        rows = report["cases"].values()
        failed = any(row["status"] == "FAIL" for row in rows)
        return all(row["status"] in {"PASS", "FAIL"} or (failed and row["code"] == "CHECKER_EXIT")
                   for row in rows)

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
        elif issue in ("CHECKER_CHANGE_REVIEW_REQUIRED", "DESIGN_SOURCE_REQUIRED"):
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
        review = None
        if run["stop_reason"] == "NO_PROGRESS" and not stop and head == run["contract_digest"]:
            review = self.history.active_feedback_review(self.task, head, run_id)
            if review:
                run = {**run, "recorded_stop_reason": run["stop_reason"], "stop_reason": None}
        response = view(run, decision)
        response.update(current_issue=issue, lineage_stop_reason=stop, time_budget=budget)
        if review:
            response["feedback_review_sha256"] = review["review_sha256"]
            if issue == "TARGET_CHANGED":
                response["next_action"] = "submit"
        if stop:
            response["next_action"] = "stop"
        elif (issue == "TARGET_CHANGED" and (run.get("result") or {}).get("snapshot_recovery_allowed")
              and self.history.latest(self.task, head)["run_id"] == run_id):
            recovery = self._snapshot_recovery(head, target, budget, run)
            if recovery:
                response.update(next_action=recovery["next_action"], snapshot_recovery=recovery)
        elif issue == "DESIGN_SOURCE_REQUIRED":
            response["next_action"] = "provide_design_sources"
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
        return {"repair_guidance": self._repair_guidance(response), **response}

    def _repair_guidance(self, response):
        result = response.get("result") or {}
        comparison_id = (result.get("progress") or {}).get("compared_to_run_id")
        compared = self.history.status(comparison_id) if comparison_id else None
        previous = None
        if (response["current_verdict"] == "CHANGES_REQUIRED"
                and ((result.get("progress") or {}).get("design_repair")
                     or any(row.get("layout_evidence") or (row.get("checker") == "gargli-design"
                            and row["status"] == "FAIL") for row in result.get("items", [])))):
            if compared and compared["attempt"] == response["attempt"] - 1:
                previous = compared
            else:
                previous = self.history.latest(self.task, response["contract_digest"], before=response["attempt"])
        return guidance.describe(response, compared, previous=previous)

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
