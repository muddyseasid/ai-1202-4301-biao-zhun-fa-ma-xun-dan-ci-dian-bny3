from decimal import Decimal, DecimalException

from .contracts import allow, refuse
from ..bench_lookup.contracts import CombinationHit
from ..primitives import Problem


GRADE = ('E1', 'E2', 'F1', 'F2', 'M1', 'M2', 'M3')


def milligrams(entered):
    try:
        measure = Decimal(entered) * 1000
    except DecimalException:
        raise Problem('INVALID_NOMINAL_MASS', 'nominal_g') from None
    if not measure.is_finite() or not 1 <= measure <= 10_000_000 or measure != measure.to_integral_value():
        raise Problem('INVALID_NOMINAL_MASS', 'nominal_g')
    return int(measure)


def rank_of(grade):
    try:
        return GRADE.index(grade)
    except ValueError:
        raise Problem('UNKNOWN_WEIGHT_GRADE', 'grade') from None


def evaluate(hits, requirements, frame, states, intent):
    requested = milligrams(requirements.nominal_g)
    tolerance = Decimal(str(requirements.max_error_mg))
    required_grade = rank_of(requirements.grade)
    approved, rejected = [], []
    for hit in hits:
        fields = hit.row['fields']
        try:
            grade = rank_of(fields['grade'])
        except Problem:
            rejected.append(refuse(hit, 'CERTIFICATE_GRADE_UNKNOWN'))
            continue
        if fields['nominal_mg'] != requested or grade > required_grade:
            rejected.append(refuse(hit, 'GRADE_OR_NOMINAL_MISMATCH'))
            continue
        if fields['cert_end'] <= frame.at or fields['material'] not in requirements.materials:
            rejected.append(refuse(hit, 'CERTIFICATE_OR_MATERIAL_INELIGIBLE'))
            continue
        error = abs(Decimal(str(fields['bias_mg']))) + Decimal(str(fields['uncertainty_mg']))
        if error > tolerance:
            rejected.append(refuse(hit, 'TOLERANCE_UNPROVEN', upper_error_mg=str(error)))
            continue
        margin = tolerance - error
        approved.append(allow(hit, 'CERTIFIED', float(margin), nominal_mg=requested,
                              certified_grade=fields['grade'], upper_error_mg=str(error),
                              tolerance_margin_mg=str(margin), certificate_valid_until=fields['cert_end']))
    approved.sort(key=lambda entry: (-entry.value, entry.hit.row['fields']['cert_end'] * -1, entry.hit.row['key']))
    return approved + rejected


def _member_eligibility(row, requested, required_grade, requirements, frame):
    fields = row['fields']
    try:
        grade = rank_of(fields['grade'])
    except Problem:
        return 'CERTIFICATE_GRADE_UNKNOWN', None
    if fields['nominal_mg'] >= requested or fields['nominal_mg'] <= 0 or grade > required_grade:
        return 'GRADE_OR_NOMINAL_MISMATCH', None
    if fields['cert_end'] <= frame.at or fields['material'] not in requirements.materials:
        return 'CERTIFICATE_OR_MATERIAL_INELIGIBLE', None
    error = abs(Decimal(str(fields['bias_mg']))) + Decimal(str(fields['uncertainty_mg']))
    return None, error


def evaluate_pairs(combinations, requirements, frame):
    """Two-weight equivalents: the whole set exits if any member is unusable; cumulative error must fit."""
    requested = milligrams(requirements.nominal_g)
    tolerance = Decimal(str(requirements.max_error_mg))
    required_grade = rank_of(requirements.grade)
    approved, rejected = [], []
    for combo in combinations:
        members = tuple(part.row for part in combo.members)
        if members[0]['key'] == members[1]['key'] or \
                members[0]['fields']['nominal_mg'] + members[1]['fields']['nominal_mg'] != requested:
            rejected.append(refuse(combo, 'GRADE_OR_NOMINAL_MISMATCH'))
            continue
        member_errors = []
        reason = None
        for member in members:
            fault, error = _member_eligibility(member, requested, required_grade, requirements, frame)
            if fault is not None:
                reason = fault
                break
            member_errors.append((member, error))
        if reason is not None:
            rejected.append(refuse(combo, reason))
            continue
        cumulative = sum((error for _, error in member_errors), Decimal('0'))
        if cumulative > tolerance:
            rejected.append(refuse(combo, 'COMBINATION_TOLERANCE_UNPROVEN', upper_error_mg=str(cumulative)))
            continue
        margin = tolerance - cumulative
        weakest_grade = max((member['fields']['grade'] for member in members),
                            key=lambda label: rank_of(label))
        earliest_cert = min(member['fields']['cert_end'] for member in members)
        approved.append(allow(combo, 'CERTIFIED_PAIR', float(margin),
                              nominal_mg=requested, certified_grade=weakest_grade,
                              upper_error_mg=str(cumulative), tolerance_margin_mg=str(margin),
                              certificate_valid_until=earliest_cert,
                              members=[member['key'] for member in members],
                              member_nominal_mg=[member['fields']['nominal_mg'] for member in members],
                              member_errors_mg=[str(error) for _, error in member_errors]))
    approved.sort(key=lambda entry: (-entry.value, entry.details['certificate_valid_until'] * -1,
                                     entry.hit.key))
    return approved, rejected



def certificate_measure(hit, requirements, frame):
    """Certified expanded uncertainty and absolute error are considered together."""
    listing = hit.row
    row = listing['fields']
    value = abs(row['bias_mg']) + row['uncertainty_mg']
    return {
        'guard_band_mg': round(float(requirements.max_error_mg)-value, 6),
        'published_bias_mg': row['bias_mg'],
        'listing_revision': listing['revision'],
        'record_opens': listing['opens'],
        'record_closes': listing['closes'],
    }


def verify_need(self):
    if not self.materials:
        raise Problem('MATERIAL_SET_EMPTY')
    if self.grade not in {'E1','E2','F1','F2','M1','M2','M3'}:
        raise Problem('INVALID_TARGET_GRADE')



def certificate_disposition(requirements, confirmed, excluded):
    review = {
        'grade_margin': len(requirements.materials),
        'maximum_uncertainty_budget': requirements.max_error_mg,
        'requested_mark': requirements.nominal_g,
    }
    tracked = ('CERTIFICATE_OR_MATERIAL_INELIGIBLE', 'TOLERANCE_UNPROVEN',
               'COMBINATION_TOLERANCE_UNPROVEN')
    effects = {reason: 0 for reason in tracked}
    measurements = {}
    for decision in confirmed:
        part = decision.details.get('tolerance_margin_mg')
        if part is not None:
            name = decision.hit.key if isinstance(decision.hit, CombinationHit) else decision.hit.row['key']
            measurements[name] = part
    for deferred in excluded:
        restriction = deferred.reason
        if restriction in effects:
            effects[restriction] += 1
    review['dispositions'] = effects
    review['observed_tolerance_margin_mg'] = measurements
    review['material_checks_complete'] = all(
        max(member.row['revision'] for member in decision.hit.members) > 0
        if isinstance(decision.hit, CombinationHit) else decision.hit.row['revision'] > 0
        for decision in confirmed)
    return {'milligrams': review}
