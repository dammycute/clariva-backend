"""The one step that needs a Windows administrator, run once at install (and once at uninstall).

Run as:  python -m hub_desktop.machine_setup --check | --apply | --remove  [--port N] [--program PATH ...]
                                             [--bootstrapper PATH] [--result FILE]

* --check   needs no administrator and changes nothing. Exit 0 = all in place, 10 = something is needed.
            The installer runs this first and only asks Windows for permission when it says 10.
* --apply   (administrator) deletes stale "Block" rules for our programs, adds the one firewall rule, and installs the
            WebView2 runtime if it is missing. Safe to run twice.
* --remove  (administrator, only if the rule exists) deletes our firewall rule.

It never touches the user's own folders (the data folder must stay owned by the real user, not by the administrator
who typed the password). It writes a short result file with plain-words messages, never raw Windows output.
Exit codes: 0 done, 2 not administrator, 3 a step failed, 10 (check only) something is needed.
"""
import argparse
import json
import os
import re
import subprocess
import sys

RULE_NAME = 'Clarriva Hub (exam Wi-Fi)'
DEFAULT_PORT = 8000
WEBVIEW2_CLIENT = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'

EXIT_OK, EXIT_NOT_ADMIN, EXIT_STEP_FAILED, EXIT_NEEDED = 0, 2, 3, 10

MESSAGES = {
    'not_admin': 'Windows did not give administrator permission, so nothing was changed. Run the setup again and choose Yes.',
    'firewall': "Students' phones cannot reach the hub yet: Windows Firewall could not be set up. Ask the school's IT person to allow Clarriva Hub (port {port}) on the school network.",
    'block_rules': "Windows has an old 'block' rule for Clarriva Hub that could not be removed. Students' phones may not reach the hub. Ask the school's IT person.",
    'webview2': "The Microsoft WebView2 part could not be installed (it needs internet once). The hub will open in Microsoft Edge instead.",
    'ok': 'Your laptop is ready.',
}


# ---- talking to Windows (replaced by a fake in the tests) -----------------------------------------------------------

class WindowsEnv:
    def run(self, args):
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        p = subprocess.run(args, capture_output=True, creationflags=flags, timeout=600)
        return p.returncode, p.stdout.decode('mbcs' if os.name == 'nt' else 'utf-8', errors='replace')

    def webview2_version(self):
        import winreg
        for hive, sub in ((winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients'),
                          (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\EdgeUpdate\Clients'),
                          (winreg.HKEY_CURRENT_USER, r'Software\Microsoft\EdgeUpdate\Clients')):
            try:
                with winreg.OpenKey(hive, sub + '\\' + WEBVIEW2_CLIENT) as k:
                    return winreg.QueryValueEx(k, 'pv')[0]
            except OSError:
                continue
        return None

    def is_admin(self):
        import ctypes
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except (AttributeError, OSError):
            return False


# ---- commands (plain argument lists, no PowerShell, no shell) -------------------------------------------------------

def _netsh():
    return os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'netsh.exe')


def show_rule_command(name, verbose=True):
    return [_netsh(), 'advfirewall', 'firewall', 'show', 'rule', f'name={name}'] + (['verbose'] if verbose else [])


def add_rule_command(port):
    # profile=any covers Domain, Private and Public. Local subnet only: the internet cannot reach the hub.
    return [_netsh(), 'advfirewall', 'firewall', 'add', 'rule', f'name={RULE_NAME}', 'dir=in', 'action=allow',
            'protocol=TCP', f'localport={int(port)}', 'remoteip=LocalSubnet', 'profile=any', 'enable=yes']


def delete_rule_command(name, program=None):
    cmd = [_netsh(), 'advfirewall', 'firewall', 'delete', 'rule', f'name={name}']
    return cmd + ([f'program={program}'] if program else [])


def webview2_install_command(bootstrapper):
    return [bootstrapper, '/silent', '/install']


# ---- reading what Windows says --------------------------------------------------------------------------------------

def _blocks(text):
    """Split `netsh ... show rule verbose` output into one dict per rule (English field names only)."""
    rules, cur = [], None
    for line in text.splitlines():
        m = re.match(r'^\s*([A-Za-z ]+?):\s*(.*?)\s*$', line)
        if not m:
            continue
        key, value = m.group(1), m.group(2)
        if key == 'Rule Name':
            cur = {'Rule Name': value}
            rules.append(cur)
        elif cur is not None:
            cur[key] = value
    return rules


def _norm(path):
    return path.replace('/', '\\').strip().lower()


def stale_block_rules(text, programs):
    """(name, program) of every Block rule that names one of our programs. Other languages: finds nothing, safely."""
    ours = {_norm(p) for p in programs}
    found = []
    for r in _blocks(text):
        if r.get('Action', '').lower() == 'block' and _norm(r.get('Program', '')) in ours:
            item = (r['Rule Name'], r['Program'])
            if item not in found:
                found.append(item)
    return found


def rule_is_right(text, port):
    rules = _blocks(text)
    if not rules:
        return True                       # Windows answered in another language: the rule exists, trust it
    r = rules[0]
    profiles = r.get('Profiles', '')
    return (r.get('LocalPort', '') == str(port) and r.get('Action', '').lower() == 'allow'
            and all(p in profiles for p in ('Domain', 'Private', 'Public'))
            and 'localsubnet' in r.get('RemoteIP', '').lower())


# ---- what is needed -------------------------------------------------------------------------------------------------

def webview2_present(env):
    v = (env.webview2_version() or '').strip()
    return bool(v) and v != '0.0.0.0'


def _our_rule(env, port):
    """'missing', 'wrong' or 'ok'."""
    code, out = env.run(show_rule_command(RULE_NAME))
    if code != 0:
        return 'missing'
    return 'ok' if rule_is_right(out, port) else 'wrong'


def _stale(env, programs):
    if not programs:
        return []
    code, out = env.run(show_rule_command('all'))
    return stale_block_rules(out, programs) if code == 0 else []


def what_is_needed(env, port, programs):
    """Read only. Names of the jobs that still need an administrator, in the order they run."""
    needed = []
    if _stale(env, programs):
        needed.append('block_rules')
    if _our_rule(env, port) != 'ok':
        needed.append('firewall')
    if not webview2_present(env):
        needed.append('webview2')
    return needed


# ---- doing it -------------------------------------------------------------------------------------------------------

def _step(name, status, detail=''):
    return {'name': name, 'status': status, 'detail': detail}


def _result(steps, port, reason=None):
    failed = [s['name'] for s in steps if s['status'] == 'failed']
    if reason:
        return {'ok': False, 'reason': reason, 'message': MESSAGES[reason], 'steps': steps}
    if failed:
        msg = ' '.join(MESSAGES[n].format(port=port) for n in failed)
        return {'ok': False, 'reason': 'step_failed', 'message': msg, 'steps': steps}
    return {'ok': True, 'reason': None, 'message': MESSAGES['ok'], 'steps': steps}


def apply(env, port=DEFAULT_PORT, programs=(), bootstrapper=None):
    if not env.is_admin():
        return _result([], port, 'not_admin')
    steps = []

    stale = _stale(env, programs)
    bad = [n for n, p in stale if env.run(delete_rule_command(n, p))[0] != 0]
    steps.append(_step('block_rules', 'failed' if bad else ('done' if stale else 'skipped')))

    state = _our_rule(env, port)
    if state == 'ok':
        steps.append(_step('firewall', 'skipped'))
    else:
        if state == 'wrong':
            env.run(delete_rule_command(RULE_NAME))
        code, _ = env.run(add_rule_command(port))
        steps.append(_step('firewall', 'done' if code == 0 else 'failed'))

    if webview2_present(env):
        steps.append(_step('webview2', 'skipped'))
    elif not bootstrapper:
        steps.append(_step('webview2', 'failed', 'no installer file was given'))
    else:
        code, _ = env.run(webview2_install_command(bootstrapper))
        steps.append(_step('webview2', 'done' if code == 0 and webview2_present(env) else 'failed'))
    return _result(steps, port)


def remove(env):
    code, _ = env.run(show_rule_command(RULE_NAME, verbose=False))
    if code != 0:
        return _result([_step('firewall', 'skipped', 'rule was not there')], DEFAULT_PORT)
    if not env.is_admin():
        return _result([], DEFAULT_PORT, 'not_admin')
    code, _ = env.run(delete_rule_command(RULE_NAME))
    return _result([_step('firewall', 'done' if code == 0 else 'failed')], DEFAULT_PORT)


# ---- command line ---------------------------------------------------------------------------------------------------

def main(argv=None, env=None):
    p = argparse.ArgumentParser(prog='hub_desktop.machine_setup')
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--apply', action='store_true')
    mode.add_argument('--remove', action='store_true')
    p.add_argument('--port', type=int, default=DEFAULT_PORT)
    p.add_argument('--program', action='append', default=[])
    p.add_argument('--bootstrapper')
    p.add_argument('--result')
    args = p.parse_args(argv)
    env = env or WindowsEnv()

    if args.check:
        needed = what_is_needed(env, args.port, args.program)
        data, code = {'ok': not needed, 'needed': needed}, (EXIT_NEEDED if needed else EXIT_OK)
    else:
        data = (apply(env, args.port, args.program, args.bootstrapper) if args.apply else remove(env))
        code = EXIT_OK if data['ok'] else (EXIT_NOT_ADMIN if data['reason'] == 'not_admin' else EXIT_STEP_FAILED)

    if args.result:
        with open(args.result, 'w', encoding='utf-8') as f:
            json.dump(data, f)
    return code


if __name__ == '__main__':
    sys.exit(main())
