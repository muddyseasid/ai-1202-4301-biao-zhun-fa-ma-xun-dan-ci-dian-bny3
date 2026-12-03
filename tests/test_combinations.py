from massmatch.bench_lookup.contracts import CombinationHit
from massmatch.certificate_events.contracts import LiveView, Signal
from massmatch.mass_editions.service import head
from massmatch.weight_lexicon.service import prepare
from massmatch.bench_lookup.service import retrieve
from massmatch.tolerance_gate.service import decide
from massmatch.certificate_events.service import snapshot
from massmatch.primitives import RequestFrame
from tests import Workspace


def weight_row(key, nominal_mg, *, grade='F1', material='inox', bias_mg=0.05,
               uncertainty_mg=0.03, cert_end=None, audience=('reader', 'reviewer'),
               group='north', revision=1, label=None):
    return {
        'audience': list(audience),
        'body': f'{label or key} 砝码 {nominal_mg} mg',
        'closes': 1796205600,
        'fields': {
            'bias_mg': bias_mg,
            'cert_end': cert_end if cert_end is not None else 1796184000,
            'grade': grade,
            'material': material,
            'nominal_mg': nominal_mg,
            'uncertainty_mg': uncertainty_mg,
        },
        'group': group,
        'key': key,
        'label': label or f'{grade}级{nominal_mg}mg',
        'market': 'station',
        'opens': 1796173200,
        'revision': revision,
        'tags': ['不锈钢砝码'],
    }


class TestPairCombinations(Workspace):
    def publish(self, rows, aliases=None):
        edition = self.desk.inspect()['edition']
        batch = f'pair-batch-{edition}'
        self.desk.stage({'batch': batch, 'rows': rows})
        return self.desk.release({'batch': batch, 'expected': edition,
                                  'aliases': aliases or self.case['aliases'], 'at': self.at})

    def query_facts(self, **overrides):
        facts = {'grade': 'F2', 'materials': ['inox', 'brass'],
                 'max_error_mg': 0.2, 'nominal_g': '10'}
        facts.update(overrides)
        return facts

    def decide_with(self, rows, *, state=None, **fact_overrides):
        self.publish(rows)
        request = {**self.case['normal'], 'facts': self.query_facts(**fact_overrides)}
        frame = RequestFrame.read(request, self.reader)
        with self.desk.store.transaction() as tx:
            edition = head(tx)
            live = snapshot(tx, edition, self.at)
        if state is not None:
            live = LiveView(edition.number, live.sequence, state)
        terms = prepare(frame, edition)
        retrieval = retrieve(terms, edition, frame, live)
        return decide(retrieval, live, frame, terms), retrieval

    def test_two_weights_summing_to_nominal_are_recalled_and_approved(self):
        rows = [weight_row('w5-a', 5000), weight_row('w5-b', 5000),
                weight_row('w3', 3000), weight_row('w7', 7000),
                weight_row('w4-brass', 4000, material='brass'), weight_row('w6', 6000)]
        verdict, retrieval = self.decide_with(rows)
        pair_keys = {combo.key for combo in retrieval.combinations}
        self.assertEqual(pair_keys, {'w3+w7', 'w4-brass+w6', 'w5-a+w5-b'})
        approved_pairs = {d.hit.key: d for d in verdict.allowed if d.reason == 'CERTIFIED_PAIR'}
        self.assertEqual(set(approved_pairs), pair_keys)
        chosen = approved_pairs['w5-a+w5-b']
        # |bias| + expanded uncertainty for each member, accumulated over both members.
        self.assertEqual(chosen.details['upper_error_mg'], '0.16')
        self.assertEqual(chosen.details['members'], ['w5-a', 'w5-b'])

    def test_single_weight_is_preferred_over_an_equivalent_pair(self):
        rows = [weight_row('single-10', 10000, bias_mg=0.08, uncertainty_mg=0.04),
                weight_row('w5-a', 5000), weight_row('w5-b', 5000)]
        verdict, _ = self.decide_with(rows)
        self.assertEqual([d.hit.row['key'] for d in verdict.allowed if d.reason == 'CERTIFIED'],
                         ['single-10'])
        self.assertEqual(verdict.allowed[0].hit.row['key'], 'single-10')
        rendered = self.desk.lookup(
            {**self.case['normal'], 'request': 'pref-check', 'facts': self.query_facts()},
            self.reader)
        first, second = rendered['rows'][0], rendered['rows'][1]
        self.assertEqual(first['key'], 'single-10')
        self.assertTrue(first['preferred'])
        self.assertEqual(first['composition'], 'single')
        self.assertFalse(second['preferred'])
        self.assertEqual(second['composition'], 'pair')
        self.assertEqual(second['members'], ['w5-a', 'w5-b'])

    def test_cumulative_error_above_tolerance_rejects_pair_including_uncertainty(self):
        # Each member: |0.07| + 0.06 = 0.13, cumulative 0.26 > 0.2 tolerance.
        rows = [weight_row('w5-a', 5000, bias_mg=0.07, uncertainty_mg=0.06),
                weight_row('w5-b', 5000, bias_mg=0.07, uncertainty_mg=0.06)]
        verdict, retrieval = self.decide_with(rows)
        rejected = next(d for d in verdict.withheld
                        if isinstance(d.hit, CombinationHit) and d.hit.key == 'w5-a+w5-b')
        self.assertEqual(rejected.reason, 'COMBINATION_TOLERANCE_UNPROVEN')
        self.assertEqual(rejected.details['upper_error_mg'], '0.26')
        self.assertEqual(verdict.allowed, ())
        self.assertEqual(len(retrieval.combinations), 1)

    def test_blocked_member_removes_whole_group(self):
        rows = [weight_row('w5-a', 5000), weight_row('w5-b', 5000),
                weight_row('w3', 3000), weight_row('w7', 7000)]
        state = {'w5-a': Signal(blocked=True)}
        verdict, retrieval = self.decide_with(rows, state=state)
        pair_keys = {combo.key for combo in retrieval.combinations}
        self.assertNotIn('w5-a+w5-b', pair_keys)
        self.assertIn('w3+w7', pair_keys)
        approved = {d.hit.key for d in verdict.allowed}
        self.assertNotIn('w5-a+w5-b', approved)
        self.assertIn('w3+w7', approved)

    def test_permission_loss_on_member_removes_whole_group(self):
        rows = [weight_row('w5-a', 5000), weight_row('w5-b', 5000),
                weight_row('w3', 3000), weight_row('w7', 7000)]
        state = {'w5-b': Signal(audience=('reviewer',))}
        verdict, retrieval = self.decide_with(rows, state=state)
        self.assertNotIn('w5-a+w5-b', {combo.key for combo in retrieval.combinations})
        self.assertTrue(all(d.hit.key != 'w5-a+w5-b' for d in verdict.allowed))

    def test_expired_certificate_member_removes_whole_group(self):
        rows = [weight_row('w5-a', 5000, cert_end=self.at),
                weight_row('w5-b', 5000), weight_row('w3', 3000), weight_row('w7', 7000)]
        verdict, retrieval = self.decide_with(rows)
        # cert_end == request instant is half-open expiry: recalled by the domain lane,
        # but the gate must drop the whole group rather than approve it.
        recalled = {combo.key for combo in retrieval.combinations}
        self.assertIn('w5-a+w5-b', recalled)
        expired_pair = next(d for d in verdict.withheld
                            if isinstance(d.hit, CombinationHit) and d.hit.key == 'w5-a+w5-b')
        self.assertEqual(expired_pair.reason, 'CERTIFICATE_OR_MATERIAL_INELIGIBLE')
        self.assertTrue(all(d.hit.key != 'w5-a+w5-b' for d in verdict.allowed))
        self.assertIn('w3+w7', {d.hit.key for d in verdict.allowed})

    def test_pair_without_any_single_match_still_offered(self):
        rows = [weight_row('w5-a', 5000), weight_row('w5-b', 5000)]
        verdict, _ = self.decide_with(rows)
        self.assertEqual([d.reason for d in verdict.allowed], ['CERTIFIED_PAIR'])
        rendered = self.desk.lookup(
            {**self.case['normal'], 'request': 'pair-only', 'facts': self.query_facts()},
            self.reader)
        self.assertEqual(rendered['status'], 'matched')
        self.assertEqual(rendered['metrics']['single_offers'], 0)
        self.assertEqual(rendered['metrics']['pair_offers'], 1)
        self.assertIsNone(rendered['business_result']['preferred_key'])

    def test_grade_or_material_mismatch_excludes_member(self):
        rows = [weight_row('w5-a', 5000),
                weight_row('w5-bad-grade', 5000, grade='M1'),
                weight_row('w3', 3000, material='alloy'),
                weight_row('w7', 7000)]
        verdict, retrieval = self.decide_with(rows, materials=['inox', 'brass'])
        recalled = {combo.key for combo in retrieval.combinations}
        self.assertEqual(recalled, {'w3+w7', 'w5-a+w5-bad-grade'})
        pair_reasons = {d.hit.key: d.reason for d in verdict.withheld if isinstance(d.hit, CombinationHit)}
        self.assertEqual(pair_reasons['w5-a+w5-bad-grade'], 'GRADE_OR_NOMINAL_MISMATCH')
        self.assertEqual(pair_reasons['w3+w7'], 'CERTIFICATE_OR_MATERIAL_INELIGIBLE')
        self.assertEqual(verdict.allowed, ())

    def test_catalog_revision_rejudges_pair_recall_and_preference(self):
        rows = [weight_row('w5-a', 5000), weight_row('w5-b', 5000)]
        self.publish(rows)
        before = self.desk.lookup(
            {**self.case['normal'], 'request': 'rev-before', 'facts': self.query_facts()},
            self.reader)
        self.assertEqual(before['metrics']['pair_offers'], 1)
        # A new edition withdraws one member and adds an equivalent single weight.
        delta = {'batch': 'pair-correction-1', 'rows': [
            {'key': 'w5-b', 'revision': 1, 'withdraw': True},
            weight_row('single-10', 10000, revision=2),
        ]}
        self.desk.stage(delta)
        self.desk.release({'expected': 1, 'batch': 'pair-correction-1', 'aliases': self.case['aliases']})
        after = self.desk.lookup(
            {**self.case['normal'], 'request': 'rev-after', 'facts': self.query_facts()},
            self.reader)
        self.assertEqual(after['versions']['index'], 2)
        self.assertEqual(after['metrics']['pair_candidates'], 0)
        self.assertEqual(after['metrics']['single_offers'], 1)
        self.assertEqual(after['business_result']['preferred_key'], 'single-10')

    def test_live_block_event_drops_the_pair_end_to_end(self):
        rows = [weight_row('w5-a', 5000), weight_row('w5-b', 5000),
                weight_row('w3', 3000), weight_row('w7', 7000)]
        self.publish(rows)
        request = {**self.case['normal'], 'request': 'live-block', 'facts': self.query_facts()}
        before = self.desk.lookup(request, self.reader)
        self.assertIn('w5-a+w5-b', {row['key'] for row in before['rows']})
        self.desk.update({'event': 'stop-w5a', 'kind': 'block', 'target': 'w5-a',
                          'revision': 1, 'at': self.at + 30, 'data': {}})
        after = self.desk.lookup({**request, 'request': 'live-block-2', 'at': self.at + 60},
                                 self.reader)
        self.assertNotIn('w5-a+w5-b', {row['key'] for row in after['rows']})
        self.assertIn('w3+w7', {row['key'] for row in after['rows']})
