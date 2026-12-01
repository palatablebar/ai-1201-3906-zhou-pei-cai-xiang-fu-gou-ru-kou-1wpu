from dataclasses import replace
from datetime import date
import json

from harvestlane.delivery_schedule.service import assess, validate
from harvestlane.delivery_schedule.delivery_schedule_rules import (
    SPEED_CEILING, SPEED_RANGE, check, scheduled_delivery, settings)
from harvestlane.cohort_routing.contracts import Cohort
from harvestlane.model import Candidate, Request
from tests.fixture import Base, DATA, QUERY


CONDITIONS = json.loads((DATA/'operator_checks.json').read_text())


class TestOperations(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        row = self.snapshot.rows['first']
        self.first = Candidate('first', row, 1)

    def operation(self, options='accept', entries=None):
        query = Request.parse(QUERY)
        query = replace(query, facets=query.facets | CONDITIONS[options])
        return assess(self.snapshot, query, [self.first] if entries is None else entries, Cohort())

    def test_published_reference_check_yields_witness(self):
        accepted, filtered = self.operation()
        self.assertEqual(filtered,{})
        self.assertEqual(len(accepted),1)
        evidence = [line for line in accepted[0].evidence if line['type']=='operator_check']
        self.assertEqual(len(evidence),1)
        self.assertIn(CONDITIONS['evidence'], evidence[0])

    def test_structured_conflict_excludes_candidate(self):
        accepted, filtered = self.operation('deny')
        self.assertEqual(accepted,[])
        self.assertEqual(filtered,{CONDITIONS['reason']:1})

    def test_repeat_after_process_restart_keeps_business_result(self):
        direct = self.operation()
        self.snapshot = self.restart().catalog.read()
        self.assertEqual(self.operation(), direct)

    def test_empty_operator_batch_is_neutral(self):
        self.assertEqual(self.operation(entries=[]),([],{}))

    def test_operator_check_does_not_mutate_original(self):
        evaluation, _ = self.operation()
        self.assertEqual(self.first.evidence, ())
        self.assertTrue(evaluation[0].evidence)
        self.assertEqual(evaluation[0].row,self.first.row)

    def test_declared_operation_coexists_with_empty_policy(self):
        self.assertIsNotNone(validate({}))
        self.assertIsNotNone(validate(self.snapshot.policy))


class TestConsecutivePeriods(Base):
    START = date(2026, 12, 2)

    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        self.row = self.snapshot.rows['first']
        self.request = replace(Request.parse(QUERY),
                               facets=Request.parse(QUERY).facets |
                               {'delivery_from':self.START.isoformat(), 'account_type':'family'})

    def calendar(self, **overrides):
        return settings(dict(self.snapshot.policy['operation'], **overrides))

    def assess_with(self, calendar):
        return check(self.row, self.request, calendar, Cohort())

    def test_partial_period_never_matches_full_period_weight(self):  # TRAP-57
        # Same opening ship day (2026-12-04); only the chained second period is missing.
        full = self.assess_with(self.calendar(max_wait=14))
        partial = self.assess_with(self.calendar(max_wait=14,
                                                 closed_days=['2026-12-01','2026-12-08','2026-12-11','2026-12-15']))
        self.assertEqual(full.details['next_ship_days'][0], partial.details['next_ship_days'][0])
        self.assertTrue(full.details['period_complete'])
        self.assertFalse(partial.details['period_complete'])
        self.assertEqual(partial.details['periods_planned'], 1)
        self.assertEqual(partial.details['periods_required'], 2)
        self.assertLess(partial.multiplier, full.multiplier)
        # Any complete plan's speed floor is SPEED_CEILING - SPEED_RANGE (first ship at
        # max_wait); a partial plan is capped below that floor, so a wait-to-limit full box wins.
        floor = SPEED_CEILING - SPEED_RANGE
        self.assertGreaterEqual(full.multiplier, floor)
        self.assertLess(partial.multiplier, floor)
        self.assertGreater(partial.multiplier, 0)

    def test_partial_scales_with_period_shortfall(self):
        three = self.assess_with(self.calendar(max_wait=14, deliveries=3,
                                               closed_days=['2026-12-01','2026-12-08','2026-12-11','2026-12-15']))
        self.assertFalse(three.details['period_complete'])
        self.assertEqual(three.details['periods_planned'], 1)
        self.assertEqual(three.details['periods_required'], 3)
        # A single reachable period out of three scores below one out of two.
        two = self.assess_with(self.calendar(max_wait=14,
                                             closed_days=['2026-12-01','2026-12-08','2026-12-11','2026-12-15']))
        self.assertLess(three.multiplier, two.multiplier)

    def test_partial_period_cannot_outrank_full_period_candidate(self):
        full, _ = assess(replace(self.snapshot, policy=self.snapshot.policy |
                                 {'operation': {**self.snapshot.policy['operation'], 'max_wait': 14}}),
                         self.request, [Candidate('first', self.row, 1.0)], Cohort())
        partial, _ = assess(replace(self.snapshot, policy=self.snapshot.policy |
                                    {'operation': {**self.snapshot.policy['operation'], 'max_wait': 14,
                                                   'closed_days': ['2026-12-01','2026-12-08','2026-12-11','2026-12-15']}}),
                            self.request, [Candidate('first', self.row, 1.0)], Cohort())
        self.assertLess(partial[0].signal, full[0].signal)


class TestCalendarRules(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        self.row = self.snapshot.rows['first']
        self.request = Request.parse(QUERY)

    def test_closed_day_is_not_bypassed_by_accepting_override(self):
        rule = dict(self.row['attributes'], date_exceptions=[{'day':'2026-12-04','accepting':True,'priority':9}])
        overrides = scheduled_delivery(rule, self.request, date(2026, 12, 2))
        calendar = settings({'closed_days':['2026-12-04'], 'weekdays':[1,4]})
        from harvestlane.delivery_schedule.delivery_schedule_rules import dispatch_days
        days = dispatch_days(date(2026, 12, 2), calendar, {1,4}, overrides)
        self.assertNotIn('2026-12-04', days)

    def test_equal_priority_conflict_resolves_to_refusal_either_order(self):
        accept = {'day':'2026-12-04','accepting':True,'priority':3}
        reject = {'day':'2026-12-04','accepting':False,'priority':3}
        start = date(2026, 12, 2)
        for ordering in ([accept, reject], [reject, accept]):
            rule = dict(self.row['attributes'], date_exceptions=ordering)
            resolved = scheduled_delivery(rule, self.request, start)
            self.assertIs(resolved[date(2026, 12, 4)][1], False)

    def test_higher_priority_override_still_wins(self):
        accept = {'day':'2026-12-04','accepting':True,'priority':5}
        reject = {'day':'2026-12-04','accepting':False,'priority':1}
        resolved = scheduled_delivery(dict(self.row['attributes'], date_exceptions=[reject, accept]),
                                      self.request, date(2026, 12, 2))
        self.assertIs(resolved[date(2026, 12, 4)][1], True)


class TestPolicyUpdateRejudges(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.original = replace(Request.parse(QUERY),
                                facets=Request.parse(QUERY).facets |
                                {'delivery_from':'2026-12-02', 'account_type':'family'})
        self.snapshot = self.desk.catalog.read()

    def verdict(self, snapshot):
        candidates = [Candidate('first', snapshot.rows['first'], 1.0)]
        accepted, filtered = assess(snapshot, self.original, candidates, Cohort())
        return bool(accepted), filtered

    def test_rule_update_invalidates_previous_judgement(self):
        before_ok, _ = self.verdict(self.snapshot)
        self.assertTrue(before_ok)
        # Close every reachable ship day; a later judgement must not reuse the old outcome.
        changed = replace(self.snapshot, policy=self.snapshot.policy | {
            'operation': {**self.snapshot.policy['operation'],
                          'closed_days': ['2026-12-01','2026-12-04','2026-12-08','2026-12-11','2026-12-15']}})
        after_ok, after_filtered = self.verdict(changed)
        self.assertFalse(after_ok)
        self.assertEqual(after_filtered, {'DELIVERY_WINDOW_EMPTY': 1})
