"""Durable QA attempts. A committed reservation precedes every external command."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4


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

    def register(self, lineage, contract_digest, contract_dict, *, previous=None, reason=None):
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
                db.execute('INSERT INTO lineages(id,head) VALUES (?,?)', (lineage, contract_digest))
            else:
                if head[0] != previous or not isinstance(reason, str) or not reason.strip():
                    raise HistoryError('CONTRACT_CHANGE_REVIEW_REQUIRED')
                db.execute('UPDATE lineages SET head=? WHERE id=?', (contract_digest, lineage))
            db.execute('INSERT INTO contracts VALUES (?,?,?,?,?)',
                       (lineage, contract_digest, body, previous, reason))

    def contract(self, lineage):
        with closing(self._connect()) as db:
            row = db.execute('''SELECT c.digest,c.body FROM lineages l JOIN contracts c
                                ON c.lineage=l.id AND c.digest=l.head WHERE l.id=?''', (lineage,)).fetchone()
            if row is None:
                raise HistoryError('UNKNOWN_CONTRACT')
            return row[0], json.loads(row[1])

    def begin(self, lineage, contract_digest, request_id, input_digest, *, max_revisions=3,
              max_calls=256, max_seconds=3600, max_requests=256, calls=1, seconds=1):
        """Return (should_dispatch, run). Budgets reserve worst-case checker cost.

        A crashed process can leave the first state permanently OUTCOME_UNKNOWN.
        An exact duplicate can look up the record but must never take over its work.
        """
        limits = (max_revisions, max_calls, max_seconds, max_requests)
        if any(type(x) is not int or x < 0 or x >= 2**31 for x in (*limits, calls, seconds)):
            raise HistoryError('INVALID_BUDGET')
        if not isinstance(request_id, str) or not request_id.strip():
            raise HistoryError('INVALID_REQUEST_ID')
        with self._write() as db:
            task = self._lineage(db, lineage)
            if task['max_revisions'] is None:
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
            if previous and previous['stop_reason']:
                raise HistoryError(previous['stop_reason'])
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

    def finish(self, run_id, result, *, failures, uncertain=False):
        body = _json(result)
        signatures = {tuple(sig) for sig in failures}
        if any(len(sig) != 3 or not all(isinstance(v,str) and v for v in sig) for sig in signatures):
            raise HistoryError('INVALID_FAILURE_SIGNATURE')
        with self._write() as db:
            row = self._run(db, run_id)
            if row['finished_at'] is not None:
                raise HistoryError('RUN_ALREADY_RECORDED')
            task = self._lineage(db, row['lineage'])
            recent = db.execute('SELECT failures FROM runs WHERE lineage=? AND attempt<? ORDER BY attempt DESC LIMIT 2',
                                (row['lineage'], row['attempt'])).fetchall()
            reason = 'OUTCOME_UNKNOWN' if uncertain else _failure_stop(signatures, recent)
            if signatures and reason is None:
                used_calls, used_seconds = db.execute('SELECT sum(calls),sum(seconds) FROM runs WHERE lineage=?',
                                                      (row['lineage'],)).fetchone()
                if row['attempt'] >= task['max_revisions'] + 1:
                    reason = 'REVISION_LIMIT'
                elif used_calls >= task['max_calls']:
                    reason = 'CALL_BUDGET'
                elif used_seconds >= task['max_seconds']:
                    reason = 'TIME_BUDGET'
                elif task['requests_used'] >= task['max_requests']:
                    reason = 'REQUEST_BUDGET'
            db.execute('''UPDATE runs SET result=?,failures=?,state=?,finished_at=?,stop_reason=?
                          WHERE run_id=?''', (body, _json(sorted(signatures)), 'OUTCOME_UNKNOWN' if uncertain
                          else 'FINISHED', _now(), reason, run_id))
            return self._view(self._run(db, run_id), task['max_revisions'])

    def lineage_stop(self, lineage):
        with closing(self._connect()) as db:
            row = db.execute('SELECT stop_reason FROM runs WHERE lineage=? ORDER BY attempt DESC LIMIT 1',
                             (lineage,)).fetchone()
            return row[0] if row else None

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
