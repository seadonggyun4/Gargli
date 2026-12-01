"""Durable QA attempts. A committed reservation precedes every external command."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from . import progress


class HistoryError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


_APPLICATION_ID = 0x47525141  # GRQA
_SCHEMA_VERSION = 1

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
            db.execute(f'PRAGMA user_version={_SCHEMA_VERSION}')

    @staticmethod
    def _known_database(db):
        app_id, version = db.execute('SELECT application_id,user_version FROM '
                                     'pragma_application_id,pragma_user_version').fetchone()
        if app_id == 0 and version == 0:
            return False
        if app_id != _APPLICATION_ID:
            raise HistoryError('NOT_GARGLI_HISTORY')
        if version != _SCHEMA_VERSION:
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
                or frozen['version'] not in (1, 2)):
            raise HistoryError('UNSUPPORTED_REPAIR_POLICY')
        try:
            normalized = progress.repair_policy({k: v for k, v in frozen.items() if k != 'version'},
                                                version=frozen['version'])
        except ValueError as exc:
            raise HistoryError('INVALID_REPAIR_POLICY') from exc
        if normalized != frozen:
            raise HistoryError('INVALID_REPAIR_POLICY')
        return normalized

    def register(self, lineage, contract_digest, contract_dict, *, previous=None, reason=None):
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
                return
            if head is None:
                if previous is not None:
                    raise HistoryError('UNKNOWN_CONTRACT')
                db.execute('INSERT INTO lineages(id,head,max_revisions) VALUES (?,?,?)',
                           (lineage, contract_digest, cap))
            else:
                if head[0] != previous or not isinstance(reason, str) or not reason.strip():
                    raise HistoryError('CONTRACT_CHANGE_REVIEW_REQUIRED')
                db.execute('UPDATE lineages SET head=? WHERE id=?', (contract_digest, lineage))
                if cap is not None:
                    # The original ceiling holds even if no attempt has yet run.
                    db.execute('UPDATE lineages SET max_revisions=min(coalesce(max_revisions,?),?) WHERE id=?',
                               (cap, cap, lineage))
            db.execute('INSERT INTO contracts VALUES (?,?,?,?,?)',
                       (lineage, contract_digest, body, previous, reason))

    def contract(self, lineage):
        with closing(self._connect()) as db:
            row = db.execute('''SELECT c.digest,c.body FROM lineages l JOIN contracts c
                                ON c.lineage=l.id AND c.digest=l.head WHERE l.id=?''', (lineage,)).fetchone()
            if row is None:
                raise HistoryError('UNKNOWN_CONTRACT')
            return row[0], json.loads(row[1])

    def begin(self, lineage, contract_digest, request_id, input_digest, *, max_revisions=None,
              max_calls=256, max_seconds=3600, max_requests=256, calls=1, seconds=1):
        """Return (should_dispatch, run). Budgets reserve worst-case checker cost.

        A crashed process can leave the first state permanently OUTCOME_UNKNOWN.
        An exact duplicate can look up the record but must never take over its work.
        """
        limits = (3 if max_revisions is None else max_revisions, max_calls, max_seconds, max_requests)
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
                db.execute('''UPDATE lineages SET max_revisions=?,max_calls=?,max_seconds=?,max_requests=?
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
            previous = db.execute('SELECT * FROM runs WHERE lineage=? ORDER BY attempt DESC LIMIT 1',
                                  (lineage,)).fetchone()
            stop = self._active_stop(previous, task['head'], policy is not None)
            if stop:
                raise HistoryError(stop)
            count, used_calls, used_seconds = db.execute('''SELECT count(*),coalesce(sum(calls),0),
                coalesce(sum(seconds),0) FROM runs WHERE lineage=?''', (lineage,)).fetchone()
            if count > task['max_revisions']:
                raise HistoryError('REVISION_LIMIT')
            if used_calls + calls > task['max_calls']:
                raise HistoryError('CALL_BUDGET')
            if used_seconds + seconds > task['max_seconds']:
                raise HistoryError('TIME_BUDGET')
            run_id = uuid4().hex
            db.execute('''INSERT INTO runs(run_id,lineage,contract_digest,input_digest,attempt,state,
                       started_at,failures,stop_reason,calls,seconds) VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                       (run_id, lineage, contract_digest, input_digest, count+1, 'OUTCOME_UNKNOWN',
                        _now(), '[]', 'OUTCOME_UNKNOWN', calls, seconds))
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
        if (best['lineage'] != prior['lineage'] or best['contract_digest'] != prior['contract_digest']
                or best['attempt'] > prior['attempt'] or best['state'] != 'FINISHED'
                or best['input_digest'] != snapshot or best['attempt'] != attempt):
            raise HistoryError('INCUMBENT_MISMATCH')
        return self._view(best, limit)

    def _assess(self, db, row, task, contract, result, uncertain):
        prior_row = db.execute('''SELECT * FROM runs WHERE lineage=? AND contract_digest=?
                                  AND attempt<? ORDER BY attempt DESC LIMIT 1''',
                               (row['lineage'], row['contract_digest'], row['attempt'])).fetchone()
        prior = self._view(prior_row, task['max_revisions']) if prior_row else None
        best = self._incumbent(db, prior, task['max_revisions'])
        expected_ids = {i['id'] for i in contract['checklist']['items']}
        return progress.assess(self._policy(contract), expected_ids, row, result,
                               previous=prior, best=best, uncertain=uncertain)

    def preview_best(self, run_id, result, uncertain=False, *, include_coverage=False):
        """Read a consistent checkpoint decision; finish repeats it in its write transaction."""
        with closing(self._connect()) as db, db:
            db.execute('BEGIN')
            row = self._run(db, run_id)
            if row['finished_at'] is not None:
                raise HistoryError('RUN_ALREADY_RECORDED')
            task = self._lineage(db, row['lineage'])
            if task['head'] != row['contract_digest']:
                return False
            contract = self._run_contract(db, row)
            if 'repair_policy' not in contract:
                return False
            comparison, reason = self._assess(db, row, task, contract, result, uncertain)
            coverage = comparison.get('coverage_candidate') or {}
            return reason is None and (comparison['best_run_id'] == run_id
                                       or (include_coverage and coverage.get('run_id') == run_id))

    def finish(self, run_id, result, *, failures, uncertain=False):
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
            else:
                # Old contracts retain the rule that was in force when registered.
                recent = db.execute('SELECT failures FROM runs WHERE lineage=? AND attempt<? ORDER BY attempt DESC LIMIT 2',
                                    (row['lineage'], row['attempt'])).fetchall()
                reason = 'OUTCOME_UNKNOWN' if uncertain else _failure_stop(signatures, recent)
            if signatures and reason is None:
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
    def _active_stop(row, head, has_progress_policy):
        if not row:
            return None
        reason = row['stop_reason']
        if row['contract_digest'] != head:
            if reason in progress.CONTRACT_STOPS:
                return None
            # Moving an old lineage to the reviewed policy releases its legacy
            # repetition stop. A legacy-to-legacy revision keeps its old behavior.
            if has_progress_policy and reason in {'REPEATED_FAILURE', 'OSCILLATION'}:
                return None
        return reason

    def lineage_stop(self, lineage):
        with closing(self._connect()) as db, db:
            db.execute('BEGIN')
            row = db.execute('''SELECT r.contract_digest,r.stop_reason,r.run_id,l.head,l.requests_used,l.max_requests
                                FROM runs r JOIN lineages l ON r.lineage=l.id WHERE l.id=?
                                ORDER BY r.attempt DESC LIMIT 1''', (lineage,)).fetchone()
            if row is None:
                return None
            reason = row['stop_reason']
            same_contract = row['contract_digest'] == row['head']
            at_limit = row['requests_used'] >= row['max_requests']
            if (reason and same_contract) or (not reason and not at_limit):
                return reason
            head_body = db.execute('SELECT body FROM contracts WHERE lineage=? AND digest=?',
                                   (lineage, row['head'])).fetchone()[0]
            has_policy = 'repair_policy' in json.loads(head_body)
            reason = self._active_stop(row, row['head'], has_policy)
            if reason or not has_policy or not at_limit:
                return reason
            # Aliases spend requests without creating attempts. A previously
            # successful check needs no further request in order to report.
            if same_contract:
                last = self._run(db, row['run_id'])
                if json.loads(last['result'])['verdict'] == 'PASSED':
                    return None
            return 'REQUEST_BUDGET'

    def latest(self, lineage, contract_digest):
        """Return the last reservation of the exact contract, including an unsettled one."""
        with closing(self._connect()) as db:
            row = db.execute('''SELECT r.*,l.max_revisions FROM runs r JOIN lineages l ON r.lineage=l.id
                                WHERE r.lineage=? AND r.contract_digest=? ORDER BY r.attempt DESC LIMIT 1''',
                             (lineage, contract_digest)).fetchone()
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
