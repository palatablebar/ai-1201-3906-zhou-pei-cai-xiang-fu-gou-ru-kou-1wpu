from dataclasses import dataclass
from datetime import date, timedelta

from ..model import ContractError, identifier, integer, mapping, number, sequence, strings
from .contracts import ItemAssessment


SPEED_CEILING = 1.1
SPEED_RANGE = .25


@dataclass(frozen=True)
class DeliveryCalendar:
    max_wait: int
    closed: frozenset
    blocked_routes: frozenset
    count: int


def date_value(text):
    if not isinstance(text,str):
        raise ContractError('SHIP_DAY_REQUIRED')
    try:
        return date.fromisoformat(text)
    except ValueError as invalid:
        raise ContractError('BAD_SHIP_DAY') from invalid


def settings(info):
    closures = sequence(info.get('closed_days',[]),'closed days',85)
    return DeliveryCalendar(integer(info.get('max_wait',14),'maximum ship delay',1,45),
                            frozenset(date_value(day) for day in closures),
                            frozenset(strings(info.get('blocked_routes',[]),'blocked routes')),
                            integer(info.get('deliveries',2),'delivery steps',1,8))


def restrictions(member, entry):
    if member.get('account_type') == 'single' and entry.get('subscription_only'):
        return 'MEMBERSHIP_NEEDED'
    maximum = member.get('budget')
    if maximum and maximum.isdecimal() and entry.get('price_cents') is not None:
        price = integer(entry['price_cents'],'sale price',50,1000000)
        if price>int(maximum):
            return 'MEMBER_BUDGET_LIMIT'
    avoided = set(member.get('avoid_tags','').split(','))
    declared = strings(entry.get('ingredients', []), 'ingredient tags', 30)
    return 'EXCLUDED_MENU' if avoided.intersection(declared) else ''


def scheduled_delivery(entry, request, start):
    raw = entry.get('date_exceptions',[])
    dates = {}
    for value in sequence(raw,'delivery date exceptions',60):
        rule = mapping(value,'delivery day override')
        day = date_value(rule.get('day'))
        if day<start:
            continue
        account = rule.get('member')
        if account is not None and account!=request.actor:
            continue
        status = rule.get('accepting')
        if type(status) is not bool:
            raise ContractError('SHIP_STATUS_REQUIRED')
        priority = integer(rule.get('priority',0),'planning priority',0,20)
        prior = dates.get(day,(-1,True))
        if priority>prior[0] or priority==prior[0] and not status:
            dates[day] = (priority,status)
    return dates


def dispatch_days(start, common, weekdays, customized):
    available = []
    for increment in range(common.max_wait+1):
        target = start+timedelta(days=increment)
        rule = customized.get(target)
        if target in common.closed or (rule and not rule[1]):
            continue
        if rule or target.weekday() in weekdays:
            available.append(target.isoformat())
        if len(available)>=common.count:
            return available
    return available


def subscriber_cutoff_entry(request, row):
    field = row.get('shipment_cutoff')
    if field is None:
        return None
    options = mapping(field,'shipping cutoff')
    when = integer(options.get('published_at'),'cutoff issued')
    deadline = integer(options.get('latest_at'),'latest subscription time')
    if when>request.at:
        return None
    if deadline<=when:
        raise ContractError('INVALID_SHIPMENT_CUTOFF')
    return request.at>=deadline


def last_renewal_request(request, data):
    end = data.get('renew_by')
    if end is None:
        return False
    return request.at>=integer(end,'renewal cutoff')


def check(row, request, settings, cohort):
    entry = row['attributes']
    if subscriber_cutoff_entry(request,entry) or last_renewal_request(request,entry):
        return ItemAssessment.refuse('RENEWAL_CUTOFF_PASSED')
    reason = restrictions(request.facets,entry)
    if reason:
        return ItemAssessment.refuse(reason)
    trunk = identifier(entry.get('delivery_route','central'),'delivery route')
    if trunk in settings.blocked_routes:
        return ItemAssessment.refuse('DELIVERY_ROUTE_PAUSED')
    details = {'renewal_flow':cohort.lane if cohort is not None else 'standard','delivery_route':trunk}
    desired_day = request.facets.get('delivery_from')
    if desired_day:
        start = date_value(desired_day)
        weekdays = {integer(day,'weekday',0,6) for day in sequence(entry.get('weekdays',[1,4]),'weekday list',7)}
        overrides = scheduled_delivery(entry,request,start)
        opening = dispatch_days(start,settings,weekdays,overrides)
        if not opening:
            return ItemAssessment.refuse('DELIVERY_WINDOW_EMPTY')
        days = (date_value(opening[0])-start).days
        planned = len(opening)
        complete = planned>=settings.count
        details['next_ship_days'] = opening
        details['periods_planned'] = planned
        details['periods_required'] = settings.count
        details['period_complete'] = complete
        details['planner_source'] = 'date_overrides' if overrides else 'weekly_schedule'
        details['closed_days_within_plan'] = sum(start<=item<=date_value(opening[-1]) for item in settings.closed)
        speed = SPEED_CEILING - SPEED_RANGE*days/settings.max_wait
        if complete:
            return ItemAssessment(speed,details)
        # A plan that cannot chain the required consecutive periods must never match or
        # outrank a full-period plan: cap it below the slowest reachable full-period
        # speed, then scale by the fraction of required periods it can actually deliver.
        multiplier = min(speed,SPEED_CEILING-SPEED_RANGE)*planned/settings.count
        return ItemAssessment(multiplier,details)
    return ItemAssessment(details=details)
