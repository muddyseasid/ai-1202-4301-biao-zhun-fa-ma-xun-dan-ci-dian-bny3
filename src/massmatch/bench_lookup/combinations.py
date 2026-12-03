from decimal import Decimal, InvalidOperation

from .contracts import CombinationHit, Hit


def _as_hit(row, edition, evidence):
    return Hit(row=row, score=0.0, routes=('domain',), overlap=evidence.get(row['key'], ()),
               edition=edition)


def requested_mass(intent):
    raw = intent.facts.get('nominal_g')
    if not isinstance(raw, str):
        return None
    try:
        measure = Decimal(raw) * 1000
    except (InvalidOperation, ValueError):
        return None
    if not measure.is_finite() or measure <= 0 or measure != measure.to_integral_value():
        return None
    return int(measure)


def build_pairs(indexed, intent, edition, evidence=None):
    """Domain recall lane: two distinct text-evidenced visible weights whose nominal masses sum to the request."""
    target = requested_mass(intent)
    if target is None or not intent.positive:
        return ()
    evidence = {} if evidence is None else evidence
    candidates = [row for row in indexed
                  if row['key'] in evidence and 0 < row['fields']['nominal_mg'] < target]
    candidates.sort(key=lambda row: (row['fields']['nominal_mg'], row['key']))
    pairs = []
    seen = set()
    for left_position, left in enumerate(candidates):
        remainder = target - left['fields']['nominal_mg']
        for right in candidates[left_position + 1:]:
            if right['fields']['nominal_mg'] > remainder:
                break
            if right['fields']['nominal_mg'] != remainder:
                continue
            token = (left['key'], right['key'])
            if token in seen:
                continue
            seen.add(token)
            pairs.append(CombinationHit(
                members=(_as_hit(left, edition, evidence), _as_hit(right, edition, evidence)),
                edition=edition))
    return tuple(pairs)
