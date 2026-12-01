from collections import defaultdict
from math import sqrt
import re

from ..model import Candidate
from .contracts import normalized


def grams(value):
    squeezed = ''.join(re.findall(r'[^\W_]', normalized(value)))
    return set(squeezed[i:i+2] for i in range(len(squeezed)-1)) or ({squeezed} if squeezed else set())


def build(rows, policy, previous, changed):
    known = {}
    for key, row in rows.items():
        signals = grams(row['title'])
        linked = set().union(*(grams(tag) for tag in row['tags']))
        keyed = [normalized(x) for x in row['facets'].values()]
        channels = {'title': sorted(signals), 'tag': sorted(linked), 'facet': sorted(set(keyed))}
        known[key] = channels
    return {'channels': known, 'aliases': policy.aliases, 'cutoff': policy.term_cap}


def cosine(left, right):
    if not left or not right:
        return 0.0
    return len(left.intersection(right)) / sqrt(len(left)*len(right))


def channel_votes(query_terms, declared, channels):
    exact = cosine(query_terms, channels['title'])
    descriptors = cosine(query_terms, channels['tag'])
    matched = declared.intersection(channels['facet'])
    yield 'title', exact if exact >= .22 else 0
    yield 'tag', descriptors if descriptors >= .30 else 0
    if matched:
        yield 'facet', len(matched)/len(declared)


def test_support(ranks):
    positions = sorted(ranks.values())
    if not positions:
        return {'top_channel_rank':None,'corroboration':0}
    return {'top_channel_rank':positions[0],
            'corroboration':sum(position<=max(4,positions[0]+2) for position in positions)}


def finish_fusion(keys, rows, votes, trace, routes, ceiling):
    result = []
    populated = [channel for channel, hits in routes.items() if hits]
    for key in keys:
        wanted = trace[key]
        explained = {'type':'channel_ranks','ranks':wanted,
                     'active_routes':len(populated),'contributors':len(wanted),**test_support(wanted)}
        result.append(Candidate(key,rows[key],votes[key]/ceiling,(explained,),source='fusion'))
    return result


def fuse(routes, damping=20):
    scores, contributions = defaultdict(float), defaultdict(dict)
    for route, matches in routes.items():
        previous = None
        previous_rank = 0
        for order, (key, raw) in enumerate(sorted(matches.items(), key=lambda item: (-item[1], item[0])), 1):
            rank = previous_rank if raw == previous else order
            if raw > 0:
                scores[key] += 1 / (damping + rank)
                contributions[key][route] = rank
            previous, previous_rank = raw, rank
    return scores, contributions


def query(index, rows, request):
    query_text = normalized(request.query)
    keyword = index['aliases'].get(query_text, query_text)
    probe = grams(keyword)
    declared = {normalized(value) for value in request.facets.values()}
    if not probe and not declared:
        return []
    routes = {'title': {}, 'tag': {}, 'facet': {}}
    for key, row in index['channels'].items():
        if key not in rows:
            continue
        for channel, vote in channel_votes(probe, declared, row):
            if vote:
                routes[channel][key] = vote
    votes, detail = fuse(routes)
    ceiling = len(routes) / 21
    keys = sorted(votes, key=lambda key: (-votes[key], key))[:index['cutoff']*3]
    return finish_fusion(keys, rows, votes, detail, routes, ceiling)
