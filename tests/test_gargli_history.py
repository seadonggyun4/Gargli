import os
import stat
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from gargli.history import History, HistoryError


class SubmissionHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'history.sqlite'
        self.history = History(self.path)
        self.history.register('task', 'digest1', {'scope': 'API'})

    def begin(self, request, snapshot, **limits):
        return self.history.begin('task', 'digest1', request, snapshot, **limits)

    def fail(self, number, item, **limits):
        dispatch, run = self.begin(f'request{number}', f'snapshot{number}', **limits)
        self.assertTrue(dispatch)
        return self.history.finish(run['run_id'], {'observation': f'log from attempt {number}'},
                                   failures=[(item, 'api-check/1', 'MISMATCH')])

    def test_crash_after_reservation_never_redispatches(self):
        started, original = self.begin('req1', 'original')
        self.assertTrue(started)
        reopened = History(self.path)
        for request in ('req1', 'alias'):
            dispatch, saved = reopened.begin('task', 'digest1', request, 'original')
            self.assertFalse(dispatch)
            self.assertEqual((saved['run_id'], saved['state']), (original['run_id'], 'OUTCOME_UNKNOWN'))
        reopened.register('task', 'digest2', {'scope': 'API2'}, previous='digest1', reason='operator changed scope')
        with self.assertRaisesRegex(HistoryError, 'OUTCOME_UNKNOWN'):
            reopened.begin('task', 'digest2', 'req2', 'new')
        self.assertEqual(reopened.status(original['run_id'])['stop_reason'], 'OUTCOME_UNKNOWN')

    def test_concurrent_identical_requests_reserve_once(self):
        barrier = threading.Barrier(6)
        def submit(i):
            barrier.wait()
            return self.begin(f'r{i}', 'same')
        with ThreadPoolExecutor(6) as pool:
            records = list(pool.map(submit, range(6)))
        self.assertEqual(sum(dispatch for dispatch, _ in records), 1)
        self.assertEqual(len({run['run_id'] for _, run in records}), 1)

    def test_success_is_returned_with_original_run_id_and_bound_alias(self):
        _, original = self.begin('first', 'same')
        finished = self.history.finish(original['run_id'], {'status': 'PASSED'}, failures=[])
        for req in ('alias', 'first'):
            self.assertEqual(self.begin(req, 'same'), (False, finished))
        with self.assertRaisesRegex(HistoryError, 'REQUEST_CONFLICT'):
            self.begin('alias', 'different')
        with self.assertRaisesRegex(HistoryError, 'RUN_ALREADY_RECORDED'):
            self.history.finish(original['run_id'], {'status': 'FAILED'}, failures=[])

    def test_distinct_request_while_pending_blocks_and_uncertain_remains_sticky(self):
        _, original = self.begin('r1', 's1')
        with self.assertRaisesRegex(HistoryError, 'OUTCOME_UNKNOWN'):
            self.begin('r2', 's2')
        run = self.history.finish(original['run_id'], {'timeout': True}, failures=[], uncertain=True)
        self.assertEqual(run['state'], 'OUTCOME_UNKNOWN')
        with self.assertRaisesRegex(HistoryError, 'OUTCOME_UNKNOWN'):
            self.begin('r2', 's2')

    def test_contract_change_requires_current_parent_and_reason(self):
        for kwargs in ({}, {'previous': 'digest1', 'reason': ''}, {'previous': 'old', 'reason': 'why'}):
            with self.assertRaisesRegex(HistoryError, 'CONTRACT_CHANGE_REVIEW_REQUIRED'):
                self.history.register('task', 'digest2', {}, **kwargs)
        self.history.register('task', 'digest2', {}, previous='digest1', reason='issue-42')
        self.assertEqual(self.history.contract('task'), ('digest2', {}))
        with self.assertRaisesRegex(HistoryError, 'STALE_CONTRACT'):
            self.history.register('task', 'digest1', {'scope': 'API'})
        with self.assertRaisesRegex(HistoryError, 'STALE_CONTRACT'):
            self.begin('new', 'snapshot')

    def test_repeated_failure_ignores_changing_snapshot_and_free_text(self):
        self.assertIsNone(self.fail(1,'auth')['stop_reason'])
        self.assertEqual(self.fail(2,'auth')['stop_reason'], 'REPEATED_FAILURE')
        with self.assertRaisesRegex(HistoryError, 'REPEATED_FAILURE'):
            self.begin('req3','s3')

    def test_oscillating_failures_stop_after_a_b_a(self):
        for number, item in enumerate(['auth','post','auth'], start=1):
            last = self.fail(number,item)
        self.assertEqual(last['stop_reason'], 'OSCILLATION')

    def test_revision_and_new_request_ids_do_not_reset_attempt_allowance(self):
        r1 = self.fail(1, 'auth', max_revisions=1)
        self.history.register('task', 'digest2', {'scope':'API2'}, previous='digest1', reason='new request')
        dispatch, second = self.history.begin('task','digest2','req2','new',max_revisions=100)
        self.assertTrue(dispatch)
        self.assertEqual(second['remaining_revisions'], 0)
        final = self.history.finish(second['run_id'], {}, failures=[('other','test/1','FAIL')])
        self.assertEqual(final['stop_reason'], 'REVISION_LIMIT')
        self.assertEqual(self.history.status(r1['run_id']), r1)

    def test_cost_reservations_block_before_an_unaffordable_check(self):
        self.fail(1, 'auth', calls=2, max_calls=3, seconds=3, max_seconds=7)
        with self.assertRaisesRegex(HistoryError,'CALL_BUDGET'):
            self.begin('r2','v2',calls=2,seconds=1)
        with self.assertRaisesRegex(HistoryError,'TIME_BUDGET'):
            self.begin('r2','v2',calls=1,seconds=5)
        dispatch, run = self.begin('r2','v2',calls=1,seconds=4)
        self.assertTrue(dispatch)
        self.assertEqual(self.history.finish(run['run_id'], {}, failures=[('a','x','f')])['stop_reason'],
                         'CALL_BUDGET')

    def test_duplicate_submission_consumes_request_budget_but_record_remains_readable(self):
        _, run = self.begin('r1','s1',max_requests=2)
        self.history.finish(run['run_id'], {'status':'PASSED'}, failures=[])
        self.assertFalse(self.begin('r2','s1')[0])
        with self.assertRaisesRegex(HistoryError,'REQUEST_BUDGET'):
            self.begin('r3','s1')
        self.assertEqual(self.begin('r1','s1')[1]['state'],'FINISHED')

    def test_created_database_is_private_and_existing_modes_preserved(self):
        path = Path(self.tmp.name) / 'new-private-state' / 'history.db'
        History(path)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        os.chmod(path, 0o640)
        os.chmod(path.parent, 0o750)
        History(path)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o750)

    def test_current_lineage_stop_is_separate_from_original_pass(self):
        _, r1 = self.begin('first', 's1')
        self.history.finish(r1['run_id'], {'verdict':'PASSED'}, failures=[])
        self.assertIsNone(self.history.lineage_stop('task'))
        _, r2 = self.begin('second', 's2')
        self.assertEqual(self.history.lineage_stop('task'), 'OUTCOME_UNKNOWN')
        self.assertEqual(self.history.status(r1['run_id'])['result']['verdict'], 'PASSED')
        self.history.finish(r2['run_id'], {}, failures=[('x','check/1','MISMATCH')])
        self.assertIsNone(self.history.lineage_stop('task'))

    def test_foreign_database_remains_byte_identical(self):
        path = Path(self.tmp.name) / 'foreign.db'
        connection = sqlite3.connect(path)
        try:
            connection.execute('CREATE TABLE protected (value TEXT)')
            connection.execute("INSERT INTO protected VALUES ('preserve')")
            connection.commit()
        finally:
            connection.close()
        original = path.read_bytes()
        with self.assertRaisesRegex(HistoryError, 'NOT_GARGLI_HISTORY'):
            History(path)
        self.assertEqual(path.read_bytes(), original)
