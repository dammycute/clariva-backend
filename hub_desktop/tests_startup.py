"""Start-up logic that used to live in start-hub.ps1: same keys, same rules, now testable."""
import http.server
import os
import socket
import tempfile
import threading
import uuid
from unittest import TestCase, skipUnless

from hub_desktop import startup


def tmp():
    d = tempfile.TemporaryDirectory()
    return d, d.name


class DataFolder(TestCase):
    def test_data_folder_is_under_local_app_data(self):
        self.assertEqual(startup.data_dir({'LOCALAPPDATA': r'C:\Users\T\AppData\Local'}),
                         os.path.join(r'C:\Users\T\AppData\Local', 'Clarriva Hub'))

    def test_creates_data_media_and_logs_folders_and_is_safe_to_repeat(self):
        d, root = tmp()
        with d:
            data = os.path.join(root, 'Clarriva Hub')
            startup.ensure_dirs(data); startup.ensure_dirs(data)
            for sub in ('', 'media', 'logs'):
                self.assertTrue(os.path.isdir(os.path.join(data, sub)))


class Secrets(TestCase):
    def test_makes_two_long_random_keys_once(self):
        d, root = tmp()
        with d:
            keys = startup.ensure_secrets(root)
            self.assertEqual(set(keys), {'SECRET_KEY', 'LOOKUP_HASH_KEY'})
            for v in keys.values():
                self.assertGreaterEqual(len(v), 60)
                self.assertRegex(v, r'^[A-Za-z0-9_-]+$')
            self.assertNotEqual(keys['SECRET_KEY'], keys['LOOKUP_HASH_KEY'])

    def test_never_overwrites_existing_keys(self):
        d, root = tmp()
        with d:
            first = startup.ensure_secrets(root)
            self.assertEqual(startup.ensure_secrets(root), first)

    def test_keys_are_not_printed_or_logged(self):
        import io, contextlib
        d, root = tmp()
        with d, contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            startup.ensure_secrets(root)
        self.assertEqual(out.getvalue() + err.getvalue(), '')

    def test_an_existing_file_with_only_one_key_gets_the_missing_one_added(self):
        d, root = tmp()
        with d:
            with open(os.path.join(root, 'hub.env'), 'w') as f:
                f.write('SECRET_KEY=abc\n')
            keys = startup.ensure_secrets(root)
            self.assertEqual(keys['SECRET_KEY'], 'abc')
            self.assertGreaterEqual(len(keys['LOOKUP_HASH_KEY']), 60)


class EnvFiles(TestCase):
    def test_parse_skips_blank_and_comment_lines_and_keeps_equals_in_values(self):
        self.assertEqual(startup.parse_env('A=1\n\n# c\nB=x=y\n  \nC=\n'), {'A': '1', 'B': 'x=y', 'C': ''})


class Environment(TestCase):
    def build(self, base=None, defaults=None):
        d, root = tmp()
        self.addCleanup(d.cleanup)
        app = os.path.join(root, 'install', 'app'); os.makedirs(os.path.join(app, 'hub_app', 'windows'))
        if defaults is not None:
            with open(os.path.join(app, 'hub_app', 'windows', 'hub-defaults.env'), 'w') as f:
                f.write(defaults)
        data = os.path.join(root, 'data'); startup.ensure_dirs(data)
        return startup.build_environment(data, app, dict(base or {}), 8000), data, app

    def test_sets_hub_mode_and_the_data_locations(self):
        env, data, app = self.build()
        self.assertEqual(env['HUB_MODE'], 'true')
        self.assertEqual(env['DEBUG'], 'false')
        self.assertEqual(env['HUB_DB'], os.path.join(data, 'hub.sqlite3'))
        self.assertEqual(env['HUB_MEDIA_DIR'], os.path.join(data, 'media'))
        self.assertEqual(env['HUB_PID_FILE'], os.path.join(data, 'hub.pid'))
        self.assertEqual(env['PYTHONUTF8'], '1')
        self.assertIn('SECRET_KEY', env)

    def test_the_pages_are_found_beside_the_app_folder(self):
        env, data, app = self.build()
        self.assertEqual(env['HUB_WEB_DIR'], os.path.join(os.path.dirname(app), 'web', '.next-hub'))

    def test_a_pages_folder_already_set_is_kept(self):
        env, *_ = self.build(base={'HUB_WEB_DIR': r'D:\pages'})
        self.assertEqual(env['HUB_WEB_DIR'], r'D:\pages')

    def test_built_in_defaults_fill_gaps_but_never_override(self):
        env, *_ = self.build(base={'HUB_CLOUD_URL': 'https://own'}, defaults='HUB_CLOUD_URL=https://built\nOTHER=1\n')
        self.assertEqual(env['HUB_CLOUD_URL'], 'https://own')
        self.assertEqual(env['OTHER'], '1')

    def test_a_default_cannot_turn_off_hub_mode_or_replace_the_keys(self):
        env, *_ = self.build(defaults='HUB_MODE=false\nDEBUG=true\nSECRET_KEY=bad\n')
        self.assertEqual((env['HUB_MODE'], env['DEBUG']), ('true', 'false'))
        self.assertNotEqual(env['SECRET_KEY'], 'bad')


class Preflight(TestCase):
    def test_missing_pages_give_a_plain_problem(self):
        d, root = tmp()
        with d:
            p = startup.preflight(root, 8000)
            self.assertEqual(p.code, 'pages_missing')
            self.assertNotIn(root, p.message)           # no raw paths for staff to read
            self.assertTrue(p.next_step)

    def test_pages_present_and_port_free_is_fine(self):
        d, root = tmp()
        with d:
            open(os.path.join(root, 'index.html'), 'w').close()
            self.assertIsNone(startup.preflight(root, free_port()))

    def test_busy_port_is_a_plain_problem(self):
        d, root = tmp()
        with d, socket.socket() as s:
            open(os.path.join(root, 'index.html'), 'w').close()
            s.bind(('0.0.0.0', 0)); s.listen(1)
            p = startup.preflight(root, s.getsockname()[1])
            self.assertEqual(p.code, 'port_busy')


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


@skipUnless(os.name == 'nt', 'Windows only')
class OnlyOne(TestCase):
    def test_second_copy_is_refused_until_the_first_lets_go(self):
        name = 'ClarrivaHubTest-' + uuid.uuid4().hex
        a, b = startup.SingleInstance(name), startup.SingleInstance(name)
        self.assertTrue(a.acquire())
        self.assertFalse(b.acquire())
        a.release()
        self.assertTrue(b.acquire())
        b.release()


class Logging(TestCase):
    def test_log_is_written_to_a_file_and_old_one_is_kept_once_it_gets_big(self):
        d, root = tmp()
        with d:
            path = os.path.join(root, 'hub.log')
            with open(path, 'w') as f:
                f.write('x' * 50)
            startup.rotate_log(path, max_bytes=10)
            self.assertTrue(os.path.exists(path + '.1'))
            self.assertFalse(os.path.exists(path))

    def test_small_log_is_kept_as_is(self):
        d, root = tmp()
        with d:
            path = os.path.join(root, 'hub.log')
            with open(path, 'w') as f:
                f.write('x')
            startup.rotate_log(path, max_bytes=10)
            self.assertTrue(os.path.exists(path))

    def test_output_is_sent_to_the_log_when_there_is_no_console(self):
        import sys
        d, root = tmp()
        saved = sys.stdout, sys.stderr
        try:
            sys.stdout = sys.stderr = None            # what pythonw.exe gives us
            fh = startup.redirect_output(os.path.join(root, 'hub.log'))
            print('hello from the hub')
            sys.stdout.flush(); fh.close()
        finally:
            sys.stdout, sys.stderr = saved
        with open(os.path.join(root, 'hub.log'), encoding='utf-8') as f:
            self.assertIn('hello from the hub', f.read())
        d.cleanup()


class ServerStart(TestCase):
    def test_waits_until_the_hub_answers(self):
        port = free_port()

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self): self.send_response(200); self.end_headers()
            def log_message(self, *a): pass
        srv = http.server.HTTPServer(('127.0.0.1', port), H)
        threading.Timer(0.5, lambda: threading.Thread(target=srv.serve_forever, daemon=True).start()).start()
        try:
            self.assertTrue(startup.wait_until_up(port, timeout=5))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_gives_up_after_the_timeout(self):
        self.assertFalse(startup.wait_until_up(free_port(), timeout=0.6))

    def test_server_thread_reports_a_crash_instead_of_dying_silently(self):
        def boom(): raise RuntimeError('database is broken')
        t = startup.ServerThread(boom); t.start(); t.join(2)
        self.assertIsNotNone(t.error)
        self.assertFalse(t.is_alive())

    def test_wait_stops_early_when_the_server_thread_has_crashed(self):
        def boom(): raise RuntimeError('x')
        t = startup.ServerThread(boom); t.start(); t.join(2)
        import time; start = time.time()
        self.assertFalse(startup.wait_until_up(free_port(), timeout=10, server=t))
        self.assertLess(time.time() - start, 3)
