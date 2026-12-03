from functools import lru_cache
from .contracts import Hit, Retrieval, visible_listing
from .combinations import build_pairs
from .postings import Postings, domain_lane, rank_fuse
from ..primitives import Problem, decode, stable


@lru_cache(maxsize=12)
def _index(edition_stamp, corpus_stamp):
    return Postings(decode(corpus_stamp))


def collect(intent, listing, frame, live):
    indexed = []
    for identity,row in sorted(listing.rows.items()):
        signal = live.states.get(identity)
        if visible_listing(row,frame.actor,frame.at,signal):
            indexed.append(row)
    return indexed


def retrieve(intent, edition, frame, live):
    if intent.edition!=edition.number or intent.stamp!=edition.stamp or edition.number!=live.edition:
        raise Problem('RETRIEVAL_VERSION_CHANGED',status=409)
    indexed = collect(intent,edition,frame,live)
    lanes = dict(lexical={},prefix={},domain={})
    results = []
    evidence = {}
    if indexed and intent.positive:
        index = _index(edition.stamp,stable(indexed))
        permitted = index.eligible(intent.excluded)
        lanes['lexical'] = index.lexical(intent.positive,permitted)
        lanes['prefix'] = index.secondary(intent.positive,permitted)
        stable_keys = lanes['lexical'].keys() | lanes['prefix'].keys()
        lanes['domain'] = domain_lane(index,intent,stable_keys)
        fused = rank_fuse(lanes,max(16,frame.size*4))
        for name,(rating,paths) in sorted(fused.items(),key=lambda pair:(-pair[1][0],pair[0])):
            match = index.matched(name,intent.positive)
            evidence[name] = match
            results.append(Hit(index.documents[name],rating,paths,match,edition.number))
    pairs = build_pairs(indexed, intent, edition.number, evidence) if indexed and intent.positive else ()
    route_counts = {name: len(scores) for name, scores in lanes.items()}
    route_counts['domain_pair'] = len(pairs)
    return Retrieval(edition.number,edition.stamp,tuple(results),len(indexed),route_counts,pairs)
