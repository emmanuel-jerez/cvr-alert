"""Free-text credentials/identifiers versus structured aggregate values."""
import unittest

from investigator.privacy import clean_text, redact, slack_text


class PrivacyTests(unittest.TestCase):
    def test_sensitive_assignments(self):
        for key in ('person_id', 'distinct_id', 'order_id', 'email', 'ip', 'token',
                    'secret', 'api_key', 'client_secret', 'password', 'authorization'):
            for separator in ('=', ': '):
                with self.subTest(key=key, separator=separator):
                    self.assertEqual(clean_text(key + separator + 'demo-person-abc123'), key + '=[redacted]')
        self.assertEqual(clean_text('order_id=1234567'), 'order_id=[redacted]')
        self.assertEqual(clean_text('client_secret: ' + 'a' * 40), 'client_secret=[redacted]')
        self.assertEqual(clean_text('Authorization: Bearer synthetic-value'), 'Authorization=[redacted]')
        self.assertEqual(clean_text('password="two words"; count=5'), 'password=[redacted]; count=5')

    def test_numeric_redaction_is_stricter_only_for_slack_shopify_text(self):
        self.assertEqual(slack_text('Order 1234567 count 123456'), 'Order [redacted] count 123456')
        self.assertEqual(clean_text('Count 1234567 id 1234567890'), 'Count 1234567 id [redacted]')
        self.assertEqual(redact({'tick': 1790123456, 'count': 1234567}),
                         {'tick': 1790123456, 'count': 1234567})
