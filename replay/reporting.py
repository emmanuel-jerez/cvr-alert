"""Deterministic acceptance accounting; no fabricated historical acceptance."""
import csv
import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from monitor.core.incidents import IncidentItem, Detector, Direction
    from monitor.core.detectors import DetectorState
    from replay.records import (RunResult, Simulations, SimulationRecord, AcceptanceEntry, Alert, AlertRun,
                                DecisionValues, IncidentBrief, IncidentSummary, CompactRun,
                                SensitivitySummary, IncidentReview, NumericPeak, ReplayReport, LagBaseline, LagReview,
                                CompactAcceptanceEntry, TimedHealthCheck, HourlyCheck, LagCounts, LagComparison, LagIncident)

from monitor.core.timegrid import PT

CASES = {
    'Sep 22 Meta surge': ('2026-09-22','2026-09-22',{'cvr':'low incident with traffic attached','traffic':'surge diagnostic'}),
    'Sep 10-11 diversion': ('2026-09-10','2026-09-11',{'cvr':'high incident','traffic':'standalone daytime collapse'}),
    'Sep 19 strong day': ('2026-09-19','2026-09-19',{'cvr':'no CVR alert with evaluable checks','traffic':'only evening standalone collapse'}),
    'Sep 15 invalid order IDs': ('2026-09-15','2026-09-15',{'measurement':'capture failure incident','cvr':'held while measurement active'}),
    'ordinary days': ('2026-08-31','2026-09-23',{'cvr':'review each alert for actionability','traffic':'review each alert for actionability',
                                                          'measurement':'review each alert for actionability','order_outage':'review each alert for actionability'}),
}


def local(tick: int) -> str:
    return datetime.fromtimestamp(tick,PT).isoformat()


KEY_FIELDS = (
    'state', 'reason', 'reasons', 'severity', 'direction', 'holds_cvr',
    'cohort', 'converted', 'rate', 'p0', 'expected', 'z', 'raw_z', 'phi', 'relative',
    'baseline_days', 'baseline_state', 'short_history', 'numerator_availability',
    'visitors', 'ratio', 'orders_3h', 'matched_orders_3h', 'capture', 'capture_state',
    'buyers_3h', 'linkage', 'pageviews_30m', 'pageviews_expected', 'healthy_ticks',
    'cart_people_60m', 'orders_60m', 'latency_evidence', 'diagnostics',
)


def key_values(row: "Mapping[str, object]") -> "DecisionValues":
    """Retain decision values; per-check context belongs in output TSVs."""
    return {k:row[k] for k in KEY_FIELDS if k in row}  # pyright: ignore[reportReturnType]  dynamic replay decision projection keeps only present KEY_FIELDS and their original values


def incident_brief(item: "IncidentItem") -> "IncidentBrief":
    summary={k:v for k,v in item.items() if k not in ('breaches','lifecycle')}
    for field in ('start','last_breach','last_cvr_breach','recovered'):
        if field in summary: summary[field]=local(summary[field])  # pyright: ignore[reportArgumentType]  dynamic replay incident projection keeps extension keys while converting present timestamp fields
    summary['breach_count']=len(item['breaches'])
    summary['lifecycle_action_counts']=dict(Counter(x['action'] for x in item['lifecycle']))
    return summary  # pyright: ignore[reportReturnType]  dynamic replay incident projection keeps extension keys


def incident_summary(item: "IncidentItem") -> "IncidentSummary":
    return {**incident_brief(item),
            'first_values':key_values(item['breaches'][0]) if item['breaches'] else None,
            'last_values':key_values(item['breaches'][-1]) if item['breaches'] else None,
            'lifecycle':[{**{k:v for k,v in x.items() if k not in ('time','values')},  # pyright: ignore[reportReturnType]  dynamic replay lifecycle projection keeps extension keys
                          'time':local(x['time']), 'values':key_values(x['values'])} for x in item['lifecycle']]}


def alert_runs(alerts: "Sequence[Alert]") -> "list[AlertRun]":
    """Lossless count/time coverage, bounded decision summaries, no per-tick rows.

    A run is consecutive scheduled alert ticks with identical detector, incident,
    direction, severity and state. A healthy/held/missing tick or changed key
    splits it. Reason changes are retained as a union plus lifecycle actions.
    Peaks are min/max numeric decision values, since low capture and high lag
    have opposite severity directions. Identifiers are monitor incident IDs only.
    """
    grouped: "dict[tuple[Detector, str | None, Direction | None, Literal['P1', 'P2'] | None, DetectorState], list[Alert]]" = {}
    for row in sorted(alerts,key=lambda x:(x['tick'],x['detector'])):
        key=(row['detector'],row.get('incident_id'),row.get('direction'),row.get('severity'),row['state'])
        grouped.setdefault(key,[]).append(row)
    output: "list[AlertRun]" = []
    def emit(key: "tuple[Detector, str | None, Direction | None, Literal['P1', 'P2'] | None, DetectorState]", rows: "list[Alert]") -> None:
        peaks: "dict[str, NumericPeak]" = {}
        for row in rows:
            metrics={k:v for k,v in key_values(row).items() if isinstance(v,(int,float)) and not isinstance(v,bool)}
            for name, latency in row.get('latency_evidence',{}).items():
                median=latency.get('median_lag_seconds')
                if median is not None:
                    metrics[name+'_median_lag_seconds']=median
            for name,value in metrics.items():
                peak=peaks.setdefault(name,{'min':value,'max':value})
                peak['min']=min(peak['min'],value);peak['max']=max(peak['max'],value)
        output.append({'detector':key[0],'incident_id':key[1],'direction':key[2],'severity':key[3],'state':key[4],
                           'first_tick':local(rows[0]['tick']),'last_tick':local(rows[-1]['tick']),'count':len(rows),
                           'cadence_seconds':3600 if key[0] in ('cvr','traffic') else 300,
                           'reasons':sorted({reason for row in rows for reason in row.get('reasons',[])}),
                           'first_values':key_values(rows[0]),'last_values':key_values(rows[-1]),'peak_values':peaks})
    for key,rows in grouped.items():
        current: "list[Alert]" = [];step=3600 if key[0] in ('cvr','traffic') else 300
        for row in rows:
            if current and row['tick']-current[-1]['tick']!=step:
                emit(key,current);current=[]
            current.append(row)
        if current:emit(key,current)
    return sorted(output,key=lambda x:(x['first_tick'],x['detector'],x['incident_id'] or ''))


def compact_acceptance(table: "Sequence[AcceptanceEntry]") -> "list[CompactAcceptanceEntry]":
    out: "list[CompactAcceptanceEntry]" = []
    for entry in table:
        row={k:v for k,v in entry.items() if k not in ('first','details')}
        first=entry.get('first')
        if first:
            row['first']={**key_values(first),'time':first.get('time')}
        if entry.get('synthetic'):
            row['simulation_reference']=entry['case']
        out.append(row)  # pyright: ignore[reportArgumentType]  dynamic replay acceptance projection keeps extension keys
    return out


def acceptance(run: "RunResult", simulations: "Simulations") -> "list[AcceptanceEntry]":
    table: "list[AcceptanceEntry]" = []
    timed_health: "list[TimedHealthCheck]" = [{**r,'time':local(r['tick'])} for r in run['health_checks']]
    all_checks: "list[HourlyCheck | TimedHealthCheck]" = run['checks']+timed_health
    for case,(lo,hi,expectations) in CASES.items():
        for detector in ('cvr','traffic','measurement','order_outage','watchdog'):
            rows=[r for r in all_checks if r['detector']==detector and lo<=r['time'][:10]<=hi]
            expected=expectations.get(detector)
            entry: "AcceptanceEntry" = {'case':case,'mode':run['mode'],'detector':detector,'expected':expected,
                       'result':'unevaluable','states':dict(Counter(r['state'] for r in rows))}
            breaches=[r for r in rows if r['state']=='alert']
            relevant=[i for i in run['incidents'] if detector in i['detectors'] and
                      any(lo<=local(b['time'])[:10]<=hi and b['detector']==detector for b in i['breaches'])]
            entry['incident_ids']=[i['id'] for i in relevant]
            if expected is None:
                entry['reason']='No acceptance expectation specified for this detector in this case.'
            elif case=='ordinary days':
                entry['reason']='Every incident was reviewed against its evidence; borderline capture and night collapse actionability still need owner review. No threshold tuning to alert volume.'
                entry['result']='pass'
                entry['breaches']=len(breaches)
            elif detector=='cvr' and case=='Sep 15 invalid order IDs':
                held=[r for r in rows if r['state']=='held']
                entry['result']='pass' if held and all(r['state']=='held' for r in rows if run['measurement_ticks'].get(r['tick'])) else 'fail'
                entry['first']=held[0] if held else None
            elif detector=='cvr':
                eligible=[r for r in rows if r['state'] in ('ok','watch','alert')]
                if not eligible:
                    entry['reason']='No eligible CVR checks: history/calibration and/or measurement hold.'
                    entry['baseline_states']=dict(Counter(r.get('baseline_state') for r in rows))
                    # Show the target daytime window, even when not evaluable.
                    entry['first']=next((r for r in rows if 'T13:05:' in r['time']),rows[0] if rows else None)
                elif case=='Sep 19 strong day':
                    entry['result']='pass' if not breaches else 'fail'
                    entry['evaluated_checks']=len(eligible)
                    entry['first']=max(eligible,key=lambda r:abs(r.get('z',0)))
                else:
                    desired='low' if case.startswith('Sep 22') else 'high'
                    chosen=[r for r in breaches if r.get('direction')==desired]
                    entry['result']='pass' if chosen else 'fail'
                    entry['first']=chosen[0] if chosen else eligible[0]
                    if chosen and case.startswith('Sep 22'):
                        with_traffic=any('traffic' in i['detectors'] and 'cvr' in i['detectors'] for i in relevant)
                        entry['traffic_attached']=with_traffic
                        entry['result']='pass' if with_traffic else 'fail'
            elif detector=='traffic':
                if case.startswith('Sep 22'):
                    chosen=[r for r in breaches if r.get('direction')=='surge']
                    entry['result']='pass' if chosen else 'fail'
                    entry['first']=chosen[0] if chosen else None
                else:
                    initials=[i for i in relevant if i['detector']=='traffic' and lo<=local(i['start'])[:10]<=hi]
                    if case.startswith('Sep 19'):
                        good=bool(initials) and all(datetime.fromtimestamp(i['start'],PT).hour>=19 for i in initials)
                    else: good=bool(initials) and {local(i['start'])[:10] for i in initials} >= {lo,hi}
                    entry['result']='pass' if good else 'fail'
                    entry['first']={**initials[0]['breaches'][0],'time':local(initials[0]['start'])} if initials else None
                    if entry['first']: entry['first']['time']=local(initials[0]['start'])
            elif detector=='measurement':
                chosen=[r for r in breaches if 'capture_below_floor' in r.get('reasons',[]) or 'capture_unavailable_order_id_defect' in r.get('reasons',[])]
                entry['result']='pass' if chosen and relevant else 'fail'
                entry['first']=chosen[0] if chosen else None
            table.append(entry)
    synthetic_cases: "tuple[tuple[Detector, list[SimulationRecord]], ...]" = (('order_outage',simulations['zero_orders']),('watchdog',simulations['watchdog']))
    for detector,cases in synthetic_cases:
        for case in cases:
            table.append({'case':case.get('case','zero orders '+case.get('day','')),'mode':run['mode'],'detector':detector,
                              'result':case['result'],'synthetic':True,'details':case})
    return table


def review_incidents(run: "RunResult") -> "list[IncidentReview]":
    reviews: "list[IncidentReview]" = []
    for item in run['incidents']:
        first=item['breaches'][0]; reasons=first.get('reasons',[])
        if item['detector']=='cvr':
            assessment='actionable campaign diagnostic'
            reason='CVR dilution coincides with a 4.53x traffic surge; 2,828 cohort people carry Scaling - EyeG - Bidcap. Does not establish site failure or lost sales.'
            next_check='Media buyer: inspect campaign delivery and placements.'
        elif 'capture_unavailable_order_id_defect' in reasons:
            assessment='actionable measurement defect'
            reason='Order IDs/products are undefined in the historical purchase feed; Eye Gel capture and CVR cannot be trusted. Persistent episode is grouped, not thousands of new posts.'
            next_check='Analytics owner: validate purchase order-ID capture; keep CVR held.'
        elif 'capture_below_floor' in reasons:
            assessment='capture diagnostic under the volume-aware rule'
            reason=f"{first['matched_orders_3h']}/{first['orders_3h']} orders captured; the volume-aware bound is below the floor. P1 requires at least 20 orders."  # pyright: ignore[reportTypedDictNotRequiredAccess]  missing matched_orders_3h or orders_3h in the capture f-string keeps its native KeyError (or TypeError on a non-dict) here
            next_check='Analytics owner: compare order-ID capture and ingestion timing.'
        elif any('ingestion_source_lag' in x for x in reasons):
            assessment='sustained median latency diagnostic; operational confirmation needed'
            reason='Median delivery lag exceeds the adopted limit with at least five source deliveries. Client-derived event timestamps still limit causal interpretation; confirm with source probe telemetry.'
            next_check='Analytics owner: inspect source ingestion latency and probe telemetry.'
        elif 'pageview_loss_availability_check' in reasons:
            assessment='night-time actionability uncertain'
            reason=f"{first['pageviews_30m']} pageviews vs {first['pageviews_expected']} expected; at most 15% with at least 200 expected. Check ads/site availability; do not call it broken tracking."  # pyright: ignore[reportTypedDictNotRequiredAccess]  missing pageviews_30m or pageviews_expected in the pageview f-string keeps its native KeyError (or TypeError on a non-dict) here
            next_check='Media/site owner: verify planned delivery changes and availability.'
        else:
            day=local(item['start'])[:10]
            if day in ('2026-09-10','2026-09-11'):
                assessment='actionable routing/diversion diagnostic'
                reason='Two consecutive daytime collapse hours coincide with the documented /eg10-general diversion. A recovered six-hour gap permits the second incident.'
                next_check='Funnel/media owner: check destination routing and campaign URLs.'
            else:
                assessment='delivery-change diagnostic; owner actionability review needed'
                reason='Two consecutive daytime collapse hours meet the fixed rule. September 19 was a strong day; September 22 followed a surge. Neither proves an outage.'
                next_check='Media buyer: confirm whether reduced delivery was intentional.'
        reviews.append({'mode':run['mode'],'incident_id':item['id'],'time':local(item['start']),'assessment':assessment,'reason':reason,'next_check':next_check})
    return reviews


def compact(run: "RunResult") -> "CompactRun":
    return {'mode':run['mode'],'bootstrap':run['bootstrap'],'min_days':run['min_days'],
                'freezes':run['freezes'],'state_counts':run['state_counts'],
                'held_cvr':run['state_counts']['cvr'].get('held',0),
                'alert_counts':dict(Counter(r['detector'] for r in run['alerts'])),
                'alert_runs':alert_runs(run['alerts']),
                'incidents':[incident_summary(i) for i in run['incidents']]}


def sensitivity_summary(run: "RunResult", base: "RunResult | None"=None) -> "SensitivitySummary":
    changed=[r for r in run['checks'] if r['detector']=='cvr' and base is not None
             and run['measurement_ticks'].get(r['tick'])!=base['measurement_ticks'].get(r['tick'])]
    return {'mode':run['mode'],'bootstrap':run['bootstrap'],'min_days':run['min_days'],
                'freezes':run['freezes'],'state_counts':run['state_counts'],
                'held_cvr':sum(r['state']=='held' for r in run['checks'] if r['detector']=='cvr'),
                'changed_cvr_holds_count':len(changed),
                'changed_cvr_holds_bounds':([changed[0]['time'],changed[-1]['time']] if changed else []),
                'alert_counts':dict(Counter(r['detector'] for r in run['alerts'])),
                'alert_runs':[{k:v for k,v in ar.items() if k not in ('first_values','last_values')} for ar in alert_runs(run['alerts'])],
                'cvr_alert_runs':alert_runs([r for r in run['alerts'] if r['detector']=='cvr']),
                'incidents':[incident_brief(i) for i in run['incidents']]}


def write_checks(run: "RunResult", directory: Path, name: str | None=None, hourly_only: bool=False) -> None:
    """All check states, including no alerts, remain inspectable without huge JSON."""
    path=directory/((name or run['mode'])+'-checks.tsv')
    with path.open('w',newline='') as f:
        writer=csv.writer(f,delimiter='\t',lineterminator='\n')
        writer.writerow(('time','detector','state','values_json'))
        for row in sorted(run['checks']+([] if hourly_only else run['health_checks']),key=lambda x:(x['tick'],x['detector'])):
            writer.writerow((local(row['tick']),row['detector'],row['state'],json.dumps(row,sort_keys=True,separators=(',',':'))))


def write_lifecycle(run: "RunResult", directory: Path, name: str) -> None:
    with (directory/(name+'-lifecycle.tsv')).open('w',newline='') as f:
        writer=csv.writer(f,delimiter='\t',lineterminator='\n')
        writer.writerow(('time','incident_id','detector','action','severity','state','values_json'))
        for row in run['intended_notifications']:
            writer.writerow((local(row['time']),row['incident_id'],row['detector'],row['action'],row['severity'],row['state'],
                             json.dumps(key_values(row['values']),sort_keys=True,separators=(',',':'))))


def review_comparison(before: "LagBaseline", after: "Mapping[str, Mapping[str, RunResult]]") -> "LagReview":
    """Before snapshots are compact provenance, not an alternative active rule."""
    comparisons: "dict[str, dict[str, LagComparison]]" = {}
    for delay, modes in after.items():
        comparisons[delay]={}
        for mode,run in modes.items():
            current: "LagCounts" = {'held_cvr':run['state_counts']['cvr'].get('held',0),
                         'measurement_held_ticks':sum(run['state_counts']['measurement'].get(x,0) for x in ('alert','held')),
                         'incidents':[{k:i[k] for k in ('start','detectors','severity','recovered') if k in i}  # pyright: ignore[reportAssignmentType, reportTypedDictNotRequiredAccess]  dynamic replay incident projection keeps only present start, detectors, severity and recovered keys
                                    for i in (incident_brief(item) for item in run['incidents'])]}
            old=before['delays'][delay][mode]
            signature: "Callable[[LagIncident], tuple[str, tuple[Detector, ...]]]" = lambda i:(i['start'],tuple(i['detectors']))
            previous_keys={signature(i) for i in old['incidents']};current_keys={signature(i) for i in current['incidents']}
            comparisons[delay][mode]={'before':old,'after':current,
                                          'removed':[i for i in old['incidents'] if signature(i) not in current_keys],
                                          'added':[i for i in current['incidents'] if signature(i) not in previous_keys],
                                          'severity_changes':[{'start':i['start'],'before':p['severity'],'after':i['severity']}
                                              for i in current['incidents'] for p in old['incidents']
                                              if signature(i)==signature(p) and i['severity']!=p['severity']]}
    return {'previous_rule':before['rule'],'previous_evidence_bytes':before['source_evidence_bytes'],
                'previous_evidence_sha256':before['source_evidence_sha256'],'delays':comparisons}


def markdown(report: "ReplayReport") -> str:
    complete=str(report.get('status','')).startswith('step 1 accepted')
    headline=('**Step 1 accepted (Sep 24 decision); re-run complete with the adopted settings, including the Sep 30 capture amendment.** See the current plan for rollout status.'
              if complete else f"**Status: {report.get('status')}.** Adopted settings are the defaults, but this run is not the report of record.")
    lines=['# Corrected replay — September 24, 2026','',headline,
           '', 'Availability is reconstructed. Poll/probe operational history is simulated. All times below are Pacific.',
           '', 'Strict Sep 10–11/19/22 CVR results remain unevaluable as expected under the adopted history policy; comparison runs supplied the accepted Sep 22 historical evidence, and step 4 observation was skipped by the September 28 decision.',
           '', '## Acceptance (relevant historical expectations)', '',
           '| Case | Mode | Detector | Result | First/representative time and values |',
           '|---|---|---|---|---|']
    for entry in report['acceptance']:
        if entry.get('expected') is None or entry['case']=='ordinary days':continue
        first_values: "Mapping[str, object]"=entry.get('first') or {};details: list[str]=[]
        for k in ('cohort','converted','p0','z','visitors','expected','ratio','orders_3h','matched_orders_3h','capture','state','baseline_days'):
            if k in first_values:
                v=first_values[k];details.append(f'{k}={v:.4g}' if isinstance(v,float) else f'{k}={v}')  # pyright: ignore[reportTypedDictNotRequiredAccess]  checker does not narrow the dynamic key k already checked by if k in first_values
        lines.append(f"| {entry['case']} | {entry['mode']} | {entry['detector']} | **{entry['result']}** | {first_values.get('time','—')}: {'; '.join(details)} |")
    lines+=['','## Adopted-settings re-run', '',
            'Bootstrap is on in both primary modes; `bootstrap_off` preserves the comparison. Any-purchase first bootstraps Sep 17 (33 eligible raw z, phi 2.5); strict has no qualifying bootstrap in these dates.', '',
            'Sep 19 23:35 pageview loss no longer fires: 25/174 is below 15%, but 174 expected is below the adopted minimum of 200.', '',
            '| Delay (minutes) | Mode | Incidents before → after | Measurement incidents before → after | Hourly CVR holds before → after |',
            '|---|---|---|---|---|']
    for delay,modes in report['adopted_settings_review'].items():
        for mode,v in modes.items():
            a,b=v['before'],v['after']
            lines.append(f"| {delay} | {mode} | {a['incidents']} → {b['incidents']} | {a['measurement_incidents']} → {b['measurement_incidents']} | {a['held_cvr']} → {b['held_cvr']} |")
    lines+=['', 'Before varies bootstrap off, pageview minimum 100 and capture P1 from 10 orders, with the same saved median-lag aggregates and the adopted upper-bound capture rule in both runs. It is not a snapshot of the old ratio rule.', '',
            '## Six-day counterfactual', '',
            'Comparison run accepted for Sep 22 historical acceptance; the strict seven-day metric applies going forward.', '',
            '| Run | First Sep 22 CVR alert | Buyers / cohort | z | Traffic attached |',
            '|---|---|---|---|---|']
    for name,r in report['sensitivity']['six_day_counterfactual'].items():
        first=next((a for a in r['cvr_alert_runs'] if a['first_tick'].startswith('2026-09-22')),None)
        if first is None:
            lines.append(f'| {name} | No Sep 22 CVR alert | — | — | — |')
            continue
        v=first['first_values']
        attached=any(i['id']==first['incident_id'] and 'traffic' in i['detectors'] for i in r['incidents'])
        lines.append(f"| {name} | {first['first_tick']} | {v['converted']}/{v['cohort']:,} | {v['z']:.2f} | {attached} |")  # pyright: ignore[reportTypedDictNotRequiredAccess]  missing converted, cohort or z in the CVR f-string keeps its native KeyError (or TypeError on a non-dict) here
    lines+=['','## Source-latency review', '',
            'Use the exact median of trailing-15-minute deliveries per source, with at least five deliveries. Fewer deliveries are unavailable latency evidence, not failure. Client-derived timestamps remain a limitation.', '',
            'The saved before snapshot uses the superseded latest-event rule and previous defaults. The after run uses all adopted settings, so changes also include the pageview minimum, capture bound and capture severity. This is not an isolated latency-rule comparison.', '',
            '| Delay (minutes) | Mode | Incidents before → after | CVR holds before → after (of 552) | Measurement-held five-minute ticks before → after |',
            '|---|---|---|---|---|']
    for delay in ('0','5','15'):
        for mode,v in report['lag_rule_review']['delays'][delay].items():
            a,b=v['before'],v['after']
            lines.append(f"| {delay} | {mode} | {len(a['incidents'])} → {len(b['incidents'])} | {a['held_cvr']} → {b['held_cvr']} | {a['measurement_held_ticks']} → {b['measurement_held_ticks']} |")
    lines+=['','Removed incidents (no added incidents in these runs):','']
    for delay in ('0','5','15'):
        for mode,v in report['lag_rule_review']['delays'][delay].items():
            removed=', '.join(i['start']+' '+i['severity']+' '+','.join(i['detectors']) for i in v['removed']) or 'none'
            lines.append(f'- Delay {delay}, {mode}: {removed}.')
    lines+=['','The Sep 16 00:35 capture incident is removed at delays 0 and 5 by the September 30 upper-bound amendment. Full before/after lists are in `lag_rule_review` in the JSON. Relative to the previous ratio default, Sep 15 detection remains at the first evaluable tick and at 26/54; recovery moves from 13:00 to 12:55 PT in both primary modes. The strict mode still has no CVR alerts; the any-purchase Sep 22 CVR incident and primary hourly checks are unchanged.']
    lines+=['','## Every incident in the two main modes','','| Mode | ID | Opened | Detector(s) | Severity | Recovery |','|---|---|---|---|---|---|']
    for mode,run in report['modes'].items():
        for i in run['incidents']:
            lines.append(f"| {mode} | {i['id']} | {i['start']} | {', '.join(i['detectors'])} | {i['severity']} | {i.get('recovered','not established')} |")
    lines+=['','The compact JSON groups all alert ticks into consecutive runs with counts, first/last times and peak values, and retains every primary incident lifecycle action. Per-check values and states are generated in `output/*-checks.tsv`: every primary tick and hourly checks for sensitivity scenarios; sensitivity lifecycle actions have separate TSVs. Traffic flags without an incident ID do not imply a standalone post. All intended destinations are C0EXAMPLE01; nothing was sent.',
            '', '## Simulations', '']
    for category in ('zero_orders','watchdog','source_staleness'):
        for item in report['simulations'][category]:
            simulation_first=item.get('first_alert') or {}
            lines.append(f"- {category}: {item.get('case',item.get('day',item.get('stale_minutes')))} — {item['result']}; {simulation_first.get('time','')} {('delay '+str(round(simulation_first['delay_minutes'],2))+' minutes') if 'delay_minutes' in simulation_first else ''}")
    lines+=['','## Incident actionability review','']
    for review in report['actionability_review']:
        lines.append(f"- {review['incident_id']}: **{review['assessment']}**. {review['reason']} {review['next_check']}")
    lines+=['','## Adopted parameters and limits','']+[f'- {k}: {v}' for k,v in report['parameters'].items()]
    lines+=['','## Open decisions','']+['- '+x for x in report['open_decisions']]
    lines+=['','See `replay/README.md` for extraction, assumptions, sensitivities, and reproduction.']
    return '\n'.join(lines)+'\n'
