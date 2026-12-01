"""Focused regression checks for low-latency dashboard (no hardware/network)."""
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch, MagicMock
from datetime import datetime, timedelta, timezone
from threading import Event

from dashboard import app as dashboard


class FastCloudTests(unittest.TestCase):
    def setUp(self):
        for cache in (dashboard._cloud_cache, dashboard._cloud_recent_cache):
            cache_patch = patch.dict(cache, {'data': None})
            cache_patch.start()
            self.addCleanup(cache_patch.stop)
        env = patch.dict('os.environ', {'DASHBOARD_DATA_SOURCE': 'cloud',
                                       'THINGSPEAK_CHANNEL_ID': '123456',
                                       'THINGSPEAK_READ_KEY': 'test-read-key',
                                       'DASHBOARD_REQUIRE_AUTH': 'false',
                                       'DASHBOARD_ACCESS_USERNAME': '',
                                       'DASHBOARD_ACCESS_PASSWORD': ''})
        env.start()
        self.addCleanup(env.stop)
        self.client = dashboard.app.test_client()

    def _reply(self, *timestamps):
        reply = MagicMock()
        reply.json.return_value = {
            'channel': {'name': 'Room 304'},
            'feeds': [{'created_at': timestamp,
                       'field1': '21.7', 'field2': '32', 'field3': '635',
                       'field4': '2', 'field5': '1', 'field6': '0',
                       'field7': '0', 'field8': '1'} for timestamp in timestamps]
        }
        return reply

    def test_recent_overview_uses_the_uncached_thingspeak_feed_and_original_time(self):
        timestamp = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
        with patch('requests.get', return_value=self._reply(timestamp)) as fetch:
            response = self.client.get('/api/live?recent=1')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json['latest']['pir_motion'], 1)
            self.assertEqual(response.json['latest']['timestamp_utc'], timestamp)
            self.assertEqual(response.json['cloud']['latest_timestamp_utc'], timestamp)
            self.assertEqual(response.json['source'], 'cloud')
            self.assertEqual(fetch.call_args.kwargs['params']['results'], 100)
            self.assertEqual(response.headers['Cache-Control'], 'no-store')

    def test_archive_preserves_history_depth_without_overwriting_current_readings(self):
        now = datetime.now(timezone.utc)
        times = [(now - timedelta(seconds=18 * i)).isoformat() for i in range(807, -1, -1)]
        recent_reply = self._reply(*times[-100:])
        archive_reply = self._reply(*times[:800])
        with patch('requests.get', side_effect=[recent_reply, archive_reply]) as fetch:
            for path, limit in [('/api/live?recent=1', 160), ('/api/live', 800)]:
                payload = self.client.get(path).get_json()
                self.assertEqual([r['timestamp_utc'] for r in payload['history']], times[-limit:])
                self.assertEqual(payload['latest']['timestamp_utc'], times[-1])
            exported = self.client.get('/api/export.csv')
            self.assertEqual(exported.status_code, 200)
            self.assertIn(times[-1].encode(), exported.data)
            self.assertEqual(len(exported.data.splitlines()), 801)
            self.assertEqual([call.kwargs['params']['results'] for call in fetch.call_args_list], [100, 800])

    def test_three_second_cache_is_shared_and_manual_refresh_cannot_bypass_it(self):
        with patch('requests.get', return_value=self._reply()) as fetch, \
             patch.object(dashboard.time, 'monotonic', return_value=50) as clock:
            self.client.get('/api/live?recent=1')
            clock.return_value = 52.999
            self.client.get('/api/cloud?refresh=1')
            self.client.get('/api/live')
            fetch.assert_called_once()
            clock.return_value = 53
            self.client.get('/api/live?recent=1')
            self.assertEqual(fetch.call_count, 2)

    def test_concurrent_requests_share_one_upstream_read(self):
        started, release, duplicate = Event(), Event(), Event()
        reply = self._reply()

        def upstream(*args, **kwargs):
            if started.is_set():
                duplicate.set()
            started.set()
            if not release.wait(2):
                raise TimeoutError('test did not release upstream')
            return reply

        with patch('requests.get', side_effect=upstream) as fetch, ThreadPoolExecutor(2) as pool:
            first = pool.submit(dashboard.cloud_feed, recent=True)
            try:
                self.assertTrue(started.wait(2))
                second = pool.submit(dashboard.cloud_feed, recent=True)
                self.assertFalse(duplicate.wait(0.1))
            finally:
                release.set()
            self.assertTrue(first.result()['available'])
            self.assertTrue(second.result()['available'])
            fetch.assert_called_once()

    def test_failed_upstream_read_is_cached_and_never_marked_current(self):
        with patch('requests.get', side_effect=[TimeoutError(), self._reply()]) as fetch, \
             patch.object(dashboard.time, 'monotonic', return_value=50) as clock:
            first = self.client.get('/api/live?recent=1').get_json()
            self.assertFalse(first['connected'])
            self.assertFalse(first['cloud']['available'])
            self.assertIsNone(first['latest'])
            clock.return_value = 59.999
            self.client.get('/api/cloud?refresh=1')
            fetch.assert_called_once()
            clock.return_value = 60
            self.assertTrue(self.client.get('/api/cloud').get_json()['available'])

    def test_cache_retains_original_timestamp_and_uses_server_age_at_boundary(self):
        timestamp = datetime.now(timezone.utc).isoformat()
        with patch('requests.get', return_value=self._reply(timestamp)) as fetch, \
             patch.object(dashboard, 'age_seconds', side_effect=[29.9, 30, None]):
            recent, stale, invalid = [self.client.get('/api/live?recent=1').get_json() for _ in range(3)]
            self.assertTrue(recent['connected'])
            self.assertFalse(stale['connected'])
            self.assertFalse(invalid['connected'])
            self.assertEqual(stale['freshness_window_seconds'], 30)
            self.assertEqual(stale['latest']['timestamp_utc'], timestamp)
            fetch.assert_called_once()

    def test_pir_and_private_account_features_still_in_html(self):
        with patch.dict('os.environ', {'DASHBOARD_REQUIRE_AUTH':'false',
                                        'DASHBOARD_ACCESS_USERNAME':'',
                                        'DASHBOARD_ACCESS_PASSWORD':''}):
            page = dashboard.app.test_client().get('/').get_data(as_text=True)
            self.assertIn('PIR motion, D7', page)
            self.assertNotIn('PIR, D7 (not installed)', page)
            self.assertIn('userMenuButton', page)
            self.assertIn('/api/live?recent=1', page)
            self.assertIn("CONFIG.fullUrl", page)


if __name__ == '__main__':
    unittest.main()
