"""Chronological replay over aggregate extracts; measurement precedes hourly CVR."""
import csv
import hashlib
import json
import operator
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypedDict

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from monitor.core.detectors import DetectorState, CvrResult, TrafficResult, MeasurementResult, OrderOutageResult
    from monitor.core.incidents import Detector
    from replay.records import ReplayData, RunResult, HourlyCheck, HealthCheck, HealthAlert, HourlyAlert, Alert

    class HourlyContext(TypedDict):
        time: str
        tick: int
        mode: str
        severity: Literal['P2'] | None
        mode_label: str
        disruption: str | None
        baseline_disruptions: list[dict[str, str]]

from monitor.core.detectors import Calibration, Measurement, Adopted, SourceHealth, cvr, order_outage, traffic
from monitor.core.incidents import Incidents
from monitor.core.timegrid import PT, midnight, ticks

START, END = date(2026,8,31), date(2026,9,23)
EG_START = date(2026,9,16)
DISRUPTIONS = {date(2026,9,d):label for days,label in (
    ([2,3,4,15,16,17,18],'pageview_gaps'), ([10,11],'eg10_general_diversion'), ([12,22],'traffic_burst')) for d in days}
DATA = Path(__file__).resolve().parent/'data'
DEFAULT_PARAMETERS = Adopted()

# Native reads of unchecked JSON retain Python's exceptions; no record shape is claimed.
_item: "Callable[..., object]" = operator.getitem
_contains: "Callable[..., bool]" = operator.contains


def days() -> list[date]:
    return [START+timedelta(days=i) for i in range((END-START).days+1)]


def load_data(delay: int=0) -> "ReplayData":
    loads: "Callable[..., object]" = json.loads
    manifest = loads((DATA/'manifest.json').read_text())
    loaded: "ReplayData" = {'hourly':{}, 'health':{}, 'ingestion':{}, 'diagnostics':{}}
    for d in days():
        for kind in loaded:
            name = f'{kind}-{d}-delay{0 if kind=="diagnostics" else delay}.tsv'
            path = DATA/name
            if not path.exists() or not _contains(manifest,name) or not _item(_item(manifest,name),'complete'):
                continue  # The engine produces missing_data; never fabricate zero.
            if hashlib.sha256(path.read_bytes()).hexdigest()!=_item(_item(manifest,name),'data_sha256'):
                raise ValueError(f'aggregate integrity failure: {name}')
            with path.open() as f:
                for row in csv.DictReader(f,delimiter='\t'):
                    tick = int(row['tick'])
                    if kind=='diagnostics':
                        loads = json.loads
                        loaded[kind].setdefault(tick,{})[row['dimension']] = loads(row['top'])
                    else:
                        if tick in loaded[kind]:
                            raise ValueError(f'duplicate instant: {name}/{tick}')
                        loaded[kind][tick] = {k:float(v) if k.endswith('_median_lag_seconds') else int(v) for k,v in row.items()}
    return loaded


def clock_index(rows: "Mapping[int, dict[str, int]]") -> dict[tuple[date, int, int, int], dict[str, int]]:
    # Fold is part of the key: a repeated hour is not silently merged or counted twice.
    return {(datetime.fromtimestamp(t,PT).date(),datetime.fromtimestamp(t,PT).hour,
             datetime.fromtimestamp(t,PT).minute,datetime.fromtimestamp(t,PT).fold):r for t,r in rows.items()}


def previous(index: dict[tuple[date, int, int, int], dict[str, int]], at: datetime,
             count: int, column: str, start: date | None=None) -> list[int | None]:
    out: list[int | None]=[]
    for i in range(1,count+1):
        d=at.date()-timedelta(days=i)
        row=index.get((d,at.hour,at.minute,at.fold)) if start is None or d>=start else None
        out.append(row.get(column) if row else None)
    return out


def run(data: "ReplayData", mode: str='strict', bootstrap: bool=True, parameters: Adopted=DEFAULT_PARAMETERS,
        min_days: int=7, phi_override: "int | float | dict[str, int | float | None] | None"=None) -> "RunResult":
    if mode not in ('strict','any_purchase'):
        raise ValueError(mode)
    field = 'conv_eg' if mode=='strict' else 'conv_any'
    history_start = EG_START if mode=='strict' else START
    hourly=clock_index(data['hourly']); health=clock_index(data['health'])
    calibration=Calibration(bootstrap); measurement=Measurement(parameters); incidents=Incidents(mode)
    checks: "list[HourlyCheck]" = []; alerts: "list[Alert]" = []
    state_counts: "dict[str, Counter[DetectorState]]" = {name:Counter() for name in ('measurement','order_outage','cvr','traffic')}
    measurement_ticks: dict[int, bool] = {}; phi_by_day: dict[str, int | float | None] = {}
    health_checks: "list[HealthCheck]" = []
    for day in days():
        phi=calibration.midnight(midnight(day))
        if phi_override is not None:
            phi=phi_override.get(str(day)) if isinstance(phi_override,dict) else phi_override
        phi_by_day[str(day)]=phi
        for at in ticks(day):
            tick=int(at.timestamp()); row=data['health'].get(tick)
            # Explicit simulation: complete successful Admin API polling and separate
            # ingestion probes at every tick. No historical service existed.
            source=SourceHealth(tick, ingestion_probe_at=tick)
            pv_history=previous(health,at,7,'pageviews_30m')
            ingestion=data.get('ingestion',{}).get(tick)
            m=measurement.evaluate(row if ingestion is not None else None,source,tick,day>=date(2026,9,15),pv_history,ingestion)
            if 'holds_cvr' not in m:
                raise KeyError('holds_cvr')
            measurement_ticks[tick]=m['holds_cvr']
            outage=order_outage(row,source,tick,parameters)
            health_results: "list[tuple[Detector, MeasurementResult | OrderOutageResult]]" = [('measurement',m),('order_outage',outage)]
            for detector,value in health_results:
                state_counts[detector][value['state']]+=1
                item=incidents.evaluate(detector,tick,value,at)
                if value['state']=='alert':
                    if detector=='measurement':
                        health_alert: "HealthAlert" = {'time':at.isoformat(),'tick':tick,'detector':detector,'incident_id':item['id'] if item else None,**m}
                    else:
                        health_alert = {'time':at.isoformat(),'tick':tick,'detector':detector,'incident_id':item['id'] if item else None,**outage}
                    alerts.append(health_alert)
                if detector=='measurement':
                    health_check: "HealthCheck" = {'tick':tick,'detector':detector,**m}
                else:
                    health_check = {'tick':tick,'detector':detector,**outage}
                health_checks.append(health_check)
            if at.minute!=5 or at.hour==0:
                continue
            current=data['hourly'].get(tick)
            history: list[dict[str, int] | None]=[]; baseline_flags: list[dict[str, str]]=[]
            for i in range(1,15):
                d=day-timedelta(days=i)
                prior=hourly.get((d,at.hour,at.minute,at.fold)) if d>=history_start else None
                history.append({'cohort':prior['cohort'],'converted':prior[field]} if prior else None)
                if prior and d in DISRUPTIONS:
                    baseline_flags.append({'day':str(d),'disruption':DISRUPTIONS[d]})
            cv=cvr({'cohort':current['cohort'],'converted':current[field]} if current else None,
                   history,phi,m['holds_cvr'],min_days)
            calibration.add(at,cv)
            tr=traffic(current['traffic'] if current else None,previous(hourly,at,7,'traffic'))
            diagnostic=data['diagnostics'].get(tick,{})
            hourly_results: "list[tuple[Detector, CvrResult | TrafficResult]]" = [('cvr',cv),('traffic',tr)]
            for detector,value in hourly_results:
                context: "HourlyContext" = {'time':at.isoformat(),'tick':tick,'mode':mode,
                    'severity':'P2' if value['state']=='alert' else None,
                    'mode_label':('contract result of record' if mode=='strict' and min_days>=7 else 'six-day comparison accepted for Sep 22 history; not the production metric' if mode=='strict' else 'comparison accepted for Sep 22 history; not the production metric'),
                    'disruption':DISRUPTIONS.get(day),'baseline_disruptions':baseline_flags if detector=='cvr' else
                    [{'day':str(day-timedelta(days=i)),'disruption':DISRUPTIONS[day-timedelta(days=i)]} for i in range(1,8) if day-timedelta(days=i) in DISRUPTIONS]}
                value.update(**context)
                if value['state'] in ('alert','watch'):
                    value['diagnostics']=diagnostic
                if current and detector=='cvr':
                    cv['numerator_availability'] = ('unavailable_order_id_defect' if mode=='strict' and day<date(2026,9,15)
                        else 'partial_defect_day_excluded_from_history' if mode=='strict' and day<EG_START else 'observed')
                    cv['unfiltered']={k:current[k] for k in ('cohort_all','conv_eg_all','conv_any_all','excl_meta','excl_screen','excl_nonus','protection_diff')}
                state_counts[detector][value['state']]+=1
                item=incidents.evaluate(detector,tick,value,at)
                if value['state']=='alert':
                    if detector=='cvr':
                        hourly_alert: "HourlyAlert" = {'detector':detector,'incident_id':item['id'] if item else None,**cv,**context}
                    else:
                        hourly_alert = {'detector':detector,'incident_id':item['id'] if item else None,**tr,**context}
                    alerts.append(hourly_alert)
                if detector=='cvr':
                    hourly_check: "HourlyCheck" = {'detector':detector,**cv,**context}
                else:
                    hourly_check = {'detector':detector,**tr,**context}
                checks.append(hourly_check)
    return {'mode':mode,'bootstrap':bootstrap,'parameters':parameters.report(),
                'min_days':min_days,'phi_by_day':phi_by_day,'freezes':calibration.freezes,
                'checks':checks,'health_checks':health_checks,'measurement_ticks':measurement_ticks,
                'state_counts':{k:dict(v) for k,v in state_counts.items()},'alerts':alerts,'incidents':incidents.items,
                'intended_notifications':incidents.events}
