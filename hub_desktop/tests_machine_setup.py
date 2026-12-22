"""The one elevated install step. All Windows access goes through a fake here, so nothing real is touched."""
import json
import os
import tempfile
from unittest import TestCase

from hub_desktop import machine_setup as ms

RULE = ms.RULE_NAME
GOOD_RULE = (
    f'Rule Name:                            {RULE}\n'
    '----------------------------------------------------------------------\n'
    'Enabled:                              Yes\nDirection:                            In\n'
    'Profiles:                             Domain,Private,Public\n'
    'RemoteIP:                             LocalSubnet\nProtocol:                             TCP\n'
    'LocalPort:                            8000\nAction:                               Allow\n'
)
BLOCK = (
    'Rule Name:                            python.exe\n'
    '----------------------------------------------------------------------\n'
    'Enabled:                              Yes\nDirection:                            In\n'
    'Profiles:                             Public\nProgram:                              {prog}\nAction:                               Block\n'
)
ALLOW_OTHER = BLOCK.replace('Block', 'Allow').replace('python.exe', 'someoneelse.exe')
PROG = r'C:\Users\T\AppData\Local\Programs\Clarriva Hub\python\python.exe'


class FakeEnv:
    """Pretends to be Windows. Records every command so tests can see exactly what ran."""
    def __init__(self, rule=None, all_rules='', webview2='159.0.1', admin=True, fail=()):
        self.rule, self.all_rules, self.webview2, self.admin, self.fail = rule, all_rules, webview2, admin, set(fail)
        self.commands, self.installed = [], []

    def run(self, args):
        self.commands.append(list(args))
        a = ' '.join(args)
        if 'show rule' in a and f'name={RULE}' in a:
            return (0, self.rule) if self.rule else (1, 'No rules match the specified criteria.')
        if 'show rule' in a and 'name=all' in a:
            return 0, self.all_rules
        if 'add rule' in a:
            if 'add' in self.fail: return 1, 'Access is denied.'
            self.rule = GOOD_RULE; return 0, 'Ok.'
        if 'delete rule' in a:
            if f'name={RULE}' in a: self.rule = None
            return 0, 'Deleted 1 rule(s).\nOk.'
        if 'webview2' in a.lower() or 'MicrosoftEdgeWebview2Setup' in a:
            if 'webview2' in self.fail: return 1, 'no internet'
            self.installed.append(a); self.webview2 = '159.0.1'; return 0, ''
        raise AssertionError('unexpected command: ' + a)

    def webview2_version(self): return self.webview2
    def is_admin(self): return self.admin


def commands_of(env, word): return [c for c in env.commands if word in ' '.join(c)]


class CommandText(TestCase):
    def test_add_rule_is_one_port_rule_for_the_local_subnet_on_every_network_type(self):
        cmd = ms.add_rule_command(8000)
        self.assertEqual(cmd[0].lower().endswith('netsh.exe'), True)
        text = ' '.join(cmd)
        for part in (f'name={RULE}', 'dir=in', 'action=allow', 'protocol=TCP', 'localport=8000',
                     'remoteip=LocalSubnet', 'profile=any', 'enable=yes'):
            self.assertIn(part, text)

    def test_no_powershell_anywhere(self):
        for cmd in (ms.add_rule_command(8000), ms.delete_rule_command(RULE), ms.show_rule_command(RULE)):
            self.assertNotIn('powershell', ' '.join(cmd).lower())

    def test_webview2_install_is_silent(self):
        cmd = ms.webview2_install_command(r'C:\x\MicrosoftEdgeWebview2Setup.exe')
        self.assertEqual(cmd[1:], ['/silent', '/install'])


class ParsingRules(TestCase):
    def test_finds_block_rules_for_our_programs_only(self):
        text = BLOCK.format(prog=PROG) + '\n' + BLOCK.format(prog=r'C:\Other\python.exe') + '\n' + ALLOW_OTHER.format(prog=PROG)
        found = ms.stale_block_rules(text, [PROG])
        self.assertEqual(found, [('python.exe', PROG)])

    def test_program_paths_compare_without_case_or_slash_style(self):
        text = BLOCK.format(prog=PROG.upper())
        self.assertEqual(len(ms.stale_block_rules(text, [PROG.replace('\\', '/')])), 1)

    def test_text_in_another_language_finds_nothing_and_does_not_crash(self):
        self.assertEqual(ms.stale_block_rules('Nom de la règle : x\nAction : Bloquer\n', [PROG]), [])

    def test_good_rule_is_recognised_and_a_wrong_port_is_not(self):
        self.assertTrue(ms.rule_is_right(GOOD_RULE, 8000))
        self.assertFalse(ms.rule_is_right(GOOD_RULE.replace('8000', '9000'), 8000))
        self.assertFalse(ms.rule_is_right(GOOD_RULE.replace('Domain,Private,Public', 'Private'), 8000))
        self.assertFalse(ms.rule_is_right(GOOD_RULE.replace('Allow', 'Block'), 8000))
        self.assertFalse(ms.rule_is_right(GOOD_RULE.replace('LocalSubnet', 'Any'), 8000))

    def test_rule_text_in_another_language_is_trusted_when_the_rule_exists(self):
        self.assertTrue(ms.rule_is_right('Nom de la règle :   Clarriva Hub\n', 8000))


class CheckFirst(TestCase):
    def test_everything_right_means_nothing_is_needed(self):
        env = FakeEnv(rule=GOOD_RULE)
        self.assertEqual(ms.what_is_needed(env, 8000, [PROG]), [])

    def test_nothing_in_place_needs_the_rule_and_webview2(self):
        env = FakeEnv(rule=None, webview2=None)
        self.assertEqual(ms.what_is_needed(env, 8000, [PROG]), ['firewall', 'webview2'])

    def test_a_stale_block_rule_is_needed_work_even_if_our_rule_exists(self):
        env = FakeEnv(rule=GOOD_RULE, all_rules=BLOCK.format(prog=PROG))
        self.assertEqual(ms.what_is_needed(env, 8000, [PROG]), ['block_rules'])

    def test_checking_never_changes_anything(self):
        env = FakeEnv(rule=None, webview2=None, all_rules=BLOCK.format(prog=PROG))
        ms.what_is_needed(env, 8000, [PROG])
        for c in env.commands:
            self.assertTrue(any(w in ' '.join(c) for w in ('show rule',)), c)

    def test_webview2_zero_version_counts_as_missing(self):
        self.assertFalse(ms.webview2_present(FakeEnv(webview2='0.0.0.0')))
        self.assertFalse(ms.webview2_present(FakeEnv(webview2='')))
        self.assertTrue(ms.webview2_present(FakeEnv(webview2='159.0.4402.72')))


class Apply(TestCase):
    def apply(self, env, **kw):
        return ms.apply(env, port=8000, programs=[PROG], bootstrapper=kw.get('bootstrapper', r'C:\x\MicrosoftEdgeWebview2Setup.exe'))

    def test_adds_the_rule_and_installs_webview2_when_missing(self):
        env = FakeEnv(rule=None, webview2=None)
        result = self.apply(env)
        self.assertTrue(result['ok'])
        self.assertEqual(len(commands_of(env, 'add rule')), 1)
        self.assertEqual(len(env.installed), 1)

    def test_second_run_changes_nothing(self):
        env = FakeEnv(rule=None, webview2=None)
        self.apply(env)
        env.commands.clear(); env.installed.clear()
        result = self.apply(env)
        self.assertTrue(result['ok'])
        self.assertEqual(commands_of(env, 'add rule') + commands_of(env, 'delete rule') + env.installed, [])

    def test_deletes_block_rules_before_adding_ours(self):
        env = FakeEnv(rule=None, all_rules=BLOCK.format(prog=PROG))
        self.apply(env)
        kinds = ['delete' if 'delete rule' in ' '.join(c) else 'add' for c in env.commands if 'delete rule' in ' '.join(c) or 'add rule' in ' '.join(c)]
        self.assertEqual(kinds, ['delete', 'add'])
        self.assertIn('program=' + PROG, ' '.join(commands_of(env, 'delete rule')[0]))

    def test_never_touches_rules_that_are_not_ours(self):
        env = FakeEnv(rule=None, all_rules=ALLOW_OTHER.format(prog=PROG) + BLOCK.format(prog=r'C:\Other\python.exe'))
        self.apply(env)
        self.assertEqual(commands_of(env, 'delete rule'), [])

    def test_wrong_rule_is_replaced(self):
        env = FakeEnv(rule=GOOD_RULE.replace('Domain,Private,Public', 'Private'))
        self.apply(env)
        self.assertEqual(env.rule, GOOD_RULE)

    def test_refuses_without_administrator_rights_and_runs_nothing(self):
        env = FakeEnv(rule=None, webview2=None, admin=False)
        result = self.apply(env)
        self.assertFalse(result['ok'])
        self.assertEqual(result['reason'], 'not_admin')
        self.assertEqual(env.commands, [])

    def test_failed_rule_is_reported_in_plain_words(self):
        env = FakeEnv(rule=None, fail=['add'])
        result = self.apply(env)
        self.assertFalse(result['ok'])
        self.assertIn("students' phones cannot reach", result['message'].lower())
        self.assertNotIn('Access is denied', result['message'])

    def test_failed_webview2_still_adds_the_rule_and_says_so(self):
        env = FakeEnv(rule=None, webview2=None, fail=['webview2'])
        result = self.apply(env)
        self.assertFalse(result['ok'])
        self.assertTrue(env.rule)
        self.assertIn('webview2', [s['name'] for s in result['steps'] if s['status'] == 'failed'])

    def test_no_bootstrapper_given_and_webview2_missing_is_reported_not_crashed(self):
        env = FakeEnv(rule=GOOD_RULE, webview2=None)
        result = ms.apply(env, port=8000, programs=[PROG], bootstrapper=None)
        self.assertFalse(result['ok'])
        self.assertEqual(env.installed, [])


class Remove(TestCase):
    def test_removes_only_our_rule(self):
        env = FakeEnv(rule=GOOD_RULE)
        result = ms.remove(env)
        self.assertTrue(result['ok'])
        self.assertIsNone(env.rule)
        self.assertEqual(len(commands_of(env, 'delete rule')), 1)

    def test_nothing_to_remove_is_not_an_error_and_runs_no_delete(self):
        env = FakeEnv(rule=None)
        self.assertTrue(ms.remove(env)['ok'])
        self.assertEqual(commands_of(env, 'delete rule'), [])

    def test_refuses_without_administrator_rights_when_there_is_something_to_remove(self):
        env = FakeEnv(rule=GOOD_RULE, admin=False)
        self.assertEqual(ms.remove(env)['reason'], 'not_admin')
        self.assertEqual(commands_of(env, 'delete rule'), [])


class Entry(TestCase):
    def run_main(self, env, *argv):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, 'result.json')
            code = ms.main(list(argv) + ['--result', out], env=env)
            data = json.load(open(out, encoding='utf-8')) if os.path.exists(out) else None
        return code, data

    def test_check_exits_zero_when_nothing_is_needed(self):
        code, data = self.run_main(FakeEnv(rule=GOOD_RULE), '--check', '--program', PROG)
        self.assertEqual((code, data['needed']), (0, []))

    def test_check_exits_ten_and_lists_what_is_needed(self):
        code, data = self.run_main(FakeEnv(rule=None), '--check', '--program', PROG)
        self.assertEqual((code, data['needed']), (10, ['firewall']))

    def test_check_works_without_administrator_rights(self):
        code, _ = self.run_main(FakeEnv(rule=None, admin=False), '--check', '--program', PROG)
        self.assertEqual(code, 10)

    def test_apply_writes_a_result_file_and_exits_zero(self):
        code, data = self.run_main(FakeEnv(rule=None), '--apply', '--program', PROG)
        self.assertEqual(code, 0)
        self.assertTrue(data['ok'])

    def test_apply_not_admin_exits_two(self):
        code, data = self.run_main(FakeEnv(rule=None, admin=False), '--apply', '--program', PROG)
        self.assertEqual((code, data['reason']), (2, 'not_admin'))

    def test_apply_step_failure_exits_three(self):
        code, _ = self.run_main(FakeEnv(rule=None, fail=['add']), '--apply', '--program', PROG)
        self.assertEqual(code, 3)

    def test_remove_exits_zero(self):
        code, _ = self.run_main(FakeEnv(rule=GOOD_RULE), '--remove')
        self.assertEqual(code, 0)

    def test_port_is_a_setting_and_defaults_to_8000(self):
        env = FakeEnv(rule=None)
        self.run_main(env, '--apply', '--port', '8123', '--program', PROG)
        self.assertIn('localport=8123', ' '.join(commands_of(env, 'add rule')[0]))
        env2 = FakeEnv(rule=None)
        self.run_main(env2, '--apply', '--program', PROG)
        self.assertIn('localport=8000', ' '.join(commands_of(env2, 'add rule')[0]))

    def test_result_file_never_holds_raw_windows_output(self):
        _, data = self.run_main(FakeEnv(rule=None, fail=['add']), '--apply', '--program', PROG)
        self.assertNotIn('Access is denied', json.dumps(data))
