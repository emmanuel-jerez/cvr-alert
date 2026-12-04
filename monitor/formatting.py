"""Detector-specific notifications; observations never masquerade as confirmed causes."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, NotRequired, TypedDict

if TYPE_CHECKING:
    from .core.detectors import CvrResult, TrafficResult, MeasurementResult
    from .core.incidents import Breach
    from .blocks import SlackBlock
    from .http import ReadFailureEntry


type Numeric = int | float
# JSON triples are lists; sequences cannot encode per-index element types.
type DiagnosticRow = Sequence[str | None | Numeric]
type Diagnostics = Mapping[str, Sequence[DiagnosticRow]]


class FormattingValues(TypedDict, total=False):
    # Presentation reads partial/older records; absence and null are distinct.
    state: str | None
    direction: str | None
    reasons: list[str]
    capture_state: str | None
    cohort: Numeric | None
    converted: Numeric | None
    rate: Numeric | None
    p0: Numeric | None
    visitors: Numeric | None
    expected: Numeric | None
    ratio: Numeric | None
    capture: Numeric | None
    orders_3h: Numeric | None
    matched_orders_3h: Numeric | None
    buyers_3h: Numeric | None
    linkage: Numeric | None
    pageviews_30m: Numeric | None
    pageviews_expected: Numeric | None
    cart_people_60m: Numeric | None
    orders_60m: Numeric | None
    seconds_since_evaluation: Numeric | None
    read_failures: list["ReadFailureEntry"]
    visitor_events_normal: bool
    unfiltered: Mapping[str, Numeric | None] | None
    diagnostics: Diagnostics | None


class FormattingHealth(TypedDict, total=False):
    orders_3h: Numeric | None
    matched_orders_3h: Numeric | None
    buyers_3h: Numeric | None
    linked_buyers_3h: Numeric | None
    pageviews_30m: Numeric | None
    cart_people_60m: Numeric | None
    eg_orders_60m: Numeric | None
    last_order: Numeric | None
    unclassified_orders_3h: Numeric | None


class FormattingSource(TypedDict, total=False):
    order_poll_at: Numeric | None
    order_poll_success: object
    pagination_complete: object


class TrafficPrevious(FormattingValues):
    time: NotRequired[Numeric | None]
    severity: NotRequired[str | None]
    reconstructed: NotRequired[bool]


class FormattingContext(TypedDict, total=False):
    cvr: "CvrResult | FormattingValues | None"
    traffic: "TrafficResult | FormattingValues | None"
    measurement: "MeasurementResult | FormattingValues | None"
    health: FormattingHealth | None
    source: FormattingSource | None
    diagnostics: Diagnostics | None
    traffic_previous: TrafficPrevious | None
    observed_at: Numeric


class FormattingIntent(TypedDict):
    # One input contract for partial presentation records and delivered intents.
    # Packet construction keeps its required subscripts and post-redaction guard.
    detector: str
    time: Numeric
    values: FormattingValues
    action: NotRequired[str]
    severity: NotRequired[str | None]
    mode: NotRequired[str]
    context: NotRequired[FormattingContext]
    previous: NotRequired["Breach | FormattingValues | None"]
    incident_start: NotRequired[Numeric | None]
    late: NotRequired[object]
    incident_id: NotRequired[str]
    seq: NotRequired[int]
    state: NotRequired[str]
    key: NotRequired[str]


from .core.timegrid import PT, cohort_bounds
from . import blocks
from .routing import TECH_CONTACT

DASHBOARD='<https://us.posthog.com/project/00000|Dashboard>'
NAMES: Mapping[str, str]={'cvr':'Conversion rate','traffic':'Traffic','order_outage':'Possible checkout issue','measurement':'Sales reporting check','watchdog':'Monitor issue','monitor_read':'Monitor read issue'}
STATES: Mapping[str | None, str]={'ok':'working normally','held':'improving; conversion alerts paused','alert':'needs attention',
        'missing_data':'not available','insufficient_history':'still building a comparison',
        'insufficient_volume':'too little activity to compare','watch':'being watched'}
MATCH_RATE_REASONS=('capture_below_floor','capture_below_70pct')
OUTAGE_REASONS=('capture_unavailable_read','capture_unavailable_order_id_defect',
                'order_source_unavailable','event_ingestion_source_unavailable',
                'source_unavailable','pageview_loss_availability_check')


def measurement_reason(value: "MeasurementResult | Breach | FormattingValues") -> str | None:
    reasons=value.get('reasons',[])
    for reason in reasons:
        if (reason in OUTAGE_REASONS and reason!='pageview_loss_availability_check') or reason.endswith('_ingestion_source_lag'):
            return reason
    if value.get('capture_state')=='unavailable':return 'capture_unavailable_read'
    if 'pageview_loss_availability_check' in reasons:return 'pageview_loss_availability_check'
    return next((reason for reason in reasons if reason in MATCH_RATE_REASONS),reasons[0] if reasons else None)


def measurement_name(value: "MeasurementResult | Breach | FormattingValues") -> str:
    reason=measurement_reason(value)
    if reason is not None and ((reason in OUTAGE_REASONS and reason!='pageview_loss_availability_check')
                               or reason.endswith('_ingestion_source_lag')):
        return 'Sales tracking down'
    if reason=='pageview_loss_availability_check':return 'Page views low'
    if reason in MATCH_RATE_REASONS:return 'Low order match rate'
    return 'Sales reporting check'


@dataclass
class MessageDocument:
    sections: list[str]
    header: str | None = None
    owner: str | None = None
    notes: tuple[str, ...] = ()
    ping: bool = False

    def text(self) -> str:
        lines=([blocks.no_mentions(self.header)] if self.header else [])
        lines.extend(blocks.no_mentions(section) for section in self.sections)
        if self.owner is not None:
            lines.append(blocks.loud_section(self.owner)['text']['text'] if self.ping else blocks.no_mentions(self.owner))
        return '\n'.join(lines+[blocks.no_mentions(note) for note in self.notes])

    def blocks(self) -> "list[SlackBlock]":
        result: "list[SlackBlock]" = [blocks.header(self.header)] if self.header else []
        for section in self.sections:result.extend(blocks.sections([section]))
        if self.owner is not None:
            result.extend([blocks.loud_section(self.owner)] if self.ping else blocks.sections([self.owner]))
        for note in self.notes:result.extend(blocks.contexts([note]))
        return blocks.bounded(result)


def number(value: object, digits: int=0) -> str:
    return 'unavailable' if value is None else f'{value:,.{digits}f}'


def percent(value: "Numeric | None") -> str:
    return 'unavailable' if value is None else f'{100*value:,.2f}'.rstrip('0').rstrip('.')+'%'


def ratio(value: object) -> str:
    return 'unavailable' if value is None else number(value,2)+'×'


def count(value: object, singular: str, plural: str | None=None) -> str:
    return number(value)+' '+(singular if value==1 else plural or singular+'s')


def safe(value: object) -> str:
    text=' '.join(value.split()) if isinstance(value,str) else ''
    return text.replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')[:300]


def local(tick: "Numeric") -> datetime:
    return datetime.fromtimestamp(tick,PT)


def clock(at: datetime) -> str:
    return str(at.hour%12 or 12)+(f':{at.minute:02d}' if at.minute else '')+('am' if at.hour<12 else 'pm')


def stamp(tick: "Numeric") -> str:
    at=local(tick)
    return f'{at:%Y-%m-%d} {clock(at)} PT'


def span(lo: datetime, hi: datetime, dated: bool=False) -> str:
    start=(f'{lo:%Y-%m-%d} ' if dated else '')+clock(lo)
    end=(f'{hi:%Y-%m-%d} ' if lo.date()!=hi.date() else '')+clock(hi)
    return start+'–'+end


def duration(seconds: "Numeric") -> str:
    seconds=max(0,int(seconds));hours,seconds=divmod(seconds,3600);minutes,seconds=divmod(seconds,60)
    return ' '.join(text for text in (f'{hours:,} h' if hours else '',f'{minutes:,} min' if minutes else '',
                                      f'{seconds:,} s' if seconds else '') if text) or '0 min'


def diagnostics(entry: "FormattingIntent") -> "Diagnostics":
    return entry.get('context',{}).get('diagnostics') or entry['values'].get('diagnostics') or {}


def top(entry: "FormattingIntent", dimension: str) -> "list[DiagnosticRow]":
    return sorted(diagnostics(entry).get(dimension,[]),key=lambda row:-(row[1] if row[1] is not None else 0))[:3]  # pyright: ignore[reportOperatorIssue, reportUnknownLambdaType]  unchecked diagnostics visitor count row[1] value; unary minus keeps its native failure


def campaign(row: "DiagnosticRow") -> str:
    visitors='visitor count unavailable' if row[1] is None else count(row[1],'visitor')
    buyers='buyer count unavailable' if row[2] is None else count(row[2],'buyer')
    return "'"+(safe(row[0]) or '(no campaign)')+"' ("+visitors+', '+buyers+')'


def traffic_summary(value: "TrafficResult | FormattingValues") -> str:
    visitors,expected,relative=value.get('visitors'),value.get('expected'),value.get('ratio')
    if visitors is None:return 'visitor count unavailable'+('; usual traffic '+number(expected) if expected is not None else '')
    text=count(visitors,'visitor')
    if expected is not None:
        text+=' vs '+number(expected)+' usual'
        if relative is not None:text+=' ('+ratio(relative)+')'
    return text


def likely(entry: "FormattingIntent") -> str:
    context=entry.get('context',{});cv=context.get('cvr') or entry['values'];tr=context.get('traffic') or {}
    change=tr.get('direction')
    if change not in ('surge','collapse'):return 'Likely: the cause is still being checked.'
    start=local(entry['time']).replace(minute=0,second=0,microsecond=0)-timedelta(hours=1)
    text=f"Likely: {clock(start)} {change}"+(f" ({ratio(tr.get('ratio'))} typical)" if tr.get('ratio') is not None else '')
    campaigns=top(entry,'utm_campaign')
    if campaigns:
        row=campaigns[0];text+=' led by campaign '+campaign(row)
        if cv.get('direction')=='low' and row[1] and row[2] is not None:
            p0=cv.get('p0')
            if p0 is not None and row[2]/row[1]<p0:  # pyright: ignore[reportOperatorIssue]  unchecked diagnostics buyer and visitor counts row[2] and row[1] value; division keeps its native failure
                text+=", converting below the funnel's expected rate"
    return text+'.'


def cvr_rate(cv: "CvrResult | FormattingValues") -> "Numeric | None":
    n,k=cv.get('cohort'),cv.get('converted')
    return cv.get('rate',k/n if n and k is not None else None)


def cvr_observed(cv: "CvrResult | FormattingValues") -> str:
    bought=cvr_bought(cv);rate=cvr_rate(cv);usual=cv.get('p0')
    if rate is None:
        return bought+'; conversion rate unavailable'+('; usual rate '+percent(usual) if usual is not None else '')
    return bought+' ('+percent(rate)+')'+(' vs '+percent(usual)+' usual' if usual is not None else '; usual conversion rate unavailable')


def cvr_bought(cv: "CvrResult | FormattingValues", *, visitors: bool=False) -> str:
    converted,cohort=cv.get('converted'),cv.get('cohort')
    if converted is None:return 'buyer count unavailable'+(' for '+count(cohort,'visitor') if cohort is not None else '')
    if cohort is None:return count(converted,'buyer')+'; visitor count unavailable'
    return number(converted)+' of '+number(cohort)+(' visitors' if visitors else '')+' bought'


def cvr_comparison(cv: "CvrResult | FormattingValues") -> str:
    rate,usual=cvr_rate(cv),cv.get('p0')
    if rate is None:return 'conversion rate unavailable'+('; usual rate '+percent(usual) if usual is not None else '')
    return percent(rate)+(' vs '+percent(usual)+' usual' if usual is not None else ' (usual rate unavailable)')


def measurement_reasons(value: "MeasurementResult | FormattingValues", health: "FormattingHealth | None"=None) -> list[str]:
    health=health or {};facts: list[str]=[]
    reasons=list(value.get('reasons',[]));primary=measurement_reason(value)
    if primary is not None:
        if primary in reasons:reasons.remove(primary)
        reasons.insert(0,primary)
    for reason in reasons:
        if reason in MATCH_RATE_REASONS:
            orders=value.get('orders_3h',health.get('orders_3h'));matched=value.get('matched_orders_3h',health.get('matched_orders_3h'))
            capture=value.get('capture')
            fact=('order match rate unavailable for the last 3 h' if orders is None or matched is None or capture is None else
                  f"{number(matched)} of {number(orders)} orders matched ({percent(capture)}) in the last 3 h")
        elif reason in ('capture_unavailable_read','capture_unavailable_order_id_defect'):
            fact="can't connect sales tracking to Eye Gel orders"
        elif reason=='order_source_unavailable':fact='latest order report missing or over 10 min old'
        elif reason=='event_ingestion_source_unavailable':fact='visitor and sales tracking updates unavailable'
        elif reason.endswith('_ingestion_source_lag'):
            label={'pageview':'page views','purchase':'purchases','cart':'cart activity'}.get(reason.split('_')[0],'activity')
            fact=label+' slow to reach reporting'
        elif reason=='degraded_linkage':
            buyers=value.get('buyers_3h',health.get('buyers_3h'));linkage=value.get('linkage')
            fact=('buyer-to-visit connection rate unavailable for the last 3 h' if linkage is None else
                  f"{percent(linkage)} of "+(number(buyers)+' ' if buyers is not None else '')+'buyers connected to a visit in the last 3 h')
        elif reason=='pageview_loss_availability_check':
            actual=value.get('pageviews_30m',health.get('pageviews_30m'));expected=value.get('pageviews_expected')
            fact=('page views unavailable for the last 30 min' if actual is None else
                  number(actual)+(f' vs {number(expected)} usual' if expected is not None else '')+' page views in the last 30 min')
        elif reason=='source_unavailable':fact='latest reporting data missing or incomplete'
        else:fact='sales tracking needs a check'
        facts.append(fact)
    return facts or ['sales tracking needs a check']


def monitor_read_cause(value: "FormattingValues") -> str:
    reasons=value.get('reasons',[])
    if 'cvr_checks_paused' in reasons:return 'last two hourly conversion checks skipped'
    if 'read_nontransient' not in reasons:return 'PostHog timing out for 30 min'
    failures: list[str]=[]
    for failure in value.get('read_failures',[]):
        if failure['recovered']:continue
        provider={'posthog':'PostHog','shopify':'Shopify'}.get(failure['provider'],safe(failure['provider']))
        label=provider+' '+safe(failure['query_kind'])+(' query' if provider=='PostHog' else '')
        status=failure['http_status']
        if status is not None:label+=f': HTTP {status}'
        if label not in failures:failures.append(label)
    return '; '.join(failures) or 'a required data read failed'


def watchdog_observed(value: "FormattingValues") -> str:
    observed: list[str]=[]
    if 'evaluation_stopped' in value.get('reasons',[]):
        elapsed=value.get('seconds_since_evaluation')
        observed.append('stopped checking for '+(duration(elapsed) if elapsed is not None else 'at least 15 min'))
    if 'persistent_delivery_failure' in value.get('reasons',[]):observed.append("can't post alerts to Slack (15+ min)")
    return '; '.join(observed) or 'needs attention'


def loud_kind(entry: "FormattingIntent") -> bool:
    action=entry.get('action','initial');detector=entry['detector']
    if action=='escalation':return detector in ('measurement','order_outage') and entry.get('severity')=='P1'
    if action=='attach':return detector=='cvr' and entry['values'].get('direction')=='low'
    return action=='initial' and (detector=='order_outage'
        or detector=='measurement' and entry.get('severity')=='P1'
        or detector=='cvr' and entry['values'].get('direction')=='low')


def is_loud(entry: "FormattingIntent") -> bool:
    return loud_kind(entry) and not (entry.get('action','initial')=='initial' and entry.get('late'))


def loud_document(entry: "FormattingIntent", title: str, statement: str, fact: str, owner: str, extra_fact: str | None=None, *, fact_ending: str='') -> MessageDocument:
    fact=fact[:1].upper()+fact[1:]
    start=entry.get('incident_start')
    if entry.get('action','initial')!='initial' and start is not None and entry['time']-start>=60:
        fact=fact.rstrip('.')+' · '+duration(entry['time']-start)+' after the first alert'
    if entry.get('action','initial')!='initial' and entry.get('late'):
        fact=fact.rstrip('.')+f" · delayed, checked {clock(local(entry['time']))} PT"
    fact+=fact_ending
    if extra_fact is not None:fact+='\n'+extra_fact
    return MessageDocument(header=f'🚨 ACTION NEEDED: {title} · Eye Gel',
                           sections=[statement+'\n'+fact],owner=owner+' · '+DASHBOARD,ping=is_loud(entry))


def metric_title(detector: str, direction: str | None) -> tuple[str, str]:
    if detector=='cvr':
        return {'low':('📉','Conversion rate LOW'),'high':('📈','Conversion rate up')}.get(direction or '',('📊','Conversion rate changed'))
    return {'collapse':('📉','Traffic down'),'surge':('📈','Traffic up')}.get(direction or '',('📊','Traffic changed'))


def cvr_lines(entry: "FormattingIntent") -> MessageDocument:
    context=entry.get('context',{});cv=context.get('cvr') or entry['values'];tr=context.get('traffic') or {}
    lo,hi=(t.astimezone(PT) for t in cohort_bounds(local(entry['time'])))
    window=span(lo,hi)+' PT'
    rates=cvr_comparison(cv)
    bought=cvr_bought(cv,visitors=True)
    if loud_kind(entry):
        statement=(f'*Conversion rate unavailable ({window}).*' if cvr_rate(cv) is None else
                   f"*Conversion rate is {percent(cvr_rate(cv))}; usual rate unavailable ({window}).*" if cv.get('p0') is None else
                   f"*Conversion rate dropped to {rates} ({window}).*")
        fact=bought+(f" · traffic {ratio(tr.get('ratio'))} usual" if tr.get('ratio') is not None else '')
        fact+=' · sales tracking '+STATES.get((context.get('measurement') or {}).get('state'),'not available')
        campaigns=top(entry,'utm_campaign')
        return loud_document(entry,'Conversion rate LOW',statement,fact,
            'Media buyer / funnel owner: check campaign delivery, placements and landing-page links',
            'Top campaign: '+campaign(campaigns[0]) if campaigns else None)
    icon,title=metric_title('cvr',entry['values'].get('direction'))
    return MessageDocument([f'{icon} *{title} · Eye Gel* · {rates} · {window}\n{bought} · {DASHBOARD}'])


def traffic_lines(entry: "FormattingIntent") -> MessageDocument:
    value=entry['values'];end=local(entry['time']).replace(minute=0,second=0,microsecond=0)
    direction=value.get('direction');icon,title=metric_title('traffic',direction)
    previous=entry.get('context',{}).get('traffic_previous')
    consecutive=(direction=='collapse' and previous and previous.get('direction')=='collapse'
                 and previous['time']==entry['time']-3600)  # pyright: ignore[reportTypedDictNotRequiredAccess]  missing traffic_previous time keeps its native KeyError (or TypeError on a non-dict) here
    note=('2nd low hour in a row · check' if consecutive else 'Check')+' ad delivery and landing-page links'
    return MessageDocument([f'{icon} *{title} · Eye Gel* · {traffic_summary(value)} · {span(end-timedelta(hours=1),end)} PT\n{note} · {DASHBOARD}'])


def outage_observed(entry: "FormattingIntent", *, compact: bool=False) -> str:
    health=entry.get('context',{}).get('health') or {};value=entry['values']
    carts=value.get('cart_people_60m',health.get('cart_people_60m'));orders=value.get('orders_60m',health.get('eg_orders_60m'))
    if compact and carts is not None and orders is not None:
        return f"{number(carts)} added to cart, {count(orders,'Eye Gel order')} in the last hour"
    cart_text='cart activity unavailable' if carts is None else count(carts,'visitor')+' added to cart'
    if orders is None:return f'Eye Gel order count unavailable for the last hour; {cart_text}'
    orders_text='No Eye Gel orders' if orders==0 else 'Only '+count(orders,'Eye Gel order')
    return f'{orders_text} in the last hour, but {cart_text}'


def outage_lines(entry: "FormattingIntent") -> MessageDocument:
    context=entry.get('context',{});health=context.get('health') or {};source=context.get('source') or {}
    statement='*'+outage_observed(entry)+'.*'
    last_order=health.get('last_order')
    fact='Last order '+clock(local(last_order))+' PT · ' if last_order else ''
    poll=source.get('order_poll_at')
    age=max(0,context.get('observed_at',entry['time'])-poll) if poll is not None else None
    if source.get('order_poll_success') and source.get('pagination_complete') and age is not None and age<=600:
        fact+=f'order report up to date ({number(age//60)} min old)'
    else:fact+="order report not up to date, so we can't confirm orders stopped"
    return loud_document(entry,'Possible checkout issue',statement,fact,f'<@{TECH_CONTACT}> is checking checkout and order reporting',
                         fact_ending=" · Cart activity alone doesn't prove checkout is down.")


def measurement_lines(entry: "FormattingIntent") -> MessageDocument:
    value=entry['values'];name=measurement_name(value)
    facts=measurement_reasons(value,entry.get('context',{}).get('health'))
    pageviews='pageview_loss_availability_check' in value.get('reasons',[])
    if loud_kind(entry):
        statement={'Sales tracking down':"Sales tracking is down, so conversion numbers can't be trusted right now.",
                   'Page views low':'Page views dropped sharply; the site, ads or tracking may have a problem.',
                   'Low order match rate':"Many Eye Gel orders aren't showing up in tracking."}.get(name,'Sales reporting needs an urgent check.')
        fact='; '.join(facts)+(' · Check the site, ads and tracking' if pageviews else '')
        return loud_document(entry,name,'*'+statement+'*',fact+' · Not evidence that sales dropped; conversion alerts paused.',f'<@{TECH_CONTACT}> is looking into it')
    reassurance=('Check the site, ads and tracking; not evidence that sales changed.' if pageviews else
                 'Order events are still flowing.' if name=='Low order match rate' else 'Not evidence that sales changed.')
    fact=facts[0]+(f' (+{len(facts)-1} more)' if len(facts)>1 else '')
    return MessageDocument([f'🧪 *{name} · Eye Gel* · {fact}\n{reassurance} Conversion alerts paused. <@{TECH_CONTACT}> is checking · {DASHBOARD}'])


def monitor_read_lines(entry: "FormattingIntent") -> MessageDocument:
    value=entry['values'];pause='Conversion checks paused' if 'cvr_checks_paused' in value.get('reasons',[]) else 'Conversion alerts paused'
    return MessageDocument([f"🛠️ *Monitor can't read its data · Eye Gel* · {monitor_read_cause(value)}\n"+
        f'Monitor problem, not a tracking, sales or funnel problem. {pause}. <@{TECH_CONTACT}> is looking into it · {DASHBOARD}'])


def watchdog_lines(entry: "FormattingIntent") -> MessageDocument:
    return MessageDocument([f"🛠️ *Monitor issue · Eye Gel* · {watchdog_observed(entry['values'])}\n"+
        f"Alerts may be missed until it's fixed. <@{TECH_CONTACT}> is looking into it · {DASHBOARD} · Sent by a separate check of the monitor"])


def update_lines(entry: "FormattingIntent") -> MessageDocument:
    detector=entry['detector'];value=entry['values'];action=entry.get('action','update');previous=entry.get('previous') or {}
    title=measurement_name((previous or value) if action=='recovery' else value) if detector=='measurement' else NAMES[detector]
    name=({'Sales tracking down':'Sales tracking','Page views low':'Page views',
           'Low order match rate':'Order match rate','Sales reporting check':'Sales reporting'}[title]
          if detector=='measurement' else title)
    start=entry.get('incident_start');elapsed=duration(entry['time']-start) if start is not None and entry['time']-start>=60 else None
    if action=='recovery':
        measurement={'Low order match rate':'order match rate back above the threshold',
                     'Page views low':'page views back to normal'}.get(title,'sales reporting working again')+'; conversion alerts resumed'
        text={'cvr':'back to normal for 6 h','traffic':'back to normal for 6 h','measurement':measurement,
              'order_outage':'Eye Gel orders are coming through again','watchdog':'monitor checking and posting alerts again',
              'monitor_read':'monitor can read its data again; conversion alerts resumed'}[detector]
        line=f'✅ *{name} resolved* · {text}'+(' · '+elapsed if elapsed is not None else '')
    else:
        if detector=='cvr':now=cvr_observed(value)
        elif detector=='traffic':now=traffic_summary(value)
        elif detector=='measurement':
            now='; '.join(measurement_reasons(value,entry.get('context',{}).get('health')))
            removed=set(previous.get('reasons',[]))-set(value.get('reasons',[]))
            if removed:now+=' · improved: '+', '.join(reason_title(r) for r in sorted(removed))
            if 'pageview_loss_availability_check' in value.get('reasons',[]):now+=' · check the site, ads and tracking'
        elif detector=='order_outage':now=outage_observed(entry,compact=True)
        elif detector=='monitor_read':now=monitor_read_cause(value)
        else:now=watchdog_observed(value)
        icon=({'low':'📉','high':'📈'}.get(value.get('direction') or '', '📊') if detector=='cvr' else
              {'traffic':'📊','order_outage':'🛒','measurement':'🧪','monitor_read':'🛠️','watchdog':'🛠️'}[detector])
        if action=='attach' and detector in ('cvr','traffic'):icon,name=metric_title(detector,value.get('direction'))
        if action=='escalation':icon='🚨'
        verb='' if action=='attach' and detector in ('cvr','traffic') else ' escalated' if action=='escalation' else ' update'
        line=f"{icon} *{name}{verb}* · {now}"
        if elapsed is not None:line+=' · '+elapsed+' in'
    if entry.get('late'):line+=f" · delayed, checked {clock(local(entry['time']))} PT"
    if action=='attach' and detector=='traffic':
        detail=likely(entry)
        if 'led by campaign' in detail:line+='\n'+detail
    return MessageDocument([line])


def reason_title(reason: str) -> str:
    # Older stored incidents/outbox entries may still carry the previous identifier.
    if reason == 'capture_below_70pct':reason = 'capture_below_floor'
    return {'capture_below_floor':'order match rate','degraded_linkage':'connecting purchases to visits',
            'capture_unavailable_read':'sales reporting',
            'capture_unavailable_order_id_defect':'sales reporting',
            'source_unavailable':'reporting updates',
            'pageview_loss_availability_check':'page views','order_source_unavailable':'order reporting',
            'event_ingestion_source_unavailable':'visitor and sales reporting',
            'pageview_ingestion_source_lag':'page view reporting',
            'purchase_ingestion_source_lag':'sales reporting',
            'cart_ingestion_source_lag':'cart reporting'}.get(reason,'sales tracking')


def message_document(entry: "FormattingIntent") -> MessageDocument:
    if entry.get('action','initial')!='initial' and not is_loud(entry):return update_lines(entry)
    render={'cvr':cvr_lines,'traffic':traffic_lines,'order_outage':outage_lines,
            'measurement':measurement_lines,'watchdog':watchdog_lines,'monitor_read':monitor_read_lines}
    document=render[entry['detector']](entry)
    if entry.get('action','initial')!='initial':return document
    notes: list[str]=[]
    if entry.get('late'):notes.append(f"_Delayed alert about the {stamp(entry['time'])} check_")
    mode=entry.get('mode','strict')
    if mode!='strict':
        label='includes purchases of any product' if mode=='any_purchase' else 'uses only six days of history'
        notes.append(f'_COMPARISON · {label}; different from the live Eye Gel measure_')
    document.notes=tuple(notes)
    return document


def format_message(entry: "FormattingIntent") -> str:
    return message_document(entry).text()


def format_blocks(entry: "FormattingIntent") -> "list[SlackBlock]":
    return message_document(entry).blocks()
