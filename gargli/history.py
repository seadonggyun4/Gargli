"""Durable QA attempts. A committed reservation precedes every external command."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from . import guidance, inputs, progress


class HistoryError(ValueError):
    def __init__(self, code, *, details=None):
        self.code = code
        self.details = details or {}
        super().__init__(code)


_APPLICATION_ID = 0x47525141  # GRQA
_BASE_SCHEMA_VERSION = 1
_BUDGET_SCHEMA_VERSION = 2
DEFAULT_TIME_BUDGET = 3600
DEFAULT_CALL_BUDGET = DEFAULT_REQUEST_BUDGET = 256
DEFAULT_LEGACY_REVISIONS = 3

# Install atomically on the first approved budget change. A pre-upgrade writer
# that already opened this DB cannot reserve a run on a newly amended task
# using stale code: its INSERT would supply the default budget revision zero.
_BUDGET_MIGRATION = (
    """CREATE TABLE time_budget_changes (
        task TEXT NOT NULL, revision INTEGER NOT NULL,
        contract TEXT NOT NULL, change_id TEXT NOT NULL, old_limit INTEGER NOT NULL,
        new_limit INTEGER NOT NULL, used_seconds INTEGER NOT NULL,
        last_run_id TEXT REFERENCES runs(run_id), reason TEXT NOT NULL, changed_at TEXT NOT NULL,
        PRIMARY KEY(task,revision), UNIQUE(task,change_id),
        FOREIGN KEY(task,contract) REFERENCES contracts(lineage,digest)
    )""",
    "ALTER TABLE runs ADD COLUMN budget_revision INTEGER NOT NULL DEFAULT 0",
    """CREATE TRIGGER require_current_budget BEFORE INSERT ON runs
       WHEN NEW.budget_revision != coalesce(
           (SELECT max(revision) FROM time_budget_changes WHERE task=NEW.lineage), 0)
       BEGIN SELECT raise(ABORT, 'STALE_BUDGET_REVISION'); END""",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS lineages (
    id TEXT PRIMARY KEY, head TEXT NOT NULL,
    max_revisions INTEGER, max_calls INTEGER, max_seconds INTEGER, max_requests INTEGER,
    requests_used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS contracts (
    lineage TEXT NOT NULL REFERENCES lineages(id), digest TEXT NOT NULL,
    body TEXT NOT NULL, previous TEXT, reason TEXT, PRIMARY KEY (lineage, digest)
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, lineage TEXT NOT NULL, contract_digest TEXT NOT NULL,
    input_digest TEXT NOT NULL, attempt INTEGER NOT NULL, state TEXT NOT NULL,
    started_at TEXT NOT NULL, finished_at TEXT, result TEXT, failures TEXT NOT NULL,
    stop_reason TEXT, calls INTEGER NOT NULL, seconds INTEGER NOT NULL,
    UNIQUE (lineage, contract_digest, input_digest), UNIQUE (lineage, attempt),
    FOREIGN KEY (lineage, contract_digest) REFERENCES contracts(lineage, digest)
);
CREATE TABLE IF NOT EXISTS requests (
    lineage TEXT NOT NULL REFERENCES lineages(id), id TEXT NOT NULL,
    run_id TEXT NOT NULL REFERENCES runs(run_id), PRIMARY KEY (lineage, id)
);
"""


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _failure_stop(current, recent):
    """Signatures are (item ID, versioned checker, stable code); logs may vary."""
    if not current or not recent:
        return None
    previous = [{tuple(sig) for sig in json.loads(row[0])} for row in recent]
    if current & previous[0]:
        return 'REPEATED_FAILURE'
    if len(previous) == 2 and current & previous[1] and previous[0]:
        return 'OSCILLATION'
    return None


class History:
    def __init__(self, db_path, *, readonly=False):
        self.path = Path(db_path).absolute()
        self.readonly = readonly
        if readonly:
            if self.path.is_symlink() or not self.path.is_file():
                raise HistoryError('HISTORY_UNAVAILABLE')
            with closing(self._connect()) as db:
                if not self._known_database(db):
                    raise HistoryError('NOT_GARGLI_HISTORY')
            return
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        if self.path.is_symlink() or not self.path.is_file():
            raise HistoryError('INVALID_HISTORY_FILE')
        with closing(self._connect()) as db:
            if self._known_database(db):
                return
        with self._write() as db:
            # A concurrent opener may have initialized this database in the meantime.
            if self._known_database(db):
                return
            if db.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone():
                raise HistoryError('NOT_GARGLI_HISTORY')
            for statement in _SCHEMA.split(';'):
                if statement.strip():
                    db.execute(statement)
            db.execute(f'PRAGMA application_id={_APPLICATION_ID}')
            db.execute(f'PRAGMA user_version={_BASE_SCHEMA_VERSION}')

    @staticmethod
    def _known_database(db):
        app_id, version = db.execute('SELECT application_id,user_version FROM '
                                     'pragma_application_id,pragma_user_version').fetchone()
        if app_id == 0 and version == 0:
            return False
        if app_id != _APPLICATION_ID:
            raise HistoryError('NOT_GARGLI_HISTORY')
        if version not in (_BASE_SCHEMA_VERSION, _BUDGET_SCHEMA_VERSION):
            raise HistoryError('UNSUPPORTED_HISTORY_VERSION')
        return True

    def _connect(self):
        uri = self.path.as_uri() + ("?mode=ro" if self.readonly else "?mode=rw")
        db = sqlite3.connect(uri, uri=True, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        return db

    @contextmanager
    def _write(self):
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            yield db

    @staticmethod
    def _lineage(db, lineage):
        row = db.execute('SELECT * FROM lineages WHERE id=?', (lineage,)).fetchone()
        if row is None:
            raise HistoryError('UNKNOWN_CONTRACT')
        return row

    @staticmethod
    def _run(db, run_id):
        row = db.execute('SELECT * FROM runs WHERE run_id=?', (run_id,)).fetchone()
        if row is None:
            raise HistoryError('UNKNOWN_RUN')
        return row

    @staticmethod
    def _view(row, limit):
        run = dict(row)
        run.pop('budget_revision', None)
        run['result'] = json.loads(run['result']) if run['result'] is not None else None
        run['failures'] = json.loads(run['failures'])
        run['remaining_revisions'] = max(0, limit + 1 - run['attempt'])
        return run

    @staticmethod
    def _policy(contract):
        if 'repair_policy' not in contract:
            return None
        frozen = contract['repair_policy']
        if (not isinstance(frozen, dict) or type(frozen.get('version')) is not int
                or frozen['version'] not in (1, 2, 3)):
            raise HistoryError('UNSUPPORTED_REPAIR_POLICY')
        try:
            scoped = 'design_recovery' in frozen
            if scoped and (not contract.get('design_cases') or type(frozen['design_recovery']) is not int):
                raise ValueError('Design recovery requires frozen design cases and an integer version')
            normalized = progress.repair_policy(
                {k: v for k, v in frozen.items() if k not in ('version', 'design_recovery')},
                version=frozen['version'], scoped_design=scoped)
        except ValueError as exc:
            raise HistoryError('INVALID_REPAIR_POLICY') from exc
        if normalized != frozen:
            raise HistoryError('INVALID_REPAIR_POLICY')
        return normalized

    @staticmethod
    def _record_checker_review(db, lineage, contract, reason, checker_digests, checker_review_files):
        last = db.execute('SELECT run_id,stop_reason FROM runs WHERE lineage=? ORDER BY attempt DESC LIMIT 1',
                          (lineage,)).fetchone()
        if not last or last['stop_reason'] != 'CHECKER_REVIEW_REQUIRED':
            return
        result = json.loads(History._run(db, last['run_id'])['result'])
        affected = {name: receipt for name, receipt in result.get('receipts', {}).items()
                    if 'checker_input_digest' in receipt}
        declarations = checker_review_files or {}
        if not affected or not checker_digests or any(
                not checker_digests.get(name) or checker_digests[name] == receipt['checker_input_digest']
                or declarations.get(name, []) != receipt.get('checker_review_files', [])
                for name, receipt in affected.items()):
            raise HistoryError('CHECKER_REVIEW_REQUIRED')
        # The association proves that the review happened after the fault. A
        # concurrent contract revision while a checker was running cannot clear it.
        db.execute('''CREATE TABLE IF NOT EXISTS checker_reviews (
            task TEXT NOT NULL, contract TEXT NOT NULL, run_id TEXT NOT NULL REFERENCES runs,
            reason TEXT NOT NULL, reviewed_at TEXT NOT NULL,
            PRIMARY KEY(task,contract,run_id), FOREIGN KEY(task,contract) REFERENCES contracts(lineage,digest)
        )''')
        db.execute('INSERT INTO checker_reviews VALUES (?,?,?,?,?) ON CONFLICT(task,contract,run_id) DO NOTHING',
                   (lineage, contract, last['run_id'], reason, _now()))

    def register(self, lineage, contract_digest, contract_dict, *, previous=None, reason=None,
                 checker_digests=None, checker_review_files=None):
        policy = self._policy(contract_dict)
        cap = policy['max_revisions'] if policy is not None else None
        body = _json(contract_dict)
        with self._write() as db:
            head = db.execute('SELECT head FROM lineages WHERE id=?', (lineage,)).fetchone()
            existing = db.execute('SELECT body FROM contracts WHERE lineage=? AND digest=?',
                                  (lineage, contract_digest)).fetchone()
            if existing is not None:
                if existing[0] != body:
                    raise HistoryError('CONTRACT_DIGEST_CONFLICT')
                if head[0] != contract_digest:
                    raise HistoryError('STALE_CONTRACT')
                if previous == head[0] and isinstance(reason, str) and reason.strip():
                    self._record_checker_review(db, lineage, contract_digest, reason,
                                                checker_digests, checker_review_files)
                return
            if head is None:
                if previous is not None:
                    raise HistoryError('UNKNOWN_CONTRACT')
                db.execute('INSERT INTO lineages(id,head,max_revisions) VALUES (?,?,?)',
                           (lineage, contract_digest, cap))
            else:
                if head[0] != previous or not isinstance(reason, str) or not reason.strip():
                    raise HistoryError('CONTRACT_CHANGE_REVIEW_REQUIRED')
                old = self._contract_at(db, lineage, previous)
                old_policy = self._policy(old)
                if old_policy and policy and old_policy['version'] != policy['version']:
                    if policy['version'] < old_policy['version']:
                        raise HistoryError('REPAIR_POLICY_DOWNGRADE')
                    if (old_policy['version'] == 2 and policy['version'] == 3
                            and old.get('criteria') == contract_dict.get('criteria')
                            and old.get('checklist') == contract_dict.get('checklist')):
                        raise HistoryError('PROGRESS_REVIEW_REQUIRED')
                db.execute('UPDATE lineages SET head=? WHERE id=?', (contract_digest, lineage))
                if cap is not None:
                    # The original ceiling holds even if no attempt has yet run.
                    db.execute('UPDATE lineages SET max_revisions=min(coalesce(max_revisions,?),?) WHERE id=?',
                               (cap, cap, lineage))
            db.execute('INSERT INTO contracts VALUES (?,?,?,?,?)',
                       (lineage, contract_digest, body, previous, reason))
            if head is not None:
                self._record_checker_review(db, lineage, contract_digest, reason,
                                            checker_digests, checker_review_files)

    def executable_relocations(self, lineage, contract):
        with closing(self._connect()) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='executable_relocations'").fetchone() is None:
                return []
            return [json.loads(row[0]) for row in db.execute(
                "SELECT body FROM executable_relocations WHERE lineage=? AND contract=? ORDER BY original",
                (lineage, contract))]

    def record_executable_relocation(self, record):
        scope = record['task'], record['contract'], record['original']
        body = _json(record)
        with self._write() as db:
            if self._lineage(db, scope[0])['head'] != scope[1]:
                raise HistoryError('STALE_CONTRACT')
            db.execute("""CREATE TABLE IF NOT EXISTS executable_relocations (
                lineage TEXT NOT NULL, contract TEXT NOT NULL, original TEXT NOT NULL,
                body TEXT NOT NULL, recorded_at TEXT NOT NULL, PRIMARY KEY(lineage,contract,original),
                FOREIGN KEY(lineage,contract) REFERENCES contracts(lineage,digest))""")
            prior = db.execute("SELECT body FROM executable_relocations WHERE lineage=? AND contract=? AND original=?",
                               scope).fetchone()
            if prior:
                if prior[0] != body:
                    raise HistoryError('RELOCATION_CONFLICT')
                return
            if db.execute("SELECT 1 FROM runs WHERE lineage=? AND state='OUTCOME_UNKNOWN' LIMIT 1",
                          (scope[0],)).fetchone():
                raise HistoryError('OUTCOME_UNKNOWN')
            db.execute("INSERT INTO executable_relocations VALUES (?,?,?,?,?)", (*scope, body, _now()))

    def contract(self, lineage):
        with closing(self._connect()) as db:
            row = db.execute('''SELECT c.digest,c.body FROM lineages l JOIN contracts c
                                ON c.lineage=l.id AND c.digest=l.head WHERE l.id=?''', (lineage,)).fetchone()
            if row is None:
                raise HistoryError('UNKNOWN_CONTRACT')
            return row[0], json.loads(row[1])

    @staticmethod
    def _contract_at(db, lineage, digest):
        row = db.execute('SELECT body FROM contracts WHERE lineage=? AND digest=?',
                         (lineage, digest)).fetchone()
        if row is None:
            raise HistoryError('UNKNOWN_CONTRACT')
        return json.loads(row['body'])

    def contract_at(self, lineage, digest):
        with closing(self._connect()) as db:
            return self._contract_at(db, lineage, digest)

    @staticmethod
    def _resume_record(db, lineage, successor):
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='progress_resumes'").fetchone()
        if not exists:
            return None
        row = db.execute('SELECT receipt FROM progress_resumes WHERE task=? AND successor=?',
                         (lineage, successor)).fetchone()
        return json.loads(row['receipt']) if row else None

    def resume_context(self, lineage, successor):
        """The approved starting point for an agent that still needs to make its first repair."""
        with closing(self._connect()) as db, db:
            db.execute('BEGIN')
            if self._lineage(db, lineage)['head'] != successor:
                return None
            attempted = db.execute('SELECT 1 FROM runs WHERE lineage=? AND contract_digest=? LIMIT 1',
                                   (lineage, successor)).fetchone()
            return None if attempted else self._resume_record(db, lineage, successor)

    @staticmethod
    def _resume_limits(db, task, last):
        used = db.execute('SELECT sum(calls),sum(seconds) FROM runs WHERE lineage=?', (task['id'],)).fetchone()
        remaining = dict(remaining_revisions=task['max_revisions']+1-last['attempt'],
                         remaining_calls=task['max_calls']-used[0], remaining_seconds=task['max_seconds']-used[1],
                         remaining_requests=task['max_requests']-task['requests_used'])
        for key, required, code in (('remaining_revisions', 1, 'REVISION_LIMIT'),
                                    ('remaining_calls', last['calls'], 'CALL_BUDGET'),
                                    ('remaining_seconds', last['seconds'], 'TIME_BUDGET'),
                                    ('remaining_requests', 1, 'REQUEST_BUDGET')):
            if remaining[key] < required:
                raise HistoryError(code)
        return remaining

    def _replay_resume(self, db, task, source, frozen, policy):
        previous = best = None
        ids = {item['id'] for item in frozen['checklist']['items']}
        for row in db.execute('SELECT * FROM runs WHERE lineage=? AND contract_digest=? ORDER BY attempt',
                              (task['id'], source)):
            if row['state'] != 'FINISHED' or not row['finished_at']:
                raise HistoryError('OUTCOME_UNKNOWN')
            current = self._view(row, task['max_revisions'])
            result = current['result']
            if (not result or result.get('verdict') != 'CHANGES_REQUIRED' or
                    any('checker_input_digest' in value for value in result.get('receipts', {}).values())):
                raise HistoryError('PROGRESS_RESUME_INELIGIBLE')
            decision, stop = progress.assess(policy, ids, current, result, previous=previous, best=best,
                                             uncertain=False)
            if stop:
                raise HistoryError('PROGRESS_RESUME_INELIGIBLE', details={'attempt': row['attempt'], 'stop_reason': stop})
            result['progress'] = decision
            if decision['best_run_id'] == current['run_id']:
                best = current
            previous = current
        decision = previous['result']['progress']
        if decision.get('continuation_basis') not in ('metric_gain', 'coverage_gain'):
            raise HistoryError('PROGRESS_RESUME_INELIGIBLE')
        return decision

    @staticmethod
    def _successor(source, relocated):
        """Service proves the path relocation; history independently preserves all non-path criteria."""
        criteria = source.get('criteria')
        if relocated is not None and relocated != criteria:
            if not criteria or set(criteria) != set(relocated):
                raise HistoryError('PROGRESS_CRITERIA_CHANGED')
            movable = {'root', 'config', 'programs'}
            if any(criteria[k] != relocated[k] for k in criteria.keys() - movable):
                raise HistoryError('PROGRESS_CRITERIA_CHANGED')
            old, new = criteria['programs'], relocated['programs']
            if set(old) != set(new) or any(
                    old[k] != new[k] and not (isinstance(old[k], list) and isinstance(new[k], list)
                    and len(old[k]) == len(new[k]) == 3 and old[k][2] == new[k][2]) for k in old):
                raise HistoryError('PROGRESS_CRITERIA_CHANGED')
        frozen = dict(source, repair_policy={**source['repair_policy'], 'version': 3})
        if relocated is not None:
            frozen['criteria'] = relocated
        return frozen

    def resume_progress(self, lineage, *, contract, run_id, snapshot, reason, apply=False, successor_criteria=None):
        """Preview or adopt a reviewed successor without modifying any source receipt or reservation."""
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 4096:
            raise HistoryError('INVALID_RESUME_REASON')
        if apply and self.readonly:
            raise HistoryError('READ_ONLY_HISTORY')
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE' if apply else 'BEGIN')
            task = self._lineage(db, lineage)
            source = self._contract_at(db, lineage, contract)
            if inputs.digest(source) != contract:
                raise HistoryError('CONTRACT_DIGEST_CONFLICT')
            old_policy = self._policy(source)
            if not old_policy or old_policy['version'] != 2:
                raise HistoryError('PROGRESS_RESUME_INELIGIBLE')
            frozen = self._successor(source, successor_criteria)
            successor = inputs.digest(frozen)
            event = self._resume_record(db, lineage, successor)
            if event:
                if (task['head'] != successor or event['previous_contract'] != contract
                        or (run_id, snapshot, reason) != (event['run_id'], event['snapshot'], event['reason'])):
                    raise HistoryError('PROGRESS_RESUME_CONFLICT')
                return event
            if task['head'] != contract:
                raise HistoryError('STALE_CONTRACT')
            if db.execute('SELECT 1 FROM contracts WHERE lineage=? AND digest=?', (lineage, successor)).fetchone():
                raise HistoryError('PROGRESS_RESUME_CONFLICT')
            last = db.execute('SELECT * FROM runs WHERE lineage=? ORDER BY attempt DESC LIMIT 1', (lineage,)).fetchone()
            if (not last or last['run_id'] != run_id or last['input_digest'] != snapshot
                    or last['contract_digest'] != contract or last['state'] != 'FINISHED'
                    or last['stop_reason'] != 'NO_PROGRESS'):
                raise HistoryError('PROGRESS_RESUME_INELIGIBLE')
            remaining = self._resume_limits(db, task, last)
            decision = self._replay_resume(db, task, contract, frozen, self._policy(frozen))
            event = dict(task=lineage, previous_contract=contract, contract=successor, run_id=run_id, snapshot=snapshot,
                         reason=reason, progress=decision, **remaining, state='ELIGIBLE')
            if apply:
                event.update(state='APPLIED', reviewed_at=_now())
                db.execute('INSERT INTO contracts VALUES (?,?,?,?,?)', (lineage, successor, _json(frozen), contract, reason))
                db.execute('UPDATE lineages SET head=? WHERE id=?', (successor, lineage))
                db.execute("""CREATE TABLE IF NOT EXISTS progress_resumes (
                    task TEXT NOT NULL, successor TEXT NOT NULL, receipt TEXT NOT NULL,
                    PRIMARY KEY(task,successor), FOREIGN KEY(task,successor) REFERENCES contracts(lineage,digest)
                )""")
                db.execute('INSERT INTO progress_resumes VALUES (?,?,?)', (lineage, successor, _json(event)))
            return event

    @staticmethod
    def _feedback_review(db, contract, run_id):
        table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='feedback_reviews'").fetchone()
        if table:
            row = db.execute('SELECT receipt FROM feedback_reviews WHERE contract=? AND run_id=?',
                             (contract, run_id)).fetchone()
            if row:
                return json.loads(row[0])
        return None

    def active_feedback_review(self, lineage, contract, run_id):
        """Advice about a waiver exists only while the reviewed stop is the latest reservation."""
        with closing(self._connect()) as db, db:
            db.execute('BEGIN')
            last = db.execute('SELECT run_id FROM runs WHERE lineage=? ORDER BY attempt DESC LIMIT 1',
                              (lineage,)).fetchone()
            if last and last[0] == run_id and self._lineage(db, lineage)['head'] == contract:
                return self._feedback_review(db, contract, run_id)
            return None

    def resume_feedback(self, lineage, contract, run_id, snapshot, reason, *, approved=None):
        """One exact operator review per contract. Admission still reserves each run normally."""
        if approved is not None and self.readonly:
            raise HistoryError('READ_ONLY_HISTORY')
        inputs.word(reason)
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE' if approved is not None else 'BEGIN')
            task = self._lineage(db, lineage)
            if task['head'] != contract:
                raise HistoryError('STALE_CONTRACT')
            frozen = self._contract_at(db, lineage, contract)
            policy = self._policy(frozen)
            last = db.execute('SELECT * FROM runs WHERE lineage=? ORDER BY attempt DESC LIMIT 1',
                              (lineage,)).fetchone()
            if (not policy or policy.get('design_recovery') != 1 or policy['version'] != 3
                    or not last or last['run_id'] != run_id or last['input_digest'] != snapshot
                    or last['contract_digest'] != contract or last['state'] != 'FINISHED'
                    or last['stop_reason'] != 'NO_PROGRESS'):
                raise HistoryError('FEEDBACK_RESUME_INELIGIBLE')
            result = json.loads(last['result'])
            decision = result['progress']
            passed = sorted(r['id'] for r in result['items'] if r['status'] == 'PASS')
            if (result.get('design_feedback_revision') is not None or result.get('issue')
                    or result.get('verdict') != 'CHANGES_REQUIRED'
                    or result.get('snapshot') != snapshot or result.get('observed_after') != snapshot
                    or not decision.get('design_repair')
                    or any(r['status'] not in ('PASS', 'FAIL') for r in result['items'])
                    or set(passed) != set(decision['design_recovery_state']['protected_items'])):
                raise HistoryError('FEEDBACK_RESUME_INELIGIBLE')
            previous = db.execute('SELECT result FROM runs WHERE lineage=? AND contract_digest=? AND attempt=?',
                                  (lineage, contract, last['attempt'] - 1)).fetchone()
            evidence = guidance.design_repair_evidence(result, json.loads(previous[0]) if previous else None)
            repair_items = set(decision['design_repair']['items'])
            if not any(region['item'] in repair_items for region in evidence.get('regions', [])):
                raise HistoryError('NEW_DESIGN_FEEDBACK_REQUIRED')
            existing = self._feedback_review(db, contract, run_id)
            if existing:
                if (existing['reason'] != reason or existing['evidence_sha256'] != inputs.digest(evidence)
                        or (approved is not None and approved != existing['review_sha256'])):
                    raise HistoryError('FEEDBACK_REVIEW_CONFLICT')
                return {**existing, 'evidence': evidence}
            table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='feedback_reviews'").fetchone()
            if table and db.execute('SELECT 1 FROM feedback_reviews WHERE task=? AND contract=?',
                                    (lineage, contract)).fetchone():
                raise HistoryError('FEEDBACK_REVIEW_ALREADY_SPENT')
            limits = self._resume_limits(db, task, last)
            record = dict(task=lineage, contract=contract, run_id=run_id, snapshot=snapshot, reason=reason,
                          evidence_sha256=inputs.digest(evidence), protected_items=passed, attempt=last['attempt'],
                          stagnant_attempts=decision['stagnant_attempts'], **limits)
            review = inputs.digest(record)
            record.update(review_sha256=review, applied=approved is not None)
            if approved is not None:
                if approved != review:
                    raise HistoryError('FEEDBACK_REVIEW_DIGEST_MISMATCH')
                db.execute("""CREATE TABLE IF NOT EXISTS feedback_reviews (
                    task TEXT NOT NULL, contract TEXT NOT NULL, run_id TEXT UNIQUE NOT NULL REFERENCES runs,
                    receipt TEXT NOT NULL, PRIMARY KEY(task,contract),
                    FOREIGN KEY(task,contract) REFERENCES contracts(lineage,digest)
                )""")
                record['reviewed_at'] = _now()
                db.execute('INSERT INTO feedback_reviews VALUES (?,?,?,?)', (lineage, contract, run_id, _json(record)))
            return {**record, 'evidence': evidence}

    @staticmethod
    def _budget_revision(db, lineage):
        if db.execute('PRAGMA user_version').fetchone()[0] == _BASE_SCHEMA_VERSION:
            return 0
        return db.execute('SELECT coalesce(max(revision),0) FROM time_budget_changes WHERE task=?',
                          (lineage,)).fetchone()[0]

    @staticmethod
    def _time_cost(limit, used, required):
        return {'max_seconds': limit, 'used_seconds': used, 'remaining_seconds': limit - used,
                'required_seconds': required, 'shortfall_seconds': max(0, used + required - limit)}

    def _budget_state(self, db, task):
        used = db.execute('SELECT coalesce(sum(seconds),0) FROM runs WHERE lineage=?',
                          (task['id'],)).fetchone()[0]
        last = db.execute('SELECT run_id,state FROM runs WHERE lineage=? ORDER BY attempt DESC LIMIT 1',
                          (task['id'],)).fetchone()
        limit = task['max_seconds'] if task['max_seconds'] is not None else DEFAULT_TIME_BUDGET
        state = dict(task=task['id'], contract=task['head'], max_seconds=limit, used_seconds=used,
                     remaining_seconds=limit - used, revision=self._budget_revision(db, task['id']),
                     last_run_id=last['run_id'] if last else None)
        return state, last

    def time_budget(self, lineage, *, include_changes=True):
        with closing(self._connect()) as db, db:
            db.execute('BEGIN')
            state, _ = self._budget_state(db, self._lineage(db, lineage))
            if include_changes:
                state['changes'] = []
                if state['revision']:
                    events = db.execute('SELECT * FROM time_budget_changes WHERE task=? ORDER BY revision',
                                        (lineage,))
                    state['changes'] = [dict(row) for row in events]
            return state

    def preview_reservation(self, lineage, contract, snapshot, *, calls, seconds):
        """Cost of a fresh official run. Read the caps and all counters in one transaction."""
        with closing(self._connect()) as db, db:
            db.execute('BEGIN')
            task = self._lineage(db, lineage)
            if task['head'] != contract:
                raise HistoryError('STALE_CONTRACT')
            policy = self._policy(self._contract_at(db, lineage, contract))
            revision = self._budget_revision(db, lineage)
            stamp = 'budget_revision' if revision else '0 AS budget_revision'
            previous = db.execute(f'SELECT run_id,contract_digest,stop_reason,{stamp} FROM runs '
                                  'WHERE lineage=? ORDER BY attempt DESC LIMIT 1', (lineage,)).fetchone()
            stop = self._active_stop(db, previous, contract, policy is not None, revision)
            issues = [stop] if stop else []
            def measured(signature):
                return db.execute('SELECT 1 FROM runs WHERE lineage=? AND contract_digest=? AND input_digest=?',
                                  (lineage, signature, snapshot)).fetchone() is not None
            if measured(contract):
                issues.append('SNAPSHOT_ALREADY_SUBMITTED')
            elif policy and policy['version'] == 3:
                bridge = self._resume_record(db, lineage, contract)
                if bridge and measured(bridge['previous_contract']):
                    issues.append('PREVIOUS_SNAPSHOT')
            attempts, used_calls, used_seconds = db.execute(
                'SELECT count(*),coalesce(sum(calls),0),coalesce(sum(seconds),0) FROM runs WHERE lineage=?',
                (lineage,)).fetchone()
            def cap(key, default):
                return default if task[key] is None else task[key]
            max_revisions = cap('max_revisions', policy['max_revisions'] if policy else DEFAULT_LEGACY_REVISIONS)
            result = {}
            for name, limit, used, required, issue in (
                    ('attempts', max_revisions + 1, attempts, 1, 'REVISION_LIMIT'),
                    ('requests', cap('max_requests', DEFAULT_REQUEST_BUDGET), task['requests_used'], 1, 'REQUEST_BUDGET'),
                    ('calls', cap('max_calls', DEFAULT_CALL_BUDGET), used_calls, calls, 'CALL_BUDGET'),
                    ('seconds', cap('max_seconds', DEFAULT_TIME_BUDGET), used_seconds, seconds, 'TIME_BUDGET')):
                remaining = limit - used
                short = max(0, required - remaining)
                result[name] = dict(limit=limit, used=used, remaining=remaining, required=required, shortfall=short)
                if short and issue not in issues:
                    issues.append(issue)
            return result, issues

    def set_time_budget(self, lineage, *, contract, expected_limit, expected_used, expected_revision,
                        new_limit, change_id, reason):
        """Set the absolute task limit once against the operator's reviewed state."""
        if self.readonly:
            raise HistoryError('READ_ONLY_HISTORY')
        numbers = (expected_limit, expected_used, expected_revision, new_limit)
        if (any(type(n) is not int or not 0 <= n < 2**31 for n in numbers) or new_limit == 0
                or not isinstance(change_id, str) or not change_id.strip() or len(change_id) > 256
                or not isinstance(contract, str) or not contract.strip()
                or not isinstance(reason, str) or not reason.strip() or len(reason) > 4096):
            raise HistoryError('INVALID_BUDGET_CHANGE')
        requested = dict(task=lineage, contract=contract, change_id=change_id, revision=expected_revision + 1,
                         old_limit=expected_limit, new_limit=new_limit, used_seconds=expected_used, reason=reason)
        with self._write() as db:
            state, last = self._budget_state(db, self._lineage(db, lineage))
            if state['revision']:
                prior = db.execute('SELECT * FROM time_budget_changes WHERE task=? AND change_id=?',
                                   (lineage, change_id)).fetchone()
                if prior:
                    if any(prior[k] != v for k, v in requested.items()):
                        raise HistoryError('BUDGET_CHANGE_CONFLICT')
                    return dict(prior)
            if (state['contract'], state['max_seconds'], state['used_seconds'], state['revision']) != (
                    contract, expected_limit, expected_used, expected_revision):
                raise HistoryError('BUDGET_STATE_CHANGED')
            if last and last['state'] == 'OUTCOME_UNKNOWN':
                raise HistoryError('OUTCOME_UNKNOWN')
            if new_limit == expected_limit or (new_limit < expected_limit and (last or expected_revision)):
                raise HistoryError('INVALID_BUDGET_CHANGE')
            if db.execute('PRAGMA user_version').fetchone()[0] == _BASE_SCHEMA_VERSION:
                for statement in _BUDGET_MIGRATION:
                    db.execute(statement)
                db.execute(f'PRAGMA user_version={_BUDGET_SCHEMA_VERSION}')
            event = dict(requested, last_run_id=state['last_run_id'], changed_at=_now())
            db.execute('''INSERT INTO time_budget_changes
                       (task,contract,change_id,revision,old_limit,new_limit,used_seconds,reason,last_run_id,changed_at)
                       VALUES (:task,:contract,:change_id,:revision,:old_limit,:new_limit,:used_seconds,
                               :reason,:last_run_id,:changed_at)''', event)
            db.execute('UPDATE lineages SET max_seconds=? WHERE id=?', (new_limit, lineage))
            return event

    def begin(self, lineage, contract_digest, request_id, input_digest, *, max_revisions=None,
              max_calls=DEFAULT_CALL_BUDGET, max_seconds=DEFAULT_TIME_BUDGET,
              max_requests=DEFAULT_REQUEST_BUDGET, calls=1, seconds=1, recovery_run_id=None):
        """Return (should_dispatch, run). Budgets reserve worst-case checker cost.

        A crashed process can leave the first state permanently OUTCOME_UNKNOWN.
        An exact duplicate can look up the record but must never take over its work.
        """
        limits = (DEFAULT_LEGACY_REVISIONS if max_revisions is None else max_revisions, max_calls, max_seconds, max_requests)
        if any(type(x) is not int or x < 0 or x >= 2**31 for x in (*limits, calls, seconds)):
            raise HistoryError('INVALID_BUDGET')
        if not isinstance(request_id, str) or not request_id.strip():
            raise HistoryError('INVALID_REQUEST_ID')
        with self._write() as db:
            task = self._lineage(db, lineage)
            contract = db.execute('SELECT body FROM contracts WHERE lineage=? AND digest=?',
                                  (lineage, task['head'])).fetchone()
            policy = self._policy(json.loads(contract[0]))
            if task['max_calls'] is None:
                cap = task['max_revisions']
                if policy is not None:
                    cap = min(cap, policy['max_revisions']) if cap is not None else policy['max_revisions']
                if cap is not None:
                    limits = (cap if max_revisions is None else min(cap, max_revisions), *limits[1:])
                db.execute('''UPDATE lineages SET max_revisions=?,max_calls=?,max_seconds=coalesce(max_seconds,?),max_requests=?
                              WHERE id=?''', (*limits, lineage))
                task = self._lineage(db, lineage)
            alias = db.execute('SELECT run_id FROM requests WHERE lineage=? AND id=?',
                               (lineage, request_id)).fetchone()
            if alias:
                row = self._run(db, alias[0])
                if row['input_digest'] != input_digest or row['contract_digest'] != contract_digest:
                    raise HistoryError('REQUEST_CONFLICT')
            # Exact known IDs stay readable even when the submission budget is spent.
            if task['requests_used'] < task['max_requests']:
                db.execute('UPDATE lineages SET requests_used=requests_used+1 WHERE id=?', (lineage,))
            elif not alias:
                if policy:
                    last = db.execute('SELECT state FROM runs WHERE lineage=? ORDER BY attempt DESC LIMIT 1',
                                      (lineage,)).fetchone()
                    if last and last['state'] == 'OUTCOME_UNKNOWN':
                        raise HistoryError('OUTCOME_UNKNOWN')
                raise HistoryError('REQUEST_BUDGET')
            if alias:
                return False, self._view(row, task['max_revisions'])
            if task['head'] != contract_digest:
                raise HistoryError('STALE_CONTRACT')
            existing = db.execute('''SELECT * FROM runs WHERE lineage=? AND contract_digest=?
                                     AND input_digest=?''', (lineage, contract_digest, input_digest)).fetchone()
            if existing:
                db.execute('INSERT INTO requests VALUES (?,?,?)', (lineage, request_id, existing['run_id']))
                return False, self._view(existing, task['max_revisions'])
            bridge = self._resume_record(db, lineage, contract_digest) if policy and policy['version'] == 3 else None
            if bridge and db.execute('SELECT 1 FROM runs WHERE lineage=? AND contract_digest=? AND input_digest=?',
                                     (lineage, bridge['previous_contract'], input_digest)).fetchone():
                raise HistoryError('PREVIOUS_SNAPSHOT')
            previous = db.execute('SELECT * FROM runs WHERE lineage=? ORDER BY attempt DESC LIMIT 1',
                                  (lineage,)).fetchone()
            revision = self._budget_revision(db, lineage)
            stop = self._active_stop(db, previous, task['head'], policy is not None, revision)
            if stop:
                if stop == 'TIME_BUDGET':
                    state, _ = self._budget_state(db, task)
                    raise HistoryError(stop, details=self._time_cost(task['max_seconds'], state['used_seconds'], seconds))
                raise HistoryError(stop)
            # A recovery is another separately reserved run. Recheck the parent
            # under the writer lock so a stale status cannot restart an old chain.
            required_parent = None
            if (previous and previous['contract_digest'] == contract_digest
                    and previous['result'] and json.loads(previous['result']).get('snapshot_recovery_allowed') is True):
                required_parent = previous['run_id']
            if recovery_run_id != required_parent:
                raise HistoryError('RECOVERY_PARENT_CHANGED')
            count, used_calls, used_seconds = db.execute('''SELECT count(*),coalesce(sum(calls),0),
                coalesce(sum(seconds),0) FROM runs WHERE lineage=?''', (lineage,)).fetchone()
            if count > task['max_revisions']:
                raise HistoryError('REVISION_LIMIT')
            if used_calls + calls > task['max_calls']:
                raise HistoryError('CALL_BUDGET')
            if used_seconds + seconds > task['max_seconds']:
                raise HistoryError('TIME_BUDGET', details=self._time_cost(task['max_seconds'], used_seconds, seconds))
            run_id = uuid4().hex
            columns = 'run_id,lineage,contract_digest,input_digest,attempt,state,started_at,failures,stop_reason,calls,seconds'
            values = (run_id, lineage, contract_digest, input_digest, count+1, 'OUTCOME_UNKNOWN',
                      _now(), '[]', 'OUTCOME_UNKNOWN', calls, seconds)
            if revision:
                columns += ',budget_revision'
                values += (revision,)
            db.execute(f'INSERT INTO runs({columns}) VALUES ({",".join("?" for _ in values)})', values)
            db.execute('INSERT INTO requests VALUES (?,?,?)', (lineage, request_id, run_id))
            return True, self._view(self._run(db, run_id), task['max_revisions'])

    @staticmethod
    def _run_contract(db, row):
        record = db.execute('SELECT body FROM contracts WHERE lineage=? AND digest=?',
                            (row['lineage'], row['contract_digest'])).fetchone()
        return json.loads(record[0])

    def _incumbent(self, db, prior, limit, candidate='best'):
        if candidate not in ('best', 'coverage'):
            raise ValueError("candidate must be best or coverage")
        if prior is None:
            return None
        decision = (prior['result'] or {}).get('progress', {})
        if candidate == 'coverage':
            saved = decision.get('coverage_candidate') or {}
            run_id, snapshot, attempt = saved.get('run_id'), saved.get('snapshot'), saved.get('attempt')
        else:
            run_id = decision.get('best_run_id')
            snapshot, attempt = decision.get('best_snapshot'), decision.get('best_attempt')
        if not run_id:
            return None
        best = self._run(db, run_id)
        allowed_contracts = {prior['contract_digest']}
        if best['contract_digest'] != prior['contract_digest']:
            bridge = self._resume_record(db, prior['lineage'], prior['contract_digest'])
            if bridge:
                allowed_contracts.add(bridge['previous_contract'])
        if (best['lineage'] != prior['lineage'] or best['contract_digest'] not in allowed_contracts
                or best['attempt'] > prior['attempt'] or best['state'] != 'FINISHED'
                or best['input_digest'] != snapshot or best['attempt'] != attempt):
            raise HistoryError('INCUMBENT_MISMATCH')
        return self._view(best, limit)

    def _resume_prior(self, db, lineage, successor, limit):
        bridge = self._resume_record(db, lineage, successor)
        if bridge is None:
            return None
        prior = self._view(self._run(db, bridge['run_id']), limit)
        prior['result']['progress'] = bridge['progress']
        return prior

    def _assess(self, db, row, task, contract, result, uncertain):
        history = db.execute('''SELECT * FROM runs WHERE lineage=? AND contract_digest=?
                                AND attempt<? ORDER BY attempt DESC''',
                             (row['lineage'], row['contract_digest'], row['attempt']))
        prior = None
        for entry in history:
            candidate = self._view(entry, task['max_revisions'])
            if candidate['state'] != 'FINISHED' or candidate['result'] is None:
                raise HistoryError('OUTCOME_UNKNOWN')
            if 'snapshot_recovery_allowed' not in candidate['result']:
                prior = candidate
                break
        # A mixed-snapshot observation is neither a comparable predecessor nor
        # a failure against a retained best. Its reservation still counts.
        if prior is None and contract['repair_policy']['version'] == 3:
            prior = self._resume_prior(db, row['lineage'], row['contract_digest'], task['max_revisions'])
        best = self._incumbent(db, prior, task['max_revisions'])
        expected_ids = {i['id'] for i in contract['checklist']['items']}
        policy = self._policy(contract)
        pages = ({'design:' + case['id']: case['reference'] for case in contract['design_cases']}
                 if policy.get('design_recovery') == 1 else None)
        return progress.assess(policy, expected_ids, row, result,
                               previous=prior, best=best, uncertain=uncertain, design_pages=pages)

    def preview_progress(self, run_id, result, uncertain=False):
        """Read the current comparison; finish repeats it inside its write transaction."""
        with closing(self._connect()) as db, db:
            db.execute('BEGIN')
            row = self._run(db, run_id)
            if row['finished_at'] is not None:
                raise HistoryError('RUN_ALREADY_RECORDED')
            task = self._lineage(db, row['lineage'])
            if task['head'] != row['contract_digest']:
                return {}, 'STALE'
            contract = self._run_contract(db, row)
            if 'repair_policy' not in contract:
                return {}, None
            return self._assess(db, row, task, contract, result, uncertain)

    def preview_best(self, run_id, result, uncertain=False, *, include_coverage=False):
        comparison, reason = self.preview_progress(run_id, result, uncertain)
        coverage = comparison.get('coverage_candidate') or {}
        return reason is None and (comparison.get('best_run_id') == run_id
                                   or (include_coverage and coverage.get('run_id') == run_id))

    def finish(self, run_id, result, *, failures, uncertain=False, settled_target_change=False):
        signatures = {tuple(sig) for sig in failures}
        if any(len(sig) != 3 or not all(isinstance(v,str) and v for v in sig) for sig in signatures):
            raise HistoryError('INVALID_FAILURE_SIGNATURE')
        with self._write() as db:
            row = self._run(db, run_id)
            if row['finished_at'] is not None:
                raise HistoryError('RUN_ALREADY_RECORDED')
            task = self._lineage(db, row['lineage'])
            contract = self._run_contract(db, row)
            if 'repair_policy' in contract:
                if task['head'] != row['contract_digest']:
                    result = {**result, 'verdict': 'STALE', 'issue': 'CONTRACT_CHANGED'}
                comparison, reason = self._assess(db, row, task, contract, result, uncertain)
                result = {**result, 'progress': comparison}
                if (settled_target_change and reason == 'STALE' and not uncertain
                        and contract['repair_policy']['version'] == 3
                        and result.get('issue') == 'TARGET_CHANGED'
                        and result.get('snapshot') == row['input_digest']
                        and result.get('observed_after') and result['observed_after'] != row['input_digest']):
                    last = db.execute('SELECT result FROM runs WHERE lineage=? AND contract_digest=? '
                                      'AND attempt<? ORDER BY attempt DESC LIMIT 1',
                                      (row['lineage'], row['contract_digest'], row['attempt'])).fetchone()
                    first_drift = not last or 'snapshot_recovery_allowed' not in json.loads(last[0])
                    result['snapshot_recovery_allowed'] = first_drift
                    if first_drift:
                        reason = None
            else:
                # Old contracts retain the rule that was in force when registered.
                recent = db.execute('SELECT failures FROM runs WHERE lineage=? AND attempt<? ORDER BY attempt DESC LIMIT 2',
                                    (row['lineage'], row['attempt'])).fetchall()
                reason = 'OUTCOME_UNKNOWN' if uncertain else _failure_stop(signatures, recent)
            if not uncertain and (result.get('issue') == 'CHECKER_REVIEW_REQUIRED' or
                    any('checker_input_digest' in receipt for receipt in result.get('receipts', {}).values())):
                reason = 'CHECKER_REVIEW_REQUIRED'
            if (signatures or result.get('snapshot_recovery_allowed')) and reason is None:
                used_calls, used_seconds = db.execute('SELECT sum(calls),sum(seconds) FROM runs WHERE lineage=?',
                                                      (row['lineage'],)).fetchone()
                # A revision re-runs this exact contract's checker plan. Reserve
                # room for the whole next plan when advising an automatic retry.
                next_calls = row['calls'] if 'repair_policy' in contract else 0
                next_seconds = row['seconds'] if 'repair_policy' in contract else 0
                if row['attempt'] >= task['max_revisions'] + 1:
                    reason = 'REVISION_LIMIT'
                elif used_calls >= task['max_calls'] or used_calls + next_calls > task['max_calls']:
                    reason = 'CALL_BUDGET'
                elif used_seconds >= task['max_seconds'] or used_seconds + next_seconds > task['max_seconds']:
                    reason = 'TIME_BUDGET'
                elif task['requests_used'] >= task['max_requests']:
                    reason = 'REQUEST_BUDGET'
            if 'repair_policy' in contract and reason and comparison.get('targeted_continuation'):
                result['progress']['targeted_continuation'] = False
            db.execute('''UPDATE runs SET result=?,failures=?,state=?,finished_at=?,stop_reason=?
                          WHERE run_id=?''', (_json(result), _json(sorted(signatures)), 'OUTCOME_UNKNOWN' if uncertain
                          else 'FINISHED', _now(), reason, run_id))
            return self._view(self._run(db, run_id), task['max_revisions'])

    @staticmethod
    def _active_stop(db, row, head, has_progress_policy, budget_revision):
        if not row:
            return None
        reason = row['stop_reason']
        if (reason == 'NO_PROGRESS' and row['contract_digest'] == head
                and History._feedback_review(db, head, row['run_id'])):
            return None
        if reason == 'CHECKER_REVIEW_REQUIRED':
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='checker_reviews'").fetchone()
            if exists and db.execute('SELECT 1 FROM checker_reviews WHERE contract=? AND run_id=?',
                                     (head, row['run_id'])).fetchone():
                return None
            return reason
        # The receipt is immutable. Only a budget amendment after this run
        # allows admission to check its time cost again against the new ceiling.
        if reason == 'TIME_BUDGET' and budget_revision:
            if budget_revision > row['budget_revision']:
                return None
        if row['contract_digest'] != head:
            if reason in progress.CONTRACT_STOPS:
                return None
            # Moving an old lineage to the reviewed policy releases its legacy
            # repetition stop. A legacy-to-legacy revision keeps its old behavior.
            if has_progress_policy and reason in {'REPEATED_FAILURE', 'OSCILLATION'}:
                return None
        return reason

    def lineage_stop(self, lineage, *, next_seconds=None, next_calls=None):
        with closing(self._connect()) as db, db:
            db.execute('BEGIN')
            revision = self._budget_revision(db, lineage)
            stamp = 'budget_revision' if revision else '0 AS budget_revision'
            row = db.execute(f'''SELECT run_id,contract_digest,stop_reason,attempt,calls,seconds,{stamp}
                                FROM runs WHERE lineage=? ORDER BY attempt DESC LIMIT 1''',
                             (lineage,)).fetchone()
            if row is None:
                return None
            task = self._lineage(db, lineage)
            same_contract = row['contract_digest'] == task['head']
            at_limit = task['requests_used'] >= task['max_requests']
            if not row['stop_reason'] and not at_limit:
                return None
            head_body = db.execute('SELECT body FROM contracts WHERE lineage=? AND digest=?',
                                   (lineage, task['head'])).fetchone()[0]
            has_policy = 'repair_policy' in json.loads(head_body)
            reason = self._active_stop(db, row, task['head'], has_policy, revision)
            if not reason and (row['stop_reason'] == 'TIME_BUDGET' or (same_contract and row['stop_reason'] == 'NO_PROGRESS')):
                used_calls, used_seconds = db.execute('SELECT sum(calls),sum(seconds) FROM runs WHERE lineage=?',
                                                       (lineage,)).fetchone()
                calls = row['calls'] if next_calls is None else next_calls
                seconds = row['seconds'] if next_seconds is None else next_seconds
                if row['attempt'] > task['max_revisions']:
                    return 'REVISION_LIMIT'
                if used_calls + calls > task['max_calls']:
                    return 'CALL_BUDGET'
                if used_seconds + seconds > task['max_seconds']:
                    return 'TIME_BUDGET'
                if at_limit:
                    return 'REQUEST_BUDGET'
            if reason or not has_policy or not at_limit:
                return reason
            # Aliases spend requests without creating attempts. A previously
            # successful check needs no further request in order to report.
            if same_contract:
                last = self._run(db, row['run_id'])
                if json.loads(last['result'])['verdict'] == 'PASSED':
                    return None
            return 'REQUEST_BUDGET'

    def latest(self, lineage, contract_digest, *, before=None):
        """Return the last reservation of the exact contract, including an unsettled one."""
        with closing(self._connect()) as db:
            query = '''SELECT r.*,l.max_revisions FROM runs r JOIN lineages l ON r.lineage=l.id
                       WHERE r.lineage=? AND r.contract_digest=?'''
            params = [lineage, contract_digest]
            if before is not None:
                query += ' AND r.attempt<?'
                params.append(before)
            row = db.execute(query + ' ORDER BY r.attempt DESC LIMIT 1', params).fetchone()
            if row is None:
                return None
            run = dict(row)
            limit = run.pop('max_revisions')
            return self._view(run, limit)

    def best_before(self, lineage, contract_digest, attempt, *, candidate='best'):
        """Read the selected checkpoint known at or before an attempt, including an interrupted one."""
        with closing(self._connect()) as db, db:
            db.execute('BEGIN')
            task = self._lineage(db, lineage)
            row = db.execute('''SELECT * FROM runs WHERE lineage=? AND contract_digest=? AND attempt<=?
                                AND finished_at IS NOT NULL ORDER BY attempt DESC LIMIT 1''',
                             (lineage, contract_digest, attempt)).fetchone()
            prior = self._view(row, task['max_revisions']) if row else None
            if prior is None:
                source = self._resume_prior(db, lineage, contract_digest, task['max_revisions'])
                if source and source['attempt'] <= attempt:
                    prior = source
            return self._incumbent(db, prior, task['max_revisions'], candidate)

    def status(self, run_id):
        with closing(self._connect()) as db:
            row = self._run(db, run_id)
            return self._view(row, self._lineage(db, row['lineage'])['max_revisions'])

    def request_run(self, lineage, request_id):
        """Resolve a saved request even if the contract or project has since changed."""
        with closing(self._connect()) as db:
            row = db.execute('SELECT run_id FROM requests WHERE lineage=? AND id=?',
                             (lineage, request_id)).fetchone()
            if row is None:
                raise HistoryError('UNKNOWN_REQUEST')
            return row[0]
