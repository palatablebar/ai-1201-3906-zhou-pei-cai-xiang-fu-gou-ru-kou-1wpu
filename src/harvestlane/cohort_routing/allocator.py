from dataclasses import dataclass
from hashlib import blake2s

from ..model import Conflict, ContractError, identifier, integer, mapping, number, sequence
from .contracts import Cohort


@dataclass(frozen=True)
class Experiment:
    name: str
    priority: int
    traffic: int
    started: int
    ends: int
    minimum: int
    alarm_rate: float


def configure(policy):
    rule = sequence(policy.source.get('experiments', []), 'experiments', 12)
    result = []
    names = set()
    for raw in rule:
        entry = mapping(raw, 'experiment')
        name = identifier(entry.get('name'), 'experiment name')
        begin = integer(entry.get('starts', 0), 'start')
        end = integer(entry.get('ends', 2**53-1), 'end')
        if begin >= end or name in names or name == 'standard':
            raise Conflict('EXPERIMENT_CONFIG_CONFLICT')
        names.add(name)
        result.append(Experiment(name, integer(entry.get('priority', 0), 'priority', 0, 200),
                                 integer(entry.get('traffic', 0), 'traffic', 0, 10000), begin, end,
                                 integer(entry.get('minimum', 8), 'minimum', 1, 1000),
                                 number(entry.get('alarm_rate', .3), 'alarm rate', .01, 1)))
    return tuple(sorted(result, key=lambda rule: (-rule.priority, rule.name)))


def bucket(scope, subject):
    digest = blake2s(f'{scope}\x00{subject}'.encode(), digest_size=8).digest()
    return int.from_bytes(digest, 'big') * 10000 // (2**64)


def pick_route(request, observations, limits):
    for rule in limits:
        if not rule.started <= request.at < rule.ends:
            continue
        cell = bucket(rule.name, request.actor)
        if cell >= rule.traffic:
            continue
        lane = rule.name + ('.pilot' if bucket(rule.name+'.assignment', request.actor) < 5000 else '.control')
        outcome = observations.get(lane, {})
        size = outcome.get('total', 0)
        bad = outcome.get('failed', 0)
        if size >= rule.minimum and bad/size >= rule.alarm_rate:
            return Cohort('standard', rule.name, 'CIRCUIT_OPEN', cell)
        return Cohort(lane, rule.name, 'ENROLLED', cell)
    return Cohort()


def seen_types(entry):
    choices = entry.get('lanes', [])
    if not isinstance(choices,list):
        return None
    supported = set()
    for name in choices:
        if not isinstance(name,str) or not name or len(name)>100:
            return None
        supported.add(name)
    return supported


def weight(row, request, cohort, policy, limits):
    allowed = seen_types(row['attributes'])
    if allowed is None:
        return 0.0, 'BAD_LANE_DECLARATION'
    if not allowed:
        return policy.baseline, 'NOT_EXPERIMENT_SPECIFIC'
    return (1.12, 'ASSIGNED_LANE') if cohort.lane in allowed else (0.0, 'LANE_MISMATCH')
