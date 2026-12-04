"""State codec and legacy checkpoint parity captured before moving Adopted.

Seams: encode/decode wire bytes, parameter reports and checkpoint restoration.
"""
import hashlib
import unittest
from typing import TYPE_CHECKING

from golden_support import checkpoint_value, golden_json, object_value
from monitor.core.detectors import Adopted, Measurement
from monitor.core.state import decode, dumps, encode
from monitor.decode import loads

if TYPE_CHECKING:
    from monitor.narrowing import JSON


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class AdoptedParityTests(unittest.TestCase):
    def test_wire_bytes_numeric_types_and_reports_for_each_capture_mode(self) -> None:
        cases: tuple[tuple[Adopted, str, str], ...] = (
            (Adopted(),
             '{"$adopted":{"linkage_min":0.7,"linkage_buyers":10,"source_stale_minutes":10,'
             + '"latency_min_deliveries":5,"pageview_expected_min":200,"capture_p1_orders":20,'
             + '"recovery_ticks":3,"delivery_failure_minutes":15,"delivery_failure_attempts":3,'
             + '"capture_rule":"wilson_upper","capture_confidence":0.9,"capture_floor":0.75}}',
             '87642d35119278644e6fd7e20ee81ca9e9fd6e107d7c26389c99e00de567748c'),
            (Adopted(linkage_min=1, linkage_buyers=12, capture_rule='ratio',
                     capture_confidence=.95, capture_floor=.7),
             '{"$adopted":{"linkage_min":1,"linkage_buyers":12,"source_stale_minutes":10,'
             + '"latency_min_deliveries":5,"pageview_expected_min":200,"capture_p1_orders":20,'
             + '"recovery_ticks":3,"delivery_failure_minutes":15,"delivery_failure_attempts":3,'
             + '"capture_rule":"ratio","capture_confidence":0.95,"capture_floor":0.7}}',
             'c460dabf3ba082349876f4d6968c478b67da265689c45b0e436254079a8da55d'),
            (Adopted(capture_rule='wilson_lower', capture_confidence=.99, capture_floor=.8),
             '{"$adopted":{"linkage_min":0.7,"linkage_buyers":10,"source_stale_minutes":10,'
             + '"latency_min_deliveries":5,"pageview_expected_min":200,"capture_p1_orders":20,'
             + '"recovery_ticks":3,"delivery_failure_minutes":15,"delivery_failure_attempts":3,'
             + '"capture_rule":"wilson_lower","capture_confidence":0.99,"capture_floor":0.8}}',
             '54fcd48b4cf08b819527efe271a9fc5f6cef8ac475beaef089cf70b902b2e617'),
        )
        for parameters, wire, report_digest in cases:
            with self.subTest(rule=parameters.capture_rule):
                self.assertEqual(dumps(encode(parameters)), wire)
                restored = decode(loads(wire))
                self.assertIs(type(restored), Adopted)
                if not isinstance(restored, Adopted):
                    self.fail('adopted tag must restore the public Adopted class')
                self.assertEqual(restored, parameters)
                self.assertEqual(dumps(encode(restored)), wire)
                self.assertEqual(digest(dumps(restored.report())), report_digest)
                nested = {'parameters': parameters, 'history': [parameters, (parameters,)]}
                nested_wire = '{"parameters":' + wire + ',"history":[' + wire + ',{"$tuple":[' + wire + ']}]}'
                self.assertEqual(dumps(encode(nested)), nested_wire)
                self.assertEqual(dumps(encode(decode(loads(nested_wire)))), nested_wire)

    def test_malformed_tags_keep_native_exception_messages_and_failure_order(self) -> None:
        cases: tuple[tuple[object, type[Exception], str], ...] = (
            (None, TypeError,
             'monitor.core.detectors.Adopted() argument after ** must be a mapping, not NoneType'),
            ([], TypeError,
             'monitor.core.detectors.Adopted() argument after ** must be a mapping, not list'),
            ({1: 2}, TypeError, 'keywords must be strings'),
            ({'nope': 1}, TypeError, "Adopted.__init__() got an unexpected keyword argument 'nope'"),
            ({'capture_rule': 'bad', 'capture_confidence': None}, ValueError, 'unknown capture rule'),
            ({'capture_rule': None}, ValueError, 'unknown capture rule'),
            ({'capture_confidence': None}, TypeError,
             "'<' not supported between instances of 'float' and 'NoneType'"),
            ({'capture_confidence': .5, 'capture_floor': None}, ValueError,
             'one-sided confidence must be between .5 and 1'),
            ({'capture_confidence': 1}, ValueError, 'one-sided confidence must be between .5 and 1'),
            ({'capture_confidence': True}, ValueError, 'one-sided confidence must be between .5 and 1'),
            ({'capture_floor': None}, TypeError,
             "'<' not supported between instances of 'int' and 'NoneType'"),
            ({'capture_floor': 0}, ValueError, 'capture floor must be between 0 and 1'),
            ({'capture_floor': True}, ValueError, 'capture floor must be between 0 and 1'),
        )
        for tag, error_class, message in cases:
            with self.subTest(tag=tag):
                with self.assertRaises(error_class) as caught:
                    _ = decode({'$adopted': tag})
                self.assertIs(type(caught.exception), error_class)
                self.assertEqual(str(caught.exception), message)
                self.assertEqual(caught.exception.args, (message,))

    def test_legacy_checkpoint_bytes_and_restoration_keep_prechange_results(self) -> None:
        cases = (
            ('4c613e5-parent',
             'f209f96ca65f922e7cf7b65e1f806bf52e68c564cbd964a1f9e9e146255f2b85',
             '888e3f40db2e5a040d62c4b0c6cd4b3f46a4e2c882ad1b95eb1b1ffb0db8abdc'),
            ('cd488be-parent',
             '2aa3246385cf777593816c491b6c2dc97f857f7735bbca63e4ec7e7f0ac4ca15',
             '2aa3246385cf777593816c491b6c2dc97f857f7735bbca63e4ec7e7f0ac4ca15'),
        )
        for ref, raw_digest, restored_digest in cases:
            with self.subTest(ref=ref):
                fixture = object_value(golden_json('legacy-' + ref + '.json'))
                row = checkpoint_value(fixture['checkpoint'])
                raw: "JSON" = loads(row['state'])
                self.assertEqual(digest(row['state']), raw_digest)
                self.assertEqual(digest(dumps(encode(decode(raw)))), restored_digest)
                state = object_value(raw)
                measurement = Measurement.from_state(state['measurement'])
                self.assertIs(type(measurement.parameters), Adopted)
                self.assertEqual(measurement.parameters, Adopted())


if __name__ == '__main__':
    _ = unittest.main()
