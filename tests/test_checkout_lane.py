from dataclasses import replace

from harvestlane.cohort_routing.contracts import Cohort
from harvestlane.checkout_lane.service import choose_with_metrics
from harvestlane.model import Candidate, Request, record
from tests.fixture import Base, QUERY, SAMPLE


class TestSelection(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        self.request = Request.parse(QUERY)
        row = record(SAMPLE)
        self.hit = Candidate(row['key'], row, 1.0, ({'type':'passage','begin':0,'end':len(row['body']),'match':1.0},))

    def select(self, hits, request=None, state=None):
        return choose_with_metrics(state or self.snapshot, request or self.request, Cohort(), hits)

    def test_empty_pool_has_zero_coverage_without_division(self):
        result = self.select([])
        self.assertEqual(result['status'], 'no_match')
        self.assertIsNone(result['selection_metrics']['mean_score'])
        self.assertEqual(result['selection_metrics']['eligible'], 0)

    def test_zero_feature_never_escapes_selection(self):
        response = self.select([replace(self.hit, signal=0.0)])
        self.assertEqual(response['items'], [])
        self.assertEqual(response['below_floor'], 1)

    def test_selection_reports_actual_rows(self):
        out = self.select([self.hit])
        self.assertEqual([item['key'] for item in out['items']], ['first'])
        self.assertEqual(out['selection_metrics']['shown'], 1)
        self.assertEqual(out['selection_metrics']['mean_score'], 1.0)

    def test_selected_rows_do_not_expose_private_attributes(self):
        row = self.hit.row | {'attributes': {'internal_reference':'HIDDEN_TOKEN', 'entity':'xyz'}}
        clean = self.select([replace(self.hit, row=row)])
        self.assertNotIn('HIDDEN_TOKEN', repr(clean))
        self.assertNotIn('attributes', clean['items'][0])

    def test_largest_remainders_conserve_available_slots(self):
        from harvestlane.checkout_lane.quota import apportion
        self.assertEqual(apportion({'a':3,'b':2,'c':1},7), {'a':4,'b':2,'c':1})
        self.assertEqual(apportion({'z':1,'a':1},1), {'z':0,'a':1})
        self.assertEqual(apportion({}, 0), {})

    def test_redistribution_materializes_requested_slots(self):
        crowd = [replace(self.hit, key='hit-'+str(i), row=self.hit.row | {'group':'other'}) for i in range(3)]
        output = self.select([self.hit, *crowd], request=replace(self.request,limit=3))
        self.assertEqual(sum(output['allocation'].values()),3)
        self.assertEqual(sum(output['planned_allocation'].values()),3)
        self.assertEqual(output['unused_slots'],0)

    def test_same_input_reproduces_same_order(self):
        pool = [self.hit,
                replace(self.hit, key='second', row=self.hit.row | {'revision':2}),
                replace(self.hit, key='third', row=self.hit.row | {'group':'monthly'})]
        baseline = [item['key'] for item in self.select(pool)['items']]
        shuffled = [item['key'] for item in self.select(list(reversed(pool)))['items']]
        self.assertEqual(baseline, shuffled)
