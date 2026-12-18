"""Hub Lite Phase 3, milestone 1: `hub_serve`, what "Start Clarriva Hub" runs on the laptop."""
import os
import tempfile
from io import StringIO
from unittest import mock

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase, override_settings

from . import agent
from .management.commands.hub_serve import addresses


class AddressesTest(SimpleTestCase):

    def test_only_addresses_other_devices_could_reach(self):
        with mock.patch('socket.getaddrinfo', return_value=[(2, 1, 6, '', ('192.168.1.20', 0)),
                                                              (2, 1, 6, '', ('127.0.0.1', 0)),
                                                              (2, 1, 6, '', ('169.254.3.4', 0))]), \
                mock.patch('socket.socket', side_effect=OSError):
            self.assertEqual(addresses(), ['192.168.1.20'])


class HubServeTest(TestCase):

    def setUp(self):
        self.addCleanup(agent._auto.update, on=False)

    def run_serve(self, **kwargs):
        out = StringIO()
        with mock.patch('waitress.serve') as serve, \
                mock.patch('apps.hub.agent.threading.Thread') as thread, \
                mock.patch('apps.hub.management.commands.hub_serve.addresses', return_value=['192.168.1.20']):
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
