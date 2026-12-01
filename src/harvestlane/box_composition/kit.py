from dataclasses import dataclass

from ..model import ContractError, identifier, integer, mapping, sequence, strings
from .contracts import Window


@dataclass(frozen=True)
class KitRules:
    requirements: dict
    banned: frozenset
    limit: int


def compile_rules(settings):
    by_group = mapping(settings.get('required_components', {}), 'required components')
    parts = {identifier(group,'group'): frozenset(strings(tags,'part kinds')) for group,tags in by_group.items()}
    return KitRules(parts, frozenset(strings(settings.get('prohibited', []), 'prohibited parts')),
                    integer(settings.get('max_pieces', 45), 'max pieces', 1, 300))


def tally(bundle, request, limits):
    inventory = {}
    count = 0
    for raw in sequence(bundle, 'components', 45):
        part = mapping(raw, 'component')
        key = identifier(part.get('kind'), 'component kind')
        quantity = integer(part.get('quantity', 1), 'quantity', 1, limits.limit)
        if key in limits.banned:
            return inventory, 'PROHIBITED_COMPONENT'
        count += quantity
        if count > limits.limit:
            return inventory, 'KIT_TOO_LARGE'
        span = Window.parse(part.get('window', [0, 2**53-1]))
        if not span.includes(request.at):
            return inventory, 'COMPONENT_EXPIRED'
        inventory[key] = inventory.get(key, 0) + quantity
    return inventory, None


def verify_pairings(parts, declarations):
    pairs = mapping(declarations,'required pairings')
    for unit, dependencies in pairs.items():
        if unit not in parts:
            continue
        for companion, multiplier in mapping(dependencies,'companion count').items():
            needed = integer(multiplier,'pieces per main item',1,30)*parts[unit]
            if parts.get(companion,0)<needed:
                return False
    return True


def check_component_labels(attributes, request):
    raw = attributes.get('kind_labels',{})
    labels = mapping(raw,'component type labels')
    required = request.facets.get('label')
    if not required:
        return True
    admissible = [strings(items,'component labels',12) for items in labels.values()]
    return any(required in declared for declared in admissible)


def excluded_part(constraint, inventory):
    requested = {fragment.strip() for fragment in constraint.split(',') if fragment.strip()}
    return any(part in requested for part in inventory)


def evaluate(row, request, rules):
    inventory, reason = tally(row['attributes'].get('components', []), request, rules)
    if reason:
        return reason
    needed = rules.requirements.get(row['group'], frozenset()) | rules.requirements.get('all', frozenset())
    if needed.difference(inventory):
        return 'MISSING_COMPONENT'
    excluded = request.facets.get('avoid')
    if excluded and excluded_part(excluded,inventory):
        return 'REQUEST_EXCLUDES_COMPONENT'
    if not check_component_labels(row['attributes'],request):
        return 'MISSING_COMPONENT_LABEL'
    if not verify_pairings(inventory,row['attributes'].get('pairings',{})):
        return 'INCOMPLETE_COMPONENT_PAIR'
    return None
