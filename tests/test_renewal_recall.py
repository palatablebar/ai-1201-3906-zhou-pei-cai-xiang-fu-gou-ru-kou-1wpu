from dataclasses import replace

from harvestlane.renewal_recall.service import compile_index, retrieve
from harvestlane.model import ContractError, Request
from tests.fixture import Base, QUERY, REGISTRY, SAMPLE


class TestRetrieval(Base):
    def test_query_hits_curated_seed(self):
        self.publish()
        view = self.desk.catalog.read()
        hits = retrieve(view, Request.parse(QUERY))
        self.assertIn('first', {entry.key for entry in hits})
        self.assertTrue(all(hit.relevance > 0 for hit in hits))

    def test_empty_request_distinct_from_dirty_row(self):  # TRAP-43
        self.publish()
        self.assertEqual(retrieve(self.desk.catalog.read(), Request('', 12000)), [])

    def test_index_never_scores_unavailable_keys(self):
        self.publish()
        state = self.desk.catalog.read()
        hidden = replace(state, rows={'first':state.rows['first']})
        hits = retrieve(hidden, Request.parse(QUERY))
        self.assertEqual([hit.key for hit in hits], ['first'])

    def test_dictionary_cycle_keeps_active_generation(self):
        self.publish()
        with self.assertRaisesRegex(ContractError, 'ALIAS_CYCLE'):
            self.desk.catalog.promote({'expected_epoch':1,'policy':{'aliases':{'x':'y','y':'x'}}})
        self.assertEqual(self.desk.catalog.read().version, 1)

    def test_order_of_index_input_preserves_scores(self):
        self.publish()
        baseline = self.desk.catalog.read()
        shuffled = dict(reversed(list(baseline.rows.items())))
        rebuilt = compile_index(shuffled, baseline.policy, {}, set(shuffled))
        query = Request.parse(QUERY)
        define = lambda entries: {hit.key: round(hit.relevance, 12) for hit in entries}
        self.assertEqual(define(retrieve(baseline, query)), define(retrieve(replace(baseline, index=rebuilt), query)))

    def test_upstream_dictionary_replacement(self):  # TRAP-54
        self.publish()
        before = self.desk.catalog.read()
        query = Request.parse(QUERY)
        self.assertTrue(retrieve(before, query))
        self.desk.catalog.promote({'expected_epoch': 1, 'policy': {'aliases': {QUERY['query']:'unmatched query'}}})
        after = self.desk.catalog.read()
        self.assertEqual(after.version, 2)
        self.assertEqual(retrieve(after, replace(query, facets={})), [])

    def test_fusion_scale_invariance(self):  # TRAP-50

        from harvestlane.renewal_recall.rank_fusion import fuse
        initial = {'text':{'a':.1, 'b':.5}, 'links': {'a':2, 'b':1, 'c':1}}
        rescaled = {**initial, 'text':{k: v*1000 for k,v in initial['text'].items()}}
        base, trace = fuse(initial)
        self.assertEqual(fuse(rescaled), (base,trace))
        self.assertAlmostEqual(base['a'], 1/22+1/21)
        self.assertEqual(trace['b']['links'], trace['c']['links'])
