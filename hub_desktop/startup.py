"""What `start-hub.ps1` used to do, in Python: folders, the laptop's own secret keys, settings, checks, the server.

Nothing here prints to a console (the app runs under pythonw.exe, which has none). Output goes to a log file.
"""
import base64
import os
import secrets
import socket
import threading
import time
import urllib.error
import urllib.request
from collections import namedtuple

APP_NAME = 'Clarriva Hub'
SECRET_NAMES = ('SECRET_KEY', 'LOOKUP_HASH_KEY')

# Set by us, never by a defaults file: the hub must always run as a hub, with its own keys.
LOCKED = {'HUB_MODE', 'DEBUG', 'SECRET_KEY', 'LOOKUP_HASH_KEY', 'HUB_DB', 'HUB_MEDIA_DIR', 'HUB_PID_FILE'}

Problem = namedtuple('Problem', 'code message next_step')


def data_dir(environ=None):
    environ = environ if environ is not None else os.environ
    return os.path.join(environ['LOCALAPPDATA'], APP_NAME)


def ensure_dirs(data):
    for sub in ('', 'media', 'logs'):
        os.makedirs(os.path.join(data, sub), exist_ok=True)


def parse_env(text):
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        name, _, value = line.partition('=')
        out[name.strip()] = value
    return out


def _new_secret():
    # 48 bytes from the operating system's secure generator, as letters and digits only.
    return base64.urlsafe_b64encode(secrets.token_bytes(48)).decode('ascii').replace('=', 'x')


def ensure_secrets(data):
    """This laptop's own secret keys: made once, kept with the data, never replaced, never printed."""
    path = os.path.join(data, 'hub.env')
    have = {}
    if os.path.exists(path):
        with open(path, encoding='ascii') as f:
            have = parse_env(f.read())
    missing = [n for n in SECRET_NAMES if not have.get(n)]
    if missing:
        for n in missing:
            have[n] = _new_secret()
        with open(path, 'w', encoding='ascii') as f:
            f.write(''.join(f'{n}={have[n]}\n' for n in SECRET_NAMES))
            for n, v in have.items():
                if n not in SECRET_NAMES:
                    f.write(f'{n}={v}\n')
    return {n: have[n] for n in SECRET_NAMES}


def web_dir_default(app_root):
    return os.path.join(os.path.dirname(app_root), 'web', '.next-hub')


def build_environment(data, app_root, base, port):
    """The settings the hub server runs with. `base` is the process environment; the result is the full set to use."""
    env = dict(base)
    defaults = os.path.join(app_root, 'hub_app', 'windows', 'hub-defaults.env')
    if os.path.exists(defaults):
        with open(defaults, encoding='utf-8') as f:
            for name, value in parse_env(f.read()).items():
                if name not in LOCKED and name not in env:
                    env[name] = value
    env.update(ensure_secrets(data))
    env.setdefault('HUB_WEB_DIR', web_dir_default(app_root))
    env.update({'HUB_MODE': 'true', 'DEBUG': 'false', 'PYTHONUTF8': '1', 'HUB_PORT': str(port),
                'HUB_DB': os.path.join(data, 'hub.sqlite3'), 'HUB_MEDIA_DIR': os.path.join(data, 'media'),
                'HUB_PID_FILE': os.path.join(data, 'hub.pid')})
    return env


def port_is_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(('0.0.0.0', port))
            return True
        except OSError:
            return False


def preflight(web_dir, port):
    """None when all is well, else a Problem in plain words (shown on an error page, never as a console line)."""
    if not os.path.exists(os.path.join(web_dir, 'index.html')):
        return Problem('pages_missing', "Clarriva Hub's pages are missing from this laptop.",
                       'Run the Clarriva Hub installer again. Your exams and results are kept.')
    if not port_is_free(port):
        return Problem('port_busy', 'Another program on this laptop is using the hub\'s connection (port %d).' % port,
                       'Close other copies of Clarriva Hub, or restart the laptop, then open Clarriva Hub again.')
    return None


class SingleInstance:
    """A Windows named mutex: the second copy of the app learns the first one is running."""
    ERROR_ALREADY_EXISTS = 183

    def __init__(self, name):
        self.name, self.handle = name, None

    def acquire(self):
        import ctypes
        k = ctypes.windll.kernel32
        k.CreateMutexW.restype = ctypes.c_void_p
        handle = k.CreateMutexW(None, False, self.name)
        if k.GetLastError() == self.ERROR_ALREADY_EXISTS:
            k.CloseHandle(ctypes.c_void_p(handle))
            return False
        self.handle = handle
        return True

    def release(self):
        if self.handle:
            import ctypes
            ctypes.windll.kernel32.ReleaseMutex(ctypes.c_void_p(self.handle))
            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(self.handle))
            self.handle = None


def rotate_log(path, max_bytes=2_000_000):
    if os.path.exists(path) and os.path.getsize(path) > max_bytes:
        os.replace(path, path + '.1')


def redirect_output(path):
    """pythonw.exe has no console: send print() and errors to the log file so nothing is lost."""
    import sys
    rotate_log(path)
    fh = open(path, 'a', encoding='utf-8', buffering=1)
    sys.stdout = sys.stderr = fh
    return fh


def wait_until_up(port, timeout=60, server=None):
    """True once the hub answers. Asks 127.0.0.1, not localhost (IPv6 ::1 first can hang on some laptops)."""
    end = time.time() + timeout
    url = f'http://127.0.0.1:{port}/api/hub/local/sync/'
    while time.time() < end:
        if server is not None and server.error is not None:
            return False
        try:
            urllib.request.urlopen(url, timeout=2).close()
            return True
        except urllib.error.HTTPError:
            return True                      # any HTTP answer means the server is up
        except (urllib.error.URLError, OSError):
            time.sleep(0.25)
    return False


class ServerThread(threading.Thread):
    """Runs the hub server on a background thread and remembers if it crashed."""
    def __init__(self, target):
        super().__init__(daemon=True, name='hub-server')
        self._target_fn, self.error = target, None

    def run(self):
        try:
            self._target_fn()
        except BaseException as e:       # noqa: B902 - a window-less app must record every crash
            self.error = e


def run_hub_server(port):
    """Start the real hub (same code as `manage.py hub_serve`). Blocks until the server stops."""
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')     # manage.py does this; we are not manage.py
    import django
    from django.core.management import call_command
    django.setup()
    call_command('hub_serve', port=port)
