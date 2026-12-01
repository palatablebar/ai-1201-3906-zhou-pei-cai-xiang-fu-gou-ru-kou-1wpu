from dataclasses import replace

from harvestlane.cohort_routing.service import distribution
from harvestlane.model import Candidate, Request, record
from tests.fixture import Base, QUERY, SAMPLE


class TestSignal(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        self.query = Request.parse(QUERY)
        self.hit = Candidate('first', record(SAMPLE), 1.0)

    def decision(self, row=None, request=None, stats=None):
        item = self.hit if row is None else replace(self.hit, row=record(row))
        return distribution(self.snapshot, request or self.query, [item], stats or {})

    def test_provenance_count_is_exact(self):
        _, results, info = self.decision()
        self.assertEqual(info.count, 1)
        self.assertEqual(sum(info.origins.values()), 1)
        self.assertEqual(info.mass, round(results[0].signal, 7))

    def test_empty_pool_keeps_finite_mass(self):
        _, entries, summary = distribution(self.snapshot, self.query, [], {})
        self.assertEqual(entries, [])
        self.assertEqual(summary.mass, 0)
        self.assertEqual(summary.fallback, 0)

    def test_bad_signals_leave_usable_candidate(self):
        _, rows, summary = self.decision(SAMPLE | {'attributes': {}})
        self.assertGreater(rows[0].signal, 0)
        self.assertEqual(summary.count, 1)

    def test_candidate_invariance_in_mixed_batch(self):  # TRAP-53
        _, alone, _ = self.decision()
        second = replace(self.hit, key='others', relevance=0.1, row=record(SAMPLE | {'attributes': {}}))
        _, batch, _ = distribution(self.snapshot, self.query, [second, self.hit], {})
        self.assertEqual(alone[0], batch[1])

    def test_circuit_ignores_future_outcomes(self):  # TRAP-42

        desk = self.desk
        entry = desk.find(QUERY)
        self.assertEqual(entry['experiment'], 'renewal')
        payload = {'event':'observed-fail','run':entry['run'],'epoch':entry['epoch'],'at':12050,'failed':True}
        desk.receipts.record_outcome(payload)
        early = desk.find(QUERY | {'request_id':'early', 'at':12049})
        late = desk.find(QUERY | {'request_id':'late', 'at':12051})
        self.assertEqual(early['route'], entry['route'])
        self.assertEqual(late['route'], 'standard')
        self.assertEqual(late['route_reason'], 'CIRCUIT_OPEN')
        self.assertEqual(late['experiment'], 'renewal')

    def test_exclusive_experiment_selection(self):  # TRAP-19
        cohort, _, _ = self.decision()
        self.assertTrue(cohort.lane.startswith('renewal.'))
        self.assertIn(cohort.lane, {'renewal.pilot','renewal.control'})
        self.assertEqual(self.decision(request=replace(self.query, at=12100))[0].bucket, cohort.bucket)
