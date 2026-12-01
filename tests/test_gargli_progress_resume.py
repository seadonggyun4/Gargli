"""The operator can bridge one earned v2 stop without resetting a task's evidence or limits."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from gargli import inputs, progress
from gargli.history import History, HistoryError


def outcome(flow, desktop, mobile):
    states = (('existing', 'PASS', None), ('flow', flow, None),
              ('desktop', 'FAIL', desktop), ('mobile', 'FAIL', mobile))
    rows = []
    for key, status, error in states:
        row = dict(id=key, checker='suite', code='CASE_'+status, status=status)
        if error is not None:
            row['progress_metrics'] = {'diff': dict(direction='minimize', min_delta=0.1, value=error)}
        rows.append(row)
    return rows


class ResumeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'history.db'
        self.history = History(self.path)
        self.task = 'demo'
        self.criteria = {'root': '/source', 'config': 'original-config', 'baseline': 'baseline-bytes',
                         'programs': {'suite': ['/source/test', '/source/test', 'exe-bytes']}}
        self.frozen = dict(checklist={'items': [{'id': i} for i in ('existing', 'flow', 'desktop', 'mobile')]},
                           criteria=self.criteria, repair_policy=progress.repair_policy(version=2))
        self.contract = inputs.digest(self.frozen)
        self.history.register(self.task, self.contract, self.frozen)

    def submit(self, attempt, rows, **limits):
        _, run = self.history.begin(self.task, self.contract, f'r{attempt}', f's{attempt}', seconds=20, **limits)
        result = dict(items=rows, verdict='CHANGES_REQUIRED', issue=None)
        if self.history.preview_best(run['run_id'], result, include_coverage=True):
            result['checkpoint'] = {'snapshot': run['input_digest'], 'targets': ['src']}
        return self.history.finish(run['run_id'], result, failures=[(r['id'], 'suite/1', r['code'])
                                                                  for r in rows if r['status'] != 'PASS'])

    def stopped(self, **limits):
        rows = []
        for i, state in enumerate((('FAIL', 2.0, 1.5), ('FAIL', 2.0, 1.7),
                                   ('PASS', 1.8, 1.7), ('PASS', 1.55, 1.7)), 1):
            rows.append(self.submit(i, outcome(*state), **limits))
        self.assertEqual(rows[-1]['stop_reason'], 'NO_PROGRESS')
        self.review = dict(contract=self.contract, run_id=rows[-1]['run_id'], snapshot='s4',
                           reason='Reviewed the stopped mixed result')
        return rows

    def test_dry_review_and_atomic_adoption_preserve_old_evidence(self):
        old = self.stopped()
        old_contract = self.contract
        before = self.path.read_bytes()
        preview = History(self.path, readonly=True).resume_progress(self.task, **self.review)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual((preview['state'], preview['remaining_revisions'], preview['remaining_seconds']),
                         ('ELIGIBLE', 9, 3520))
        self.assertEqual(preview['progress']['best_run_id'], old[0]['run_id'])
        self.assertEqual(preview['progress']['coverage_candidate']['run_id'], old[2]['run_id'])
        with self.assertRaisesRegex(HistoryError, 'READ_ONLY_HISTORY'):
            History(self.path, readonly=True).resume_progress(self.task, **self.review, apply=True)
        event = self.history.resume_progress(self.task, **self.review, apply=True)
        self.contract = event['contract']
        self.assertEqual(self.history.resume_context(self.task, self.contract), event)
        self.assertEqual(self.history.resume_progress(self.task, **self.review, apply=True), event)
        self.assertEqual(self.history.contract(self.task)[1], dict(self.frozen,
                         repair_policy=progress.repair_policy(version=3)))
        self.assertEqual(self.history.contract_at(self.task, old_contract), self.frozen)
        self.assertIsNone(self.history.lineage_stop(self.task))
        with self.assertRaisesRegex(HistoryError, 'STALE_CONTRACT'):
            self.history.begin(self.task, old_contract, 'stale', 'unseen')
        for snapshot in ('s1', 's3', 's4'):
            with self.assertRaisesRegex(HistoryError, 'PREVIOUS_SNAPSHOT'):
                self.history.begin(self.task, self.contract, 'would-repeat', snapshot)
        updated = self.submit(5, outcome('PASS', 1.4, 1.7))
        self.assertIsNone(self.history.resume_context(self.task, self.contract))
        self.assertIsNone(updated['stop_reason'])
        self.assertEqual(updated['attempt'], 5)
        self.assertEqual(updated['result']['progress']['compared_to_run_id'], old[0]['run_id'])
        self.assertEqual(self.history.best_before(self.task, self.contract, 5)['run_id'], old[0]['run_id'])
        self.assertEqual(self.history.best_before(self.task, self.contract, 5, candidate='coverage')['run_id'],
                         old[2]['run_id'])
        with self.assertRaisesRegex(HistoryError, 'PREVIOUS_SNAPSHOT'):
            self.history.begin(self.task, self.contract, 'late-repeat', 's2')
        for i, run in enumerate(old, 1):
            self.assertEqual(self.history.status(run['run_id']), run)
            self.assertEqual(self.history.request_run(self.task, f'r{i}'), run['run_id'])
        self.assertEqual(self.history.time_budget(self.task)['used_seconds'], 100)
        self.assertEqual(self.history.resume_progress(self.task, **self.review, apply=True), event)

    def test_review_is_exact_and_duplicate_review_is_race_safe(self):
        self.stopped()
        for key in ('run_id','snapshot'):
            with self.subTest(key=key), self.assertRaisesRegex(HistoryError, 'PROGRESS_RESUME_INELIGIBLE'):
                self.history.resume_progress(self.task, **{**self.review, key:'different'}, apply=True)
        upgraded = dict(self.frozen, repair_policy=progress.repair_policy(version=3))
        with self.assertRaisesRegex(HistoryError, 'PROGRESS_REVIEW_REQUIRED'):
            self.history.register(self.task, inputs.digest(upgraded), upgraded, previous=self.contract,
                                  reason='ordinary criteria revision')
        gate = Barrier(2, timeout=5)
        def review():
            worker = History(self.path)
            gate.wait()
            return worker.resume_progress(self.task, **self.review, apply=True)
        with ThreadPoolExecutor(2) as pool:
            a, b = (f.result() for f in [pool.submit(review) for _ in range(2)])
        self.assertEqual(a, b)
        with self.assertRaisesRegex(HistoryError, 'PROGRESS_RESUME_CONFLICT'):
            self.history.resume_progress(self.task, **{**self.review, 'reason':'different' }, apply=True)

    def test_flat_stagnation_and_previously_spent_budgets_stay_blocked(self):
        for i in range(1,4):
            last = self.submit(i, outcome('FAIL', 2, 1.5))
        self.assertEqual(last['stop_reason'], 'NO_PROGRESS')
        with self.assertRaisesRegex(HistoryError, 'PROGRESS_RESUME_INELIGIBLE'):
            self.history.resume_progress(self.task, contract=self.contract, run_id=last['run_id'],
                                         snapshot='s3', reason='flat', apply=True)
        self.assertEqual(self.history.lineage_stop(self.task), 'NO_PROGRESS')

    def test_amendment_does_not_pay_for_another_call(self):
        self.stopped(max_calls=4)
        with self.assertRaisesRegex(HistoryError, 'CALL_BUDGET'):
            self.history.resume_progress(self.task, **self.review, apply=True)
        self.assertEqual(self.history.contract(self.task)[0], self.contract)

    def test_replaying_a_review_cannot_open_a_second_stop_or_pending_attempt(self):
        self.stopped()
        original = self.contract
        event = self.history.resume_progress(self.task, **self.review, apply=True)
        self.contract = event['contract']
        self.history.begin(self.task, self.contract, 'fresh', 's5', seconds=20)
        self.assertEqual(self.history.resume_progress(self.task, **self.review, apply=True), event)
        self.assertEqual(self.history.lineage_stop(self.task), 'OUTCOME_UNKNOWN')
        current = self.history.request_run(self.task, 'fresh')
        same = outcome('PASS', 1.55, 1.7)
        self.history.finish(current, dict(items=same, verdict='CHANGES_REQUIRED', issue=None),
                            failures=[(r['id'], 'suite/1', r['code']) for r in same if r['status'] != 'PASS'])
        last = self.submit(6, same)
        self.assertEqual(last['stop_reason'], 'NO_PROGRESS')
        with self.assertRaisesRegex(HistoryError, 'PROGRESS_RESUME_INELIGIBLE'):
            self.history.resume_progress(self.task, contract=self.contract, run_id=last['run_id'],
                                         snapshot='s6', reason='unchanged outcome', apply=True)
        self.assertEqual(self.history.resume_progress(self.task, **self.review, apply=True), event)
        self.assertEqual(self.history.lineage_stop(self.task), 'NO_PROGRESS')
        source = self.history.contract_at(self.task, original)
        source['checklist']['items'].append({'id':'fifth'})
        with self.assertRaisesRegex(HistoryError, 'REPAIR_POLICY_DOWNGRADE'):
            self.history.register(self.task, inputs.digest(source), source, previous=self.contract,
                                  reason='obsolete runtime')

    def test_relocation_requires_comparable_criteria(self):
        self.stopped()
        relocated = deepcopy(self.criteria)
        relocated.update(root='/copy', config='copied-config')
        relocated['programs']['suite'] = ['/copy/test', '/copy/test', 'exe-bytes']
        for changed in (dict(relocated, baseline='new-data'), dict(relocated, programs={}),
                        dict(relocated, programs={'suite': ['/copy/test', '/copy/test', 'new-bytes']})):
            with self.assertRaisesRegex(HistoryError, 'PROGRESS_CRITERIA_CHANGED'):
                self.history.resume_progress(self.task, **self.review, successor_criteria=changed, apply=True)
        event = self.history.resume_progress(self.task, **self.review, successor_criteria=relocated, apply=True)
        self.assertEqual(self.history.contract(self.task)[1]['criteria'], relocated)
        self.assertEqual(event['previous_contract'], self.contract)
