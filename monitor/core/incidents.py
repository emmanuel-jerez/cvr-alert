from .state import Stateful
from .checkpoint_types import (
    Detector as Detector,
    Direction as Direction,
    IncidentValue as IncidentValue,
    Action as Action,
    LifecycleEvent as LifecycleEvent,
    IncidentItem as IncidentItem,
)
"""Offline incident lifecycle. Records intended notifications; never sends them."""
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .checkpoint_types import Breach as Breach, Result

from ..routing import PRODUCTION_CHANNEL

GAP = 6*3600


def _breach_record(value: "Result", tick: int, detector: Detector) -> "Breach":
    # Copy the full result, including extra keys, before overwriting breach metadata.
    return {**value, 'time': tick, 'detector': detector}


class Incidents(Stateful):
    # Replay describes production; runtime supplies its resolved channel.
    def __init__(self, mode: str, channel: str=PRODUCTION_CHANNEL) -> None:
        self.mode: str = mode
        self.channel: str = channel
        self.items: list[IncidentItem] = []
        self.events: list[LifecycleEvent] = []
        self.last_traffic: tuple[int, IncidentValue, datetime | None] | None = None

    def _new(self, detector: Detector, tick: int, value: IncidentValue,
             direction: Direction | None=None) -> IncidentItem:
        item: IncidentItem
        if detector=='monitor_read':
            item={'id': f'{self.mode}-{len(self.items)+1:03d}', 'mode': self.mode,
                  'detector': detector, 'detectors': [detector], 'direction': direction,
                  'start': tick, 'last_breach': tick, 'severity': None,
                  'state': 'open', 'channel': self.channel, 'breaches': [], 'lifecycle': []}
        else:
            item={'id': f'{self.mode}-{len(self.items)+1:03d}', 'mode': self.mode,
                  'detector': detector, 'detectors': [detector], 'direction': direction,
                  'start': tick, 'last_breach': tick, 'severity': value.get('severity') or 'P2',
                  'state': 'open', 'channel': self.channel, 'breaches': [], 'lifecycle': []}
        self.items.append(item)
        self._action(item, 'initial', tick, detector, value)
        return item

    def _action(self, item: IncidentItem, action: Action, tick: int,
                detector: Detector, value: IncidentValue) -> None:
        entry: LifecycleEvent = {'time': tick, 'detector': detector, 'action': action,
                     'severity': None if detector=='monitor_read' else value.get('severity') or item['severity'],
                     'state': value['state'], 'values': value, 'incident_id': item['id']}
        item['lifecycle'].append(entry)
        self.events.append(entry)

    def _breach(self, item: IncidentItem, detector: Detector, tick: int, value: IncidentValue) -> None:
        if detector not in item['detectors']:
            item['detectors'].append(detector)
            self._action(item, 'attach', tick, detector, value)
        if item['detector']!='monitor_read' and value.get('severity') == 'P1' and item['severity'] != 'P1':
            item['severity'] = 'P1'
            self._action(item, 'escalation', tick, detector, value)
        previous = next((b for b in reversed(item['breaches']) if b['detector']==detector), None)
        # Adopted notification change criterion: changed reason/direction, or |z| worsens by >=1.
        if previous and (previous.get('reasons') != value.get('reasons')
                         or previous.get('direction') != value.get('direction')
                         or abs(value.get('z', 0))-abs(previous.get('z', 0)) >= 1):
            self._action(item, 'thread_update', tick, detector, value)
        item['last_breach'] = tick
        item['breaches'].append(_breach_record(value, tick, detector))

    def _recover(self, item: IncidentItem, tick: int, detector: Detector, value: IncidentValue) -> None:
        item['state'] = 'recovered'
        item['recovered'] = tick
        self._action(item, 'recovery', tick, detector, value)

    def evaluate(self, detector: Detector, tick: int, value: IncidentValue,
                 local: datetime | None=None) -> IncidentItem | None:
        state = value['state']
        if detector == 'traffic':
            previous = self.last_traffic
            self.last_traffic = (tick, value, local)
            if state == 'alert':
                opened = [x for x in self.items if x['state']=='open' and 'cvr' in x['detectors']]
                if opened:
                    item = max(opened, key=lambda x:x.get('last_cvr_breach', x['last_breach']))
                    self._breach(item, detector, tick, value)
                    return item
                consecutive = (previous is not None and tick-previous[0]==3600
                               and previous[1]['state']=='alert' and previous[1].get('direction')=='collapse'
                               and local is not None and previous[2] is not None
                               and 6 <= (local.hour-1)%24 <= 21 and 6 <= (previous[2].hour-1)%24 <= 21)
                if value.get('direction')=='collapse' and consecutive:
                    candidates = [x for x in self.items if x['state']=='open' and x['detector']=='traffic'
                                  and tick-x['last_breach']<=GAP]
                    item = candidates[-1] if candidates else self._new(detector,tick,value,'collapse')
                    self._breach(item, detector,tick,value)
                    return item
            elif state=='ok':
                for item in self.items:
                    if item['state']=='open' and item['detectors']==['traffic'] and tick-item['last_breach']>=GAP:
                        self._recover(item,tick,detector,value)
            return None
        if detector == 'cvr':
            if state=='alert':
                if 'direction' not in value:
                    raise KeyError('direction')
                direction = value['direction']
                candidates = [x for x in self.items if x['state']=='open' and 'cvr' in x['detectors']
                              and x['direction']==direction and tick-x['last_cvr_breach']<=GAP]  # pyright: ignore[reportTypedDictNotRequiredAccess]  missing last_cvr_breach keeps its native KeyError (or TypeError on a non-dict) here
                if not candidates:
                    candidates = [x for x in self.items if x['state']=='open' and x['detectors']==['traffic']
                                  and tick-x['last_breach']<=GAP]
                item = candidates[-1] if candidates else self._new(detector,tick,value,direction)
                item['direction'] = direction
                item['last_cvr_breach'] = tick
                self._breach(item,detector,tick,value)
                return item
            # Held/missing/insufficient checks never establish recovery.
            if state in ('ok','watch'):
                for item in self.items:
                    if item['state']=='open' and 'cvr' in item['detectors'] and tick-item['last_cvr_breach']>=GAP:  # pyright: ignore[reportTypedDictNotRequiredAccess]  missing last_cvr_breach keeps its native KeyError (or TypeError on a non-dict) here
                        self._recover(item,tick,detector,value)
            return None
        opened = [x for x in self.items if x['state']=='open' and x['detector']==detector]
        if state=='alert':
            item = opened[-1] if opened else self._new(detector,tick,value)
            self._breach(item,detector,tick,value)
            return item
        if state=='ok':
            for item in opened:
                self._recover(item,tick,detector,value)
        return None
