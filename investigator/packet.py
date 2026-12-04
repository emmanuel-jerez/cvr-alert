"""Delivered runtime intents and replay packets share the monitor's formatter."""
import csv
import json
from collections.abc import Callable
from operator import call, getitem, methodcaller
from datetime import datetime, timedelta
from pathlib import Path
from typing import NotRequired, TypedDict, TypeGuard
from monitor.formatting import format_message, FormattingIntent, FormattingContext
from monitor.decode import loads
from .privacy import redact, clean_text
from monitor.core.timegrid import PT, UTC, cohort_bounds

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = Path(__file__).resolve().parent

# Only unchecked JSON uses these native operations; no shape is inferred.
_item: Callable[..., object] = getitem
_method: Callable[..., Callable[[object], object]] = methodcaller
_attribute: Callable[..., object] = getattr
_call: Callable[..., object] = call


def _get(value: object, *args: object) -> object:
    return _method('get', *args)(value)


class Window(TypedDict):
    start: str
    end: str


class Windows(TypedDict):
    default: Window
    previous: NotRequired[Window]
    capture_linkage: NotRequired[Window]
    pageviews: NotRequired[Window]
    ingestion: NotRequired[Window]
    series: NotRequired[Window]
    monitor: NotRequired[Window]


# Keep the existing public runtime TypedDict names.
# Their fields are shared with the formatter, rather than redeclared here.
class IntentContext(FormattingContext):
    pass


class Intent(FormattingIntent):
    pass


class Packet(TypedDict):
    detector: str
    action: str
    severity: str
    time: str
    incident_id: str
    mode: str
    alert_text: str
    values: dict[str, object]
    context: dict[str, object]
    windows: Windows
    limitations: list[str]
    case: NotRequired[str]
    replay_source: NotRequired[str]
    preflight_evidence: NotRequired[list[dict[str, object]]]


class LifecycleConfig(TypedDict):
    replay_file: str
    fallback_replay_file: NotRequired[str]


def live(entry: "Intent") -> Packet:
    """Use the delivered intent, never replay files or reconstructed fixture facts."""
    detector = entry['detector']
    at = datetime.fromtimestamp(entry['time'], PT)
    end = at.astimezone(UTC)

    def window(start: datetime, stop: datetime) -> Window:
        return {'start': start.astimezone(PT).isoformat(), 'end': stop.astimezone(PT).isoformat()}

    if detector == 'cvr':
        windows: Windows = {'default': window(*cohort_bounds(at))}
    elif detector == 'traffic':
        # Match the Pacific wall-clock arithmetic in monitor.formatting.
        hour = at.replace(minute=0, second=0, microsecond=0)
        previous_at = entry.get('context', {}).get('traffic_previous', {}).get('time')  # pyright: ignore[reportOptionalMemberAccess]  traffic_previous may be None; the native error is the contract
        previous_hour = (datetime.fromtimestamp(previous_at, PT).replace(minute=0, second=0, microsecond=0)
                         if previous_at is not None else hour - timedelta(hours=1))
        windows = {'default': window(hour - timedelta(hours=1), hour),
                   'previous': window(previous_hour - timedelta(hours=1), previous_hour)}
    elif detector == 'order_outage':
        windows = {'default': window(end - timedelta(hours=1), end)}
    elif detector == 'measurement':
        windows = {'default': window(end - timedelta(hours=3), end),
                   'capture_linkage': window(end - timedelta(hours=3), end),
                   'pageviews': window(end - timedelta(minutes=30), end),
                   'ingestion': window(end - timedelta(minutes=15), end)}
    else:
        raise ValueError('unsupported investigator detector')
    return _checked_packet(redact(dict(detector=detector, action=entry['action'], severity=entry['severity'],  # pyright: ignore[reportTypedDictNotRequiredAccess]  missing action or severity keeps its native KeyError (or TypeError on a non-dict) here
                       time=at.isoformat(), incident_id=entry['incident_id'], mode=entry['mode'],  # pyright: ignore[reportTypedDictNotRequiredAccess]  missing incident_id or mode keeps its native KeyError (or TypeError on a non-dict) here
                       alert_text=clean_text(format_message(entry)), values=entry['values'],
                       context=entry.get('context', {}), windows=windows,
                       limitations=[
                           'First-view breakdowns use live Shopify orders when the read succeeds and covers the requested cutoff on the alert day or the preceding day within three hours after midnight, falling back to the six-hour warehouse order view; each result states buyer_source. Midnight-ending live breakdowns omit orders created in the final second of the day. Warehouse buyers can be incomplete for the last six hours; missing buyers are not zero sales.',
                           'First-view breakdowns require a single Pacific day; cross-midnight measurement/outage windows cannot use that tool unchanged.',
                           'The packet is the delivered initial alert; later recovery or attachments are not represented.',
                           'Slack marketing context requires bot membership in cro-test. Vercel and GitLab remain not_recorded; production monitor rows come from live check history; offline cases use reconstructed monitor history or a production run_log export. Meta Ads, Klaviyo and GTM are not connected.',
                       ])))


def _is_object(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _is_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def _is_string_dict(value: object) -> TypeGuard[dict[str, object]]:
    return _is_dict(value) and all(isinstance(key, str) for key in value)


def _packet_problem(value: object) -> str | None:
    """Check only the declared shape; retain extra fields and arbitrary dict values."""
    if not _is_string_dict(value):
        return 'packet'
    for field in ('detector', 'action', 'severity', 'time', 'incident_id', 'mode', 'alert_text'):
        if not isinstance(value.get(field), str):
            return field
    for field in ('values', 'context'):
        if not _is_string_dict(value.get(field)):
            return field
    windows = value.get('windows')
    if not _is_string_dict(windows):
        return 'windows'
    for field in ('default', 'previous', 'capture_linkage', 'pageviews', 'ingestion', 'series', 'monitor'):
        if field != 'default' and field not in windows:
            continue
        window = windows.get(field)
        if not _is_string_dict(window):
            return 'windows.' + field
        for bound in ('start', 'end'):
            if not isinstance(window.get(bound), str):
                return 'windows.' + field + '.' + bound
    limitations = value.get('limitations')
    if not _is_list(limitations) or not all(isinstance(item, str) for item in limitations):
        return 'limitations'
    for field in ('case', 'replay_source'):
        if field in value and not isinstance(value[field], str):
            return field
    if 'preflight_evidence' in value:
        evidence = value['preflight_evidence']
        if not _is_list(evidence) or not all(_is_string_dict(item) for item in evidence):
            return 'preflight_evidence'
    return None


def is_packet(value: object) -> TypeGuard[Packet]:
    return _packet_problem(value) is None


def _checked_packet(value: object) -> Packet:
    if is_packet(value):
        return value
    raise ValueError('malformed investigator packet: ' + str(_packet_problem(value)))


def _validate_cases(data: object) -> None:
    if not _is_object(data):
        return
    for case_name, config in data.items():
        if not _is_object(config):
            continue
        if 'expect' in config and config['expect'] != 'fail':
            raise ValueError(f"cases.json case {case_name!r}: expect must be 'fail' when present; got {config['expect']!r}")
        rubric: object = config.get('rubric')
        if not _is_object(rubric):
            continue
        must_call: object = rubric.get('must_call')
        if not _is_list(must_call):
            continue
        for entry in must_call:
            requirements = entry if _is_list(entry) else [entry]
            for requirement in requirements:
                if _is_object(requirement) and 'args' in requirement:
                    args: object = requirement['args']
                    if not _is_object(args):
                        raise ValueError(
                            f'cases.json case {case_name!r}: must_call requirement '
                            + f'{json.dumps(requirement, ensure_ascii=False)} has args of type '
                            + f'{type(args).__name__}; args must be a JSON object')


def _checked_cases[T](data: T) -> T:
    _validate_cases(data)
    return data


def cases() -> object:
    return _checked_cases(loads((PACKAGE / 'cases.json').read_text()))


def tsv(path: str | Path) -> list[dict[str, str]]:
    with (ROOT / path).open() as stream:
        return list(csv.DictReader(stream, delimiter='\t'))


def lifecycle(config: LifecycleConfig) -> tuple[list[dict[str, str]], str]:
    # The primary strict lifecycle is absent from this repository. The saved
    # bootstrap-off run has identical measurement/traffic rows for these cases.
    path = config['replay_file']
    if not (ROOT / path).exists():
        if 'fallback_replay_file' not in config:
            raise FileNotFoundError(f"replay file {path} does not exist and the case has no fallback_replay_file")
        path = config['fallback_replay_file']
    return tsv(path), path


def aggregate(kind: str, time: str) -> dict[str, int | float]:
    at = datetime.fromisoformat(time)
    path = f'replay/data/{kind}-{at.date()}-delay0.tsv'
    row = next(r for r in tsv(path) if int(r['tick']) == int(at.timestamp()))
    return {k: float(v) if k.endswith('_lag_seconds') else int(v) for k, v in row.items()}


def build(case_name: str) -> Packet:
    config = _item(cases(), case_name)
    if _is_object(config) and 'intent_file' in config:
        path = config['intent_file']
        if not isinstance(path, str):
            raise ValueError('intent_file must name an existing regular file inside the repository using a relative path')
        relative = Path(path)
        if (relative.is_absolute() or not (ROOT / relative).resolve().is_relative_to(ROOT.resolve())
                or not (ROOT / relative).is_file()):
            raise ValueError('intent_file must name an existing regular file inside the repository using a relative path')
        # Stored JSON remains unchecked, just as the runtime payload does. live()
        # owns its native failures and the checked packet retains extension keys.
        packet = _checked_packet(_call(live, loads((ROOT / relative).read_text())))
        packet['case'] = case_name
        limitations = config.get('limitations', [])
        if not _is_list(limitations) or not all(isinstance(item, str) for item in limitations):
            raise ValueError('malformed investigator packet: limitations')
        return _checked_packet({**packet, 'limitations': [*packet['limitations'], *limitations]})
    rows, source = lifecycle(config)  # pyright: ignore[reportArgumentType]  unchecked cases.json lifecycle config value; lifecycle keeps its native failure
    row = next(r for r in rows if all(r[k] == _item(config, k) for k in ('time', 'detector', 'action', 'incident_id')))
    tick = int(datetime.fromisoformat(row['time']).timestamp())
    values = loads(row['values_json'])
    context: dict[str, object] = {'health': aggregate('health', row['time']), 'diagnostics': _get(values, 'diagnostics', {})}
    if row['detector'] == 'cvr':
        attach = next(r for r in rows if r['incident_id'] == row['incident_id'] and
                      r['time'] == row['time'] and r['action'] == 'attach' and r['detector'] == 'traffic')
        context['traffic'] = loads(attach['values_json'])
        checks = tsv(_item(config, 'checks_file'))  # pyright: ignore[reportArgumentType]  unchecked cases.json checks_file value; tsv keeps its native failure
        measurement = next(r for r in tsv('replay/output/strict-checks.tsv')
                           if r['time'] == row['time'] and r['detector'] == 'measurement')
        context['measurement'] = loads(measurement['values_json'])
        full = next(r for r in checks if r['time'] == row['time'] and r['detector'] == 'cvr')
        _ = _call(_attribute(values, 'update'), loads(full['values_json']))
    elif row['detector'] == 'traffic':
        previous = next(r for r in tsv(_item(config, 'checks_file')) if r['detector'] == 'traffic' and  # pyright: ignore[reportArgumentType]  unchecked cases.json checks_file value; tsv keeps its native failure
                        int(datetime.fromisoformat(r['time']).timestamp()) == tick - 3600)
        context['traffic_previous'] = {**loads(previous['values_json']), 'time': tick - 3600}  # pyright: ignore[reportGeneralTypeIssues]  unchecked replay traffic values_json value; dict unpacking keeps its native failure
    entry = dict(detector=row['detector'], action=row['action'], severity=row['severity'],
                 time=tick, values=values, context=context, mode=_item(config, 'mode'))
    prior = [r for r in rows if r['incident_id'] == row['incident_id'] and r['time'] < row['time']]
    if prior:
        entry['incident_start'] = int(datetime.fromisoformat(prior[0]['time']).timestamp())
        entry['previous'] = loads(prior[-1]['values_json'])
    # Clean formatted alert text as defence in depth.
    alert = clean_text(format_message(entry))  # pyright: ignore[reportArgumentType]  unchecked replay values_json and cases.json mode value; format_message keeps its native failure
    return _checked_packet(redact(dict(case=case_name, detector=row['detector'], action=row['action'],
                       severity=row['severity'], time=row['time'], incident_id=row['incident_id'],
                       alert_text=alert, values=values, context=context, windows=_item(config, 'windows'),
                       replay_source=source, mode=_item(config, 'mode'),
                       limitations=_get(config, 'limitations', []))))
