"""Scripted-plan seam: optional windows keep bytes and first-failure order."""
from hashlib import sha256
import json
import unittest
from unittest.mock import patch

from investigator.harness import scripted_steps
from investigator.packet import build


class InvestigatorKeyGuardsParityTests(unittest.TestCase):
    def test_scripted_plan_bytes_for_every_detector_branch(self) -> None:
        hashes = {
            'sep22-meta-surge': '0a50ae2e0a96f5303a819a068ac693fb98bc02a9807258fbe854f18615be2365',
            'sep10-11-diversion': '7144717b8303fd8773739545e005b1debdf7325d46d7cbc14f66830468394ed4',
            'sep15-invalid-order-ids': '34494ea39aaa819ffd3b0c6a2a5c96a002bf61290282ed8d4010442d97d0bbe7',
        }
        for case, expected in hashes.items():
            with self.subTest(case=case):
                packet = build(case)
                before = json.dumps(packet, ensure_ascii=False)
                output = json.dumps(scripted_steps(packet), ensure_ascii=False)
                self.assertEqual(sha256(output.encode()).hexdigest(), expected)
                self.assertEqual(json.dumps(packet, ensure_ascii=False), before)

    def test_missing_windows_keep_exact_errors_and_default_fails_first(self) -> None:
        for case, key in (('sep22-meta-surge', 'monitor'), ('sep10-11-diversion', 'series')):
            packet = build(case)
            if key == 'monitor':
                del packet['windows']['monitor']
            else:
                del packet['windows']['series']
            with self.subTest(case=case), self.assertRaises(KeyError) as caught:
                _ = scripted_steps(packet)
            self.assertIs(type(caught.exception), KeyError)
            self.assertEqual(str(caught.exception), repr(key))
            with patch.dict(packet, windows={}), self.assertRaises(KeyError) as first:
                _ = scripted_steps(packet)
            self.assertIs(type(first.exception), KeyError)
            self.assertEqual(str(first.exception), "'default'")

    def test_absent_unused_windows_do_not_fail(self) -> None:
        for case in ('sep22-meta-surge', 'sep10-11-diversion', 'sep15-invalid-order-ids'):
            packet = build(case)
            expected = scripted_steps(packet)
            if case != 'sep10-11-diversion':
                del packet['windows']['series']
            if case != 'sep22-meta-surge':
                del packet['windows']['monitor']
            self.assertEqual(scripted_steps(packet), expected)

    def test_present_malformed_window_values_are_forwarded_unchanged(self) -> None:
        samples: tuple[tuple[str, str, object, str], ...] = (
            ('sep22-meta-surge', 'monitor', None, 'c8f6ece9f6c4263bc212b01007d1c32961361ddf40a5031bfc835e6d8f483bd6'),
            ('sep22-meta-surge', 'monitor', [], 'a613fa5639fba72e312f70b532f422cd9537612d15feed24494ddb4d43768924'),
            ('sep22-meta-surge', 'monitor', '', '048ccb399f9ba5926810b6ebc7c3a604b2ab9669fdc9212622752cc48f415858'),
            ('sep10-11-diversion', 'series', None, '76c68b055d94f6604bb00e9333d1a04ea5a638e8e6bcfafe01e4b06c9d1543be'),
            ('sep10-11-diversion', 'series', {}, '8bd86a34303d7e1cfd7b55c3f01b8629321ebdbe14fcaab3a3dbc63bf61f5025'),
            ('sep10-11-diversion', 'series', {'end': 'only-end'}, 'fcb36c39a3d036612df44844fe3c10f632c52450a00c39def7f3154427f700d1'),
        )
        for case, key, value, expected in samples:
            with self.subTest(case=case, value=value):
                packet = build(case)
                with patch.dict(packet['windows'], {key: value}):
                    output = json.dumps(scripted_steps(packet), ensure_ascii=False)
                self.assertEqual(sha256(output.encode()).hexdigest(), expected)
