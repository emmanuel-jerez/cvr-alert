"""Synthetic offline faults injected over saved real-day aggregate activity."""
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from replay.records import HealthData, SimulationCheck, SimulationRecord

from monitor.core.detectors import Adopted, SourceHealth, order_outage, watchdog, Measurement
from monitor.core.timegrid import PT


def zero_orders(data: "HealthData") -> "list[SimulationRecord]":
    results: "list[SimulationRecord]" = []
    for day in ('2026-09-16','2026-09-19','2026-09-22','2026-09-23'):
        rows=sorted((t,r) for t,r in data['health'].items() if datetime.fromtimestamp(t,PT).date().isoformat()==day)
        # The last order before local noon is an observed aggregate timestamp, not an ID.
        anchor=next(((t,r) for t,r in rows if datetime.fromtimestamp(t,PT).hour==12 and datetime.fromtimestamp(t,PT).minute==0),None)
        if anchor is None or not anchor[1]['last_order']:
            results.append({'day':day,'result':'unevaluable','reason':'missing daytime last-order aggregate'})
            continue
        last=anchor[1]['last_order']; observed: "list[SimulationCheck]" = []
        first: "SimulationCheck | None" = None
        for tick,row in rows:
            if tick<=last or tick>last+65*60:
                continue
            modified=dict(row)
            # Drop every order created after last. At <=60m last itself remains;
            # after 60m the fixed window is provably empty without order-level rows.
            modified['eg_orders_60m']=0 if tick>last+3600 else 1
            out=order_outage(modified,SourceHealth(tick,ingestion_probe_at=tick),tick)
            observed.append({'time':datetime.fromtimestamp(tick,PT).isoformat(),**out})
            if first is None and out['state']=='alert':
                first={'time':datetime.fromtimestamp(tick,PT).isoformat(),'delay_minutes':(tick-last)/60,**out}
        results.append({'day':day,'synthetic':True,'last_order':datetime.fromtimestamp(last,PT).isoformat(),
                            'dropped':'all orders after last_order','result':'pass' if first and first['delay_minutes']<=65 else 'unevaluable',
                            'first_alert':first,'checks':observed,
                            'condition':'>=20 cart adders and complete fresh polling; historical polling is simulated'})
    # The same fault with insufficient activity must NOT turn into an outage alert.
    source=SourceHealth(4000,ingestion_probe_at=4000)
    low=order_outage({'cart_people_60m':19,'eg_orders_60m':0},source,4000)
    results.append({'case':'insufficient_volume','synthetic':True,'result':'pass' if low['state']=='insufficient_volume' else 'fail',**low})
    # Freshness is independent of business volume, and incomplete pagination suppresses zero.
    bad=order_outage({'cart_people_60m':25,'eg_orders_60m':0},replace(source,pagination_complete=False),4000)
    results.append({'case':'incomplete_order_read','synthetic':True,'result':'pass' if bad['state']=='missing_data' else 'fail',**bad})
    return results


def monitor_failure() -> "list[SimulationRecord]":
    stop: "list[SimulationCheck]" = [{'seconds_after_last_evaluation':n,**watchdog(n,0)} for n in (900,901,960)]
    delivery: "list[SimulationCheck]" = [{'seconds_since_first_failure':n,**watchdog(n,n,0,1+n//300)} for n in (0,300,600,900)]
    return [{'case':'evaluation_stoppage','synthetic':True,'result':'pass' if stop[0]['state']=='ok' and stop[1]['state']=='alert' else 'fail','checks':stop},
            {'case':'persistent_slack_delivery_failure','synthetic':True,'result':'pass' if delivery[-1]['state']=='alert' else 'fail','checks':delivery}]


def source_failure() -> "list[SimulationRecord]":
    row={'orders_3h':20,'matched_orders_3h':19,'buyers_3h':19,'linked_buyers_3h':19,'pageviews_30m':200}
    out: "list[SimulationRecord]" = []
    for minutes in (5,10,20):
        p=Adopted(source_stale_minutes=minutes)
        m=Measurement(p)
        r=m.evaluate(row,SourceHealth(0,ingestion_probe_at=0),minutes*60+1,True,[200]*7)
        out.append({'stale_minutes':minutes,'at_seconds':minutes*60+1,'result':'pass' if r['state']=='alert' else 'fail',**r})
    return out
