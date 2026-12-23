"""Hub Lite Phase 3, milestone 1: `hub_serve`, what "Start Clarriva Hub" runs on the laptop."""
import os
import tempfile
from io import StringIO
from unittest import mock

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase, override_settings

from . import agent
from .network import addresses


class AddressesTest(SimpleTestCase):

    def test_only_addresses_other_devices_could_reach(self):
        with mock.patch('socket.getaddrinfo', return_value=[(2, 1, 6, '', ('192.168.1.20', 0)),
                                                              (2, 1, 6, '', ('127.0.0.1', 0)),
                                                              (2, 1, 6, '', ('169.254.3.4', 0))]), \
                mock.patch('socket.socket', side_effect=OSError):
            self.assertEqual(addresses(), ['192.168.1.20'])

    def test_the_real_network_address_comes_first(self):
        from . import network
        with mock.patch('socket.getaddrinfo', return_value=[(2, 1, 6, '', ('172.30.208.1', 0)),
                                                              (2, 1, 6, '', ('192.168.1.102', 0))]), \
                mock.patch.object(network, '_main_address', return_value='192.168.1.102'):
            self.assertEqual(addresses(), ['192.168.1.102', '172.30.208.1'])


class HubServeTest(TestCase):

    def setUp(self):
        self.addCleanup(agent._auto.update, on=False)

    def run_serve(self, **kwargs):
        out = StringIO()
        with mock.patch('waitress.serve') as serve, \
                mock.patch('apps.hub.agent.threading.Thread') as thread, \
                mock.patch('apps.hub.management.commands.hub_serve.addresses', return_value=['192.168.1.20']), \
                mock.patch('apps.hub.management.commands.hub_serve.wifi_name', return_value='Exam WiFi'), \
                mock.patch('apps.hub.management.commands.hub_serve.firewall_allowed', return_value=False):
            call_command('hub_serve', stdout=out, **kwargs)
        return out.getvalue(), serve, thread

    def test_only_on_a_hub(self):
        with self.assertRaises(CommandError):
            call_command('hub_serve', stdout=StringIO())

    @override_settings(HUB_MODE=True)
    def test_serves_every_device_on_the_wifi_and_says_where(self):
        text, serve, thread = self.run_serve(port=8000)
        self.assertEqual((serve.call_args.kwargs['host'], serve.call_args.kwargs['port']), ('0.0.0.0', 8000))
        self.assertIn('http://192.168.1.20:8000', text)
        self.assertIn('Not paired with a school yet', text)
        self.assertIn('close this window', text)
        self.assertIn('Wi-Fi: Exam WiFi', text)
        self.assertIn('Firewall may block', text)
        thread.return_value.start.assert_called_once()                    # the automatic sync runs too
        self.assertTrue(agent._auto['on'])

    @override_settings(HUB_MODE=True)
    def test_the_stop_file_is_written_and_removed(self):
        folder = tempfile.mkdtemp()
        pid_file = os.path.join(folder, 'hub.pid')
        seen = {}

        def fake_serve(*args, **kwargs):
            with open(pid_file) as fh:
                seen['pid'] = fh.read()
        with mock.patch('waitress.serve', side_effect=fake_serve), mock.patch('apps.hub.agent.threading.Thread'):
            call_command('hub_serve', pid_file=pid_file, stdout=StringIO())
        self.assertEqual(seen['pid'], str(os.getpid()))
        self.assertFalse(os.path.exists(pid_file))

    @override_settings(HUB_MODE=True)
    def test_automatic_sync_can_be_turned_off(self):
        with mock.patch.dict('os.environ', {'HUB_AUTOSYNC': '0'}):
            _, _, thread = self.run_serve()
        thread.return_value.start.assert_not_called()


class NetworkTest(SimpleTestCase):

    def test_the_wifi_name_is_read_from_windows(self):
        from . import network
        done = mock.Mock(returncode=0, stdout='    Name : Wi-Fi\n    State : connected\n    SSID : School Exams\n'
                                              '    BSSID : aa:bb\n')
        with mock.patch.object(network, '_run', return_value=done):
            self.assertEqual(network.wifi_name(), 'School Exams')
        with mock.patch.object(network, '_run', return_value=None):
            self.assertEqual(network.wifi_name(), '')

    def test_whether_the_firewall_rule_is_there(self):
        from . import network
        with mock.patch.object(network, '_run', return_value=mock.Mock(returncode=0)):
            self.assertTrue(network.firewall_allowed())
        with mock.patch.object(network, '_run', return_value=mock.Mock(returncode=1)):
            self.assertFalse(network.firewall_allowed())
        with mock.patch.object(network, '_run', return_value=None):
            self.assertIsNone(network.firewall_allowed())


class RoomSignTest(TestCase):

    def test_only_on_a_hub(self):
        from rest_framework.test import APIClient
        self.assertEqual(APIClient().get('/api/hub/local/addresses/').status_code, 404)

    @override_settings(HUB_MODE=True)
    def test_the_sign_has_the_addresses_wifi_and_firewall(self):
        from rest_framework.test import APIClient
        with mock.patch('apps.hub.network.addresses', return_value=['192.168.1.20']), \
                mock.patch('apps.hub.network.wifi_name', return_value='School Exams'), \
                mock.patch('apps.hub.network.firewall_allowed', return_value=False):
            data = APIClient().get('/api/hub/local/addresses/', SERVER_PORT='8000').data
        self.assertEqual(data, {'addresses': ['http://192.168.1.20:8000'], 'wifi': 'School Exams',
                                'firewall_allowed': False})


class StartClockTest(TestCase):

    def setUp(self):
        self.addCleanup(agent._auto.update, on=False)

    def start(self, check):
        from .models import HubIdentity
        HubIdentity.objects.create(hub_id='00000000-0000-0000-0000-000000000009', cloud_url='http://cloud',
                                   private_key='x', school_id='00000000-0000-0000-0000-000000000008',
                                   school_name='Queens')
        out = StringIO()
        with override_settings(HUB_MODE=True), mock.patch('waitress.serve'), \
                mock.patch('apps.hub.agent.threading.Thread'), mock.patch('apps.hub.agent.check_clock', **check), \
                mock.patch('apps.hub.management.commands.hub_serve.addresses', return_value=[]), \
                mock.patch('apps.hub.management.commands.hub_serve.firewall_allowed', return_value=True):
            call_command('hub_serve', stdout=out)
        return out.getvalue()

    def test_the_clock_is_checked_on_start(self):
        self.assertIn('matches Clarriva', self.start({'return_value': 20}))

    def test_a_clock_far_off_is_said_on_start(self):
        self.assertIn('10 minutes ahead of Clarriva', self.start({'return_value': 600}))

    def test_offline_the_laptop_time_is_shown_to_check(self):
        from .client import CloudError
        self.assertIn('Check it against a phone', self.start({'side_effect': CloudError('offline')}))


@override_settings(HUB_MODE=True, HUB_CLOUD_URL='https://api.clarriva.test')
class PairPageTest(TestCase):
    """Pairing from the hub's own page. Students on the exam Wi-Fi reach the hub too, so only the laptop may pair."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def post(self, data, addr='127.0.0.1'):
        from rest_framework.test import APIClient
        return APIClient().post('/api/hub/local/pair/', data, format='json', REMOTE_ADDR=addr)

    def test_the_page_suggests_the_clarriva_address(self):
        from rest_framework.test import APIClient
        data = APIClient().get('/api/hub/local/pair/').data
        self.assertEqual((data['paired'], data['cloud_url'], data['on_this_laptop']),
                         (False, 'https://api.clarriva.test', True))

    def test_pairing_on_the_laptop(self):
        from types import SimpleNamespace
        with mock.patch('apps.hub.client.pair', return_value=SimpleNamespace(school_name='Queens')) as pair, \
                mock.patch('apps.hub.client.call', return_value={'hub_name': 'Lab laptop'}):
            res = self.post({'code': ' abcde-fgh23 ', 'cloud': 'https://api.clarriva.test/api/'})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data, {'school': 'Queens', 'hub_name': 'Lab laptop'})
        pair.assert_called_once_with('https://api.clarriva.test', 'ABCDE-FGH23')

    def test_the_built_in_address_cannot_be_changed_from_the_page(self):
        from types import SimpleNamespace
        with mock.patch('apps.hub.client.pair', return_value=SimpleNamespace(school_name='Queens')) as pair, \
                mock.patch('apps.hub.client.call', return_value={'hub_name': 'Lab laptop'}):
            self.post({'code': 'ABCDE-FGH23', 'cloud': 'https://elsewhere.example.com'})
        pair.assert_called_once_with('https://api.clarriva.test', 'ABCDE-FGH23')

    def test_nobody_on_the_wifi_can_pair_it(self):
        with mock.patch('apps.hub.client.pair') as pair:
            res = self.post({'code': 'ABCDE-FGH23'}, addr='192.168.1.50')
        self.assertEqual(res.status_code, 403)
        pair.assert_not_called()
        from rest_framework.test import APIClient
        self.assertFalse(APIClient().get('/api/hub/local/pair/', REMOTE_ADDR='192.168.1.50').data['on_this_laptop'])

    def test_a_forwarded_header_does_not_make_it_local(self):
        with mock.patch('apps.hub.client.pair') as pair:
            from rest_framework.test import APIClient
            res = APIClient().post('/api/hub/local/pair/', {'code': 'ABCDE-FGH23'}, format='json',
                                   REMOTE_ADDR='192.168.1.50', HTTP_X_FORWARDED_FOR='127.0.0.1')
        self.assertEqual(res.status_code, 403)
        pair.assert_not_called()

    def test_plain_messages_for_a_missing_code_a_bad_address_or_a_refusal(self):
        from .client import CloudError
        self.assertIn('pairing code', self.post({'code': ''}).data['detail'])
        with self.settings(HUB_CLOUD_URL=''):
            self.assertIn('address', self.post({'code': 'ABCDE-FGH23', 'cloud': 'api.clarriva.test'}).data['detail'])
        with mock.patch('apps.hub.client.pair', side_effect=CloudError('This code has expired.')):
            res = self.post({'code': 'ABCDE-FGH23'})
        self.assertEqual((res.status_code, res.data['detail']), (400, 'This code has expired.'))

    def test_the_start_window_says_where_to_pair(self):
        out = StringIO()
        with mock.patch('waitress.serve'), mock.patch('apps.hub.agent.threading.Thread'), \
                mock.patch('apps.hub.management.commands.hub_serve.addresses', return_value=[]), \
                mock.patch('apps.hub.management.commands.hub_serve.firewall_allowed', return_value=True):
            call_command('hub_serve', stdout=out)
        agent._auto.update(on=False)
        self.assertIn('http://localhost:8000/invigilator/pair/', out.getvalue())
        self.assertIn('(not paired yet)', out.getvalue())
