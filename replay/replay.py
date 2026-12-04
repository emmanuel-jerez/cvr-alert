"""Reproduce corrected-replay evidence from saved aggregates, offline (stdlib only)."""
import csv
import json
import operator
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from replay.records import (ReplayData, RunResult, SensitivitySummary, Simulations,
                                SettingsCounts, SettingsReview, ReplaySensitivity, ReplayReport,
                                NumeratorComparison, ExtractCompleteness)

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from monitor.core.detectors import Adopted
from replay.engine import DATA, days, load_data, run
from replay.reporting import acceptance, compact, markdown, sensitivity_summary, write_checks, review_incidents, compact_acceptance, write_lifecycle, review_comparison
from replay.simulations import monitor_failure, source_failure, zero_orders

ROOT=Path(__file__).resolve().parent.parent
EVIDENCE=ROOT/'evidence'/'corrected-replay-2026-09-24'

# JSON stays unchecked: native reads/iteration/sums do not imply a record schema.
_item: "Callable[..., object]" = operator.getitem
_method: "Callable[..., Callable[[object], object]]" = operator.methodcaller
_iter: "Callable[..., Iterator[object]]" = iter
_sum: "Callable[..., object]" = sum


def main() -> None:
    data=load_data(); parameters=Adopted()
    output=ROOT/'replay'/'output';output.mkdir(exist_ok=True)
    def summarize(run_result: "RunResult", base: "RunResult", name: str) -> "SensitivitySummary":
        write_checks(run_result,output,name,hourly_only=True)
        write_lifecycle(run_result,output,name)
        return {**sensitivity_summary(run_result,base),'detail_files':[
            f'replay/output/{name}-checks.tsv',f'replay/output/{name}-lifecycle.tsv']}
    simulations: "Simulations" = {'zero_orders':zero_orders(data),'watchdog':monitor_failure(),'source_staleness':source_failure()}
    primary={mode:run(data,mode) for mode in ('strict','any_purchase')}
    def counts(r: "RunResult") -> "SettingsCounts":
        return {'held_cvr':r['state_counts']['cvr'].get('held',0),
                    'incidents':len(r['incidents']),
                    'measurement_incidents':sum(i['detector']=='measurement' for i in r['incidents']),
                    'measurement_held_ticks':sum(r['state_counts']['measurement'].get(s,0) for s in ('alert','held'))}
    previous_parameters=replace(parameters,pageview_expected_min=100,capture_p1_orders=10)
    adopted_settings_review: "SettingsReview" = {}
    def compare_settings(delay: int, inputs: "ReplayData", current: "dict[str, RunResult]") -> None:
        adopted_settings_review[str(delay)]={mode:{
            'before':counts(run(inputs,mode,bootstrap=False,parameters=previous_parameters)),
            'after':counts(r)} for mode,r in current.items()}
    compare_settings(0,data,primary)
    boot_off={mode:run(data,mode,bootstrap=False) for mode in primary}
    sensitivity: "ReplaySensitivity" = {
        'bootstrap_off':{mode:{**summarize(r,primary[mode],mode+'-bootstrap_off'), 'acceptance':compact_acceptance(acceptance(r,simulations))} for mode,r in boot_off.items()},
        'availability_delay_minutes':{},
        'measurement_sensitivity':{},
        'six_day_counterfactual':{},
    }
    availability_runs={'0':primary}
    for delay in (5,15):
        delayed=load_data(delay)
        availability_runs[str(delay)]={mode:run(delayed,mode) for mode in primary}
        compare_settings(delay,delayed,availability_runs[str(delay)])
        sensitivity['availability_delay_minutes'][str(delay)]={mode:summarize(r,primary[mode],mode+f'-delay{delay}') for mode,r in availability_runs[str(delay)].items()}
    variations={
        'less_holding':replace(parameters,linkage_min=.50,linkage_buyers=20,source_stale_minutes=20,pageview_expected_min=400,recovery_ticks=1),
        'more_holding':replace(parameters,linkage_min=.80,linkage_buyers=5,source_stale_minutes=5,pageview_expected_min=100,recovery_ticks=6),
    }
    # One-at-a-time experiments make each hold effect attributable.
    for field, choices in {'linkage_min':(.5,.8), 'linkage_buyers':(5,20),
                               'source_stale_minutes':(5,20), 'pageview_expected_min':(100,400), 'capture_p1_orders':(10,40),
                               'recovery_ticks':(1,6)}.items():
        for choice in choices:
            variations[f'{field}_{choice}']=replace(parameters,**{field:choice})
    for name,params in variations.items():
        sensitivity['measurement_sensitivity'][name]={
            'parameters':{k:{**v,'status':'sensitivity comparison' if v['value']!=getattr(parameters,k) else 'ADOPTED'}
                        for k,v in params.report().items()},
            'modes':{mode:summarize(run(data,mode,parameters=params),primary[mode],mode+'-'+name) for mode in primary}}
    for name,phi in (('six_day_floor_phi',2.5),('six_day_any_purchase_prior_freeze_phi',primary['any_purchase']['phi_by_day']),
                     ('six_day_any_purchase_no_bootstrap_prior_freeze_phi',boot_off['any_purchase']['phi_by_day'])):
        sensitivity['six_day_counterfactual'][name]=summarize(run(data,'strict',min_days=6,phi_override=phi),primary['strict'],name)
    comparison: "list[NumeratorComparison]" = []
    for tick,row in sorted(data['hourly'].items()):
        from datetime import datetime
        from monitor.core.timegrid import PT
        at=datetime.fromtimestamp(tick,PT)
        if at.date().isoformat()>='2026-09-16':
            comparison.append({'time':at.isoformat(),'cohort':row['cohort'],'converted_any':row['conv_any'],'converted_eg':row['conv_eg'],'difference':row['conv_any']-row['conv_eg'],'protection_diff':row['protection_diff']})
    with (output/'numerator-comparison.tsv').open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(comparison[0]),delimiter='\t',lineterminator='\n')
        writer.writeheader();writer.writerows(comparison)
    loads: "Callable[..., object]" = json.loads
    manifest=loads((DATA/'manifest.json').read_text())
    completeness: "list[ExtractCompleteness]" = []
    for day in days():
        found=[m for m in _iter(_method('values')(manifest)) if _item(m,'day')==str(day)]
        complete=len(found)==10 and all(_item(m,'complete') for m in found)
        completeness.append({'day':str(day),'complete':complete,'extracts':len(found),'expected_extracts':10,
                                 'rows':_sum(_item(m,'rows') for m in found)})  # pyright: ignore[reportArgumentType]  unchecked manifest.json rows count value; sum and completeness.append keeps its native failure
    validations={}
    for path in sorted(DATA.glob('*validation*.tsv'))+sorted(DATA.glob('validation-*.tsv')):
        with path.open() as f:validations[path.name]=list(csv.DictReader(f,delimiter='\t'))
    report: "ReplayReport" = {
        'title':'Corrected replay — result of record plus labeled comparisons','project':194853,'timezone':'America/Los_Angeles',
        'status':'step 1 accepted (Sep 24 decision); replay re-run with adopted settings' if all(x['complete'] for x in completeness) else 'extraction incomplete; acceptance not established',
        'assumptions':[
            'Reconstructed availability: event timestamp and created_at strictly before cutoff; extra delay applied to created_at for both sources.',
            'Order created_at assumes immediate Admin API availability, not warehouse sync availability.',
            'Historical poll success, pagination completion and ingestion-probe health are SIMULATED; recent per-source delivered-event lag is observed.',
            'Current order attributes, person identity resolution and current prefix list may differ from historical state.',
            'Hourly checks 01:05–23:05 Pacific; first views 23:00–24:00 never enter a CVR cohort.',
            'No distinct rolling counts are summed across buckets. No person/order IDs, IPs, or emails were exported.',
            'Any visible same-day browser purchase protects a cohort person from exclusion in every mode.',
        ],
        'extraction_completeness':completeness,'validation':validations,
        'parameters':{**parameters.report(),
            'ingestion_lag':{'status':'ADOPTED','value':'exact median (mean of middle pair for even counts) across trailing-15-minute deliveries per pageview/purchase/cart source, requiring >=5 deliveries; median > source_stale_minutes; fewer deliveries = unavailable latency evidence, not failure; client-derived timestamps limit causal interpretation'},
            'measurement_severity':{'status':'ADOPTED','value':'P1 capture unavailable, capture bound below floor with >=20 orders, or unavailable/lagging source; P2 capture bound below floor with 1–19 orders, degraded linkage or pageview loss; loss prompts site/ads/tracking availability check'},
            'capture_severity':{'status':'ADOPTED','value':'one-sided Wilson upper90 <75% with >=1 qualifying order over 3h: P1 with >=20 orders, P2 with 1–19; unavailable capture stays P1'},
            'bootstrap':{'status':'ADOPTED','value':'first midnight with >=20 eligible prior raw z, before a qualifying Monday freeze; hold until next Monday; on by default, including after restarts/baseline resets'},
            'dst_baseline_fold':{'status':'PROPOSED, not decided','value':'require matching fold; missing repeated-hour history stays insufficient; no DST transition in extracted dates'},
            'thread_updates':{'status':'ADOPTED','value':'changed measurement reasons/traffic direction or CVR |z| worsening by at least 1'},
            'history_bridge':{'status':'comparison; used for Sep 22 historical acceptance (Sep 24 decision); not the production metric','value':'any_purchase comparison from Aug31; comparison run accepted for Sep 22 historical acceptance; the strict seven-day metric applies going forward'},
            'six_day_counterfactual':{'status':'comparison; used for Sep 22 historical acceptance (Sep 24 decision); not the production metric','value':'strict numerator, min6 history, floor or past-frozen any_purchase phi'},
        },
        'modes':{mode:compact(r) for mode,r in primary.items()},
        'acceptance':compact_acceptance([e for r in primary.values() for e in acceptance(r,simulations)]),
        'sensitivity':sensitivity,'simulations':simulations,'numerator_comparison':{'detail_file':'replay/output/numerator-comparison.tsv','checks':len(comparison),
            'difference_check_memberships':sum(r['difference'] for r in comparison),'max_per_check_difference':max(r['difference'] for r in comparison)},
        'lag_rule_review':review_comparison(json.loads((DATA/'lag-rule-review-baseline.json').read_text()),availability_runs),  # pyright: ignore[reportAny]  unchecked saved lag-rule baseline JSON value; review_comparison keeps its native failure
        'adopted_settings_review':adopted_settings_review,
        'detail_files':{m:f'replay/output/{m}-checks.tsv' for m in primary},
        'actionability_review':[v for r in primary.values() for v in review_incidents(r)],
        'purchaser_protection_difference_total_check_memberships':sum(r['protection_diff'] for r in data['hourly'].values()),
        'open_decisions':[
            'DST baseline fold matching: proposed, not decided; no transition in the extracted dates.',
        ]}
    # Compact aggregates only; detailed inspection belongs in report.md / output TSVs.
    payload=json.dumps(report,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n'
    if len(payload.encode()) >= 750_000:
        raise ValueError('Evidence exceeds compact-aggregate size budget')
    _ = EVIDENCE.with_suffix('.json').write_text(payload)
    _ = (ROOT/'replay'/'report.md').write_text(markdown(report))
    for r in primary.values():write_checks(r,output)
    print('Saved '+str(EVIDENCE.with_suffix('.json')))
    print('Daily extraction completeness:',sum(x['complete'] for x in completeness),'/',len(completeness))
    for mode,r in primary.items():
        print(mode, r['state_counts'], 'incidents:',len(r['incidents']))
    for e in report['acceptance']:
        if e.get('expected') and e['case']!='ordinary days':
            print(e['mode'],e['case'],e['detector'],e['result'],(e.get('first') or {}).get('time'))


if __name__=='__main__':main()
