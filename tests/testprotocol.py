"""Run: python -m unittest discover -s tests -v"""
import tempfile
from pathlib import Path
from unittest.mock import patch
import unittest

from bridge.protocol import parse_serial_line, thingspeak_fields, alert_message
from bridge.runner import Monitor


class ProtocolTests(unittest.TestCase):
    def test_valid_reading(self):
        r = parse_serial_line('DATA,24.0,53.5,750,32,1,0,0,0')
        self.assertIsNotNone(r)
        self.assertEqual(r.temperature_c, 24.0)
        self.assertEqual(r.light, 750)
        self.assertEqual(r.pir_motion, 0)

    def test_ignores_info(self):
        self.assertIsNone(parse_serial_line('INFO,Room304 ready'))

    def test_rejects_missing_field(self):
        self.assertIsNone(parse_serial_line('DATA,24,55,3,4,0,0,0'))

    def test_rejects_invalid_binary_value(self):
        self.assertIsNone(parse_serial_line('DATA,24,55,300,5,8,0,0,0'))

    def test_rejects_out_of_range_analog(self):
        self.assertIsNone(parse_serial_line('DATA,24,55,9999,5,0,0,0,0'))

    def test_dht_error_permits_nan(self):
        r = parse_serial_line('DATA,nan,nan,400,6,0,0,3,0')
        self.assertIsNone(r.temperature_c)
        self.assertIsNone(r.humidity_percent)

    def test_nan_without_fault_is_invalid(self):
        self.assertIsNone(parse_serial_line('DATA,nan,nan,400,6,0,0,0,0'))

    def test_fields_mapping(self):
        r = parse_serial_line('DATA,24,50,800,40,1,1,2,0')
        fields = thingspeak_fields(r)
        self.assertEqual(fields['field1'], 24)
        self.assertEqual(fields['field8'], 0)
        self.assertEqual(len(fields), 8)

    def test_normal_alert_has_no_message(self):
        r = parse_serial_line('DATA,24,50,500,3,0,0,0,0')
        self.assertIsNone(alert_message(r))

    def test_alert_message_mentions_type(self):
        r = parse_serial_line('DATA,24,50,900,3,0,1,2,0')
        self.assertIn('unnecessary classroom lighting', alert_message(r))


    def test_cloud_upload_is_optional_without_a_write_key(self):
        sample = parse_serial_line('DATA,21.3,25.0,4,8,1,1,1,0')
        with tempfile.TemporaryDirectory() as tmp, patch('bridge.runner.post_thingspeak') as send:
            monitor = Monitor(Path(tmp) / 'readings.csv')
            monitor.handle(sample, now=0)
            send.assert_not_called()

    def test_thingspeak_interval_is_clamped_to_16_seconds(self):
        reading = parse_serial_line('DATA,21.3,25.0,4,8,1,1,1,0')
        with tempfile.TemporaryDirectory() as tmp, patch('bridge.runner.post_thingspeak') as send:
            monitor = Monitor(Path(tmp) / 'readings.csv', write_key='fakekey', cloud_interval_s=1)
            monitor.handle(reading, now=0)
            monitor.handle(reading, now=15.999)
            send.assert_called_once_with(reading, 'fakekey')
            monitor.handle(reading, now=16)
            self.assertEqual(send.call_count, 2)

    def test_upload_spacing_is_measured_after_a_slow_failed_attempt(self):
        reading = parse_serial_line('DATA,21.3,25.0,4,8,1,1,1,0')
        with tempfile.TemporaryDirectory() as tmp, \
             patch('bridge.runner.time.monotonic', side_effect=[0, 6, 17.5, 20, 22.5, 23]), \
             patch('bridge.runner.post_thingspeak', side_effect=[TimeoutError('test-key'), None]) as send, \
             patch('bridge.runner.sys.stderr') as error_stream:
            log = Path(tmp) / 'readings.csv'
            monitor = Monitor(log, write_key='test-key')
            for _ in range(4):
                monitor.handle(reading)
            self.assertEqual(send.call_count, 2)
            self.assertEqual(len(log.read_text().splitlines()), 5)
            self.assertNotIn('test-key', str(error_stream.write.call_args_list))

    def test_offline_log(self):
        r = parse_serial_line('DATA,24,50,900,3,0,1,2,0')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'logs' / 'data.csv'
            monitor = Monitor(path)
            monitor.handle(r, offline=True)
            self.assertEqual(len(path.read_text().splitlines()), 2)
            self.assertIn('timestamp_utc', path.read_text())


if __name__ == '__main__':
    unittest.main()
