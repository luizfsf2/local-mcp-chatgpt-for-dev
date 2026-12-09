"""Unit tests with a simulated Herdr CLI; no hc/MCP/Windows required."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from herdr_bridge import Bridge, BridgeError, run_hc
from herdr_bridge.lifecycle import open_agent, close_local, remove_finished_local, attach_local


class FakeHC:
    def __init__(self, entries):
        self.entries = entries
        self.calls = []
        self.read_output = 'screen line\n' * 4
        self.summary_only = False

    def __call__(self, executable, args, timeout):
        self.calls.append((executable, args, timeout))
        op = args[0]
        if op == 'ls':
            rows = self.entries
            if self.summary_only:
                rows = []
                for entry in self.entries:
                    rec = {k: v for k, v in entry.items() if k not in ('labels', 'foreground', 'status')}
                    status = entry.get('status')
                    rec['status'] = status.get('state') if isinstance(status, dict) else status
                    if isinstance(status, dict):
                        rec['agent'] = status.get('app')
                    rows.append(rec)
            return json.dumps({'terminals': rows})
        if op == 'get':
            wanted = args[-1]
            rec = next((v for v in self.entries if v['address'] == wanted), None)
            return json.dumps({'terminal': rec})
        if op == 'label':
            entry = next(v for v in self.entries if v['address'] == args[1])
            for item in args[2:]:
                key, value = item.split('=', 1)
                entry.setdefault('labels', {})[key] = value
            return json.dumps({'ok': True})
        if op == 'read':
            return self.read_output
        if op in ('send', 'interrupt', 'wait', 'run', 'kill', 'rm'):
            return json.dumps({'ok': True, 'address': 't10'} if op == 'run' else {'ok': True})
        raise AssertionError(f'Unexpected command: {args}')


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.project = self.root / 'repo'
        self.project.mkdir()
        self.elsewhere = self.root / 'elsewhere'
        self.elsewhere.mkdir()
        self.cfg_path = self.root / 'config.json'
        self.cfg = {
            'projects': {'demo': {'path': str(self.project), 'agents': ['claude', 'codex']}},
            'attached_sessions': {},
            'allow_launch': True, 'allow_send': True, 'allow_interrupt': False,
        }
        self.good = {
            'address': 't1', 'name': 'ab-demo-claude-12345',
            'cwd': str(self.project), 'agent': 'claude',
            'state': 'live', 'status': 'idle',
            'labels': {'agent_bridge': 'yes', 'project': 'demo', 'agent': 'claude'},
        }
        self.fake = FakeHC([self.good])
        self.reload()

    def reload(self):
        self.cfg_path.write_text(json.dumps(self.cfg), encoding='utf-8')
        self.bridge = Bridge(self.cfg_path, self.fake)


    def test_project_command_override(self):
        self.cfg['projects']['demo']['agent_commands'] = {
            'claude': ['custom-claude', '--example']
        }
        self.reload()
        self.bridge.start_agent('demo', 'claude')
        self.assertEqual(self.fake.calls[-1][1][-2:], ['custom-claude', '--example'])
        self.bridge.start_agent('demo', 'codex')
        self.assertEqual(self.fake.calls[-1][1][-1], 'codex')

    def test_invalid_project_command_override(self):
        self.cfg['projects']['demo']['agent_commands'] = {'claude': 'not-an-argv-list'}
        with self.assertRaises(BridgeError):
            self.reload()

    def test_open_reuses_existing_agent(self):
        outcome = open_agent(self.bridge, 'demo', 'claude')
        self.assertEqual(outcome['action'], 'reconnected')
        self.assertFalse(any(a[0] == 'run' for _, a, _ in self.fake.calls))
        from herdr_bridge.audit import LifecycleAudit
        events = LifecycleAudit(self.cfg_path).read()
        self.assertEqual(events[-1]['event'], 'conversation_reconnected')
        self.assertEqual(events[-1]['terminal'], 't1')

    def test_open_adopts_legacy_agent_once(self):
        first = open_agent(self.bridge, 'demo', 'claude')
        second = open_agent(self.bridge, 'demo', 'claude')
        self.assertEqual(first['action'], 'reconnected')
        self.assertEqual(second['action'], 'reconnected')
        self.assertTrue(self.good['labels']['herdr.space'])
        self.assertTrue(self.good['labels']['herdr.tab'])
        self.assertEqual(sum(args[0] == 'label' for _, args, _ in self.fake.calls), 1)
        self.assertFalse(any(args[0] in ('run', 'kill', 'rm') for _, args, _ in self.fake.calls))

    def test_send_adopts_legacy_agent_before_delivery(self):
        self.assertTrue(self.bridge.send_message('t1', 'Oi')['accepted_by_hc'])
        self.assertTrue(self.good['labels']['herdr.space'])
        ops = [args[0] for _, args, _ in self.fake.calls]
        self.assertLess(ops.index('label'), ops.index('send'))

    def test_read_operations_do_not_adopt(self):
        self.bridge.list_sessions()
        self.bridge.get_session('t1')
        self.bridge.read_session('t1')
        self.assertFalse(any(args[0] == 'label' for _, args, _ in self.fake.calls))

    def test_auto_adoption_respects_allow_launch(self):
        self.cfg['allow_launch'] = False
        self.reload()
        self.assertEqual(open_agent(self.bridge, 'demo', 'claude')['action'], 'reconnected')
        self.assertTrue(self.bridge.send_message('t1', 'Oi')['accepted_by_hc'])
        self.assertFalse(any(args[0] == 'label' for _, args, _ in self.fake.calls))

    def test_adoption_failure_does_not_break_authorized_send(self):
        with patch.object(self.bridge, 'show_in_herdr_app', side_effect=BridgeError('failed')):
            with self.assertLogs('herdr_bridge.core', level='WARNING'):
                self.assertTrue(self.bridge.send_message('t1', 'Oi')['accepted_by_hc'])

    def test_send_rechecks_authorization_after_adoption(self):
        def change_foreground(session):
            self.good['foreground'] = {'name': 'powershell.exe'}
        with patch.object(self.bridge, '_ensure_herdr_app', side_effect=change_foreground):
            with self.assertRaises(BridgeError):
                self.bridge.send_message('t1', 'Oi')
        self.assertFalse(any(args[0] == 'send' for _, args, _ in self.fake.calls))

    def test_attach_records_safe_state_before_and_after(self):
        from herdr_bridge.audit import LifecycleAudit
        with patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0)):
            self.assertEqual(attach_local(self.bridge, 't1'), 0)
        events = LifecycleAudit(self.cfg_path).read()
        self.assertEqual([event['event'] for event in events], ['attach_before', 'attach_after'])
        self.assertEqual(events[0]['terminal'], 't1')
        self.assertEqual(events[1]['return_code'], 0)
        self.assertNotIn('screen', events[0])

    def test_open_reports_multiple_without_killing(self):
        self.fake.entries.append(dict(self.good, address='t2', name='another'))
        outcome = open_agent(self.bridge, 'demo', 'claude')
        self.assertEqual(outcome['action'], 'choose')
        self.assertEqual(len(outcome['sessions']), 2)
        self.assertFalse(any(a[0] in ('run', 'kill', 'rm') for _, a, _ in self.fake.calls))

    def test_open_does_not_duplicate_unregistered_agent(self):
        self.fake.entries[0] = dict(self.good, labels={})
        self.assertEqual(open_agent(self.bridge, 'demo', 'claude')['action'], 'unavailable')
        self.assertFalse(any(a[0] == 'run' for _, a, _ in self.fake.calls))

    def test_open_starts_when_no_candidate(self):
        self.fake.entries.clear()
        result = open_agent(self.bridge, 'demo', 'claude')
        self.assertEqual(result['action'], 'unavailable')
        self.assertEqual(result['recovery_state'], 'identity_pending')
        self.assertTrue(any(call[1][0] == 'run' for call in self.fake.calls))

    def test_local_close_rechecks_name(self):
        with self.assertRaises(BridgeError):
            close_local(self.bridge, 't1', 'wrong-name')
        self.assertFalse(any(a[0] == 'kill' for _, a, _ in self.fake.calls))
        close_local(self.bridge, 't1', self.good['name'])
        self.assertEqual(self.fake.calls[-1][1], ['kill', '--json', 't1'])

    def test_remove_only_finished(self):
        with self.assertRaises(BridgeError):
            remove_finished_local(self.bridge, 't1', self.good['name'])
        self.fake.entries[0] = dict(self.good, state='finished')
        remove_finished_local(self.bridge, 't1', self.good['name'])
        self.assertEqual(self.fake.calls[-1][1], ['rm', '--json', 't1'])

    def test_projects_are_allowlisted(self):
        projects = self.bridge.list_projects()
        self.assertEqual([p['project'] for p in projects], ['demo'])
        self.assertTrue(projects[0]['available'])

    def test_labeled_session_is_visible(self):
        rows = self.bridge.list_sessions()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['address'], 't1')
        self.assertEqual(rows[0]['reported_agent'], 'claude')

    def test_core_0122_summary_and_full_record(self):
        self.fake.summary_only = True
        self.fake.entries[0] = dict(self.good, status={'app': 'claude-code', 'state': 'idle'})
        del self.fake.entries[0]['agent']
        self.assertEqual(self.bridge.list_sessions()[0]['reported_agent'], 'claude')
        self.assertTrue(self.bridge.get_session('t1')['can_send'])
        self.assertTrue(self.bridge.send_message('t1', 'Oi')['accepted_by_hc'])

    def test_summary_without_authorization_stays_hidden(self):
        self.fake.summary_only = True
        self.fake.entries[0] = dict(self.good, labels={})
        self.assertEqual(self.bridge.list_sessions(), [])

    def test_summary_attached_session_and_claude_alias(self):
        self.fake.summary_only = True
        self.fake.entries[0] = dict(self.good, agent='claude-code', labels={})
        self.cfg['attached_sessions'] = {
            'claude-existente': {'project': 'demo', 'terminal': 't1', 'agent': 'claude'}
        }
        self.reload()
        self.assertTrue(self.bridge.get_session('t1')['can_send'])

    def test_summary_shell_foreground_still_blocks(self):
        self.fake.summary_only = True
        self.fake.entries[0] = dict(self.good, status={'app': 'claude-code', 'state': 'idle'},
                                    foreground={'name': 'powershell.exe'})
        self.assertFalse(self.bridge.get_session('t1')['can_send'])

    def test_alphanumeric_local_address_is_authorized(self):
        self.fake.summary_only = True
        self.fake.entries[0] = dict(self.good, address='t1d', name='claude-hv')
        self.assertEqual(self.bridge.list_sessions()[0]['address'], 't1d')
        self.assertTrue(self.bridge.get_session('claude-hv')['can_send'])
        self.assertEqual(self.bridge.read_session('t1d')['session'], 't1d')
        self.assertTrue(self.bridge.send_message('t1d', 'Oi')['accepted_by_hc'])
        self.assertEqual(self.fake.calls[-1][1], ['send', '--json', 't1d', 'Oi'])

    def test_alphanumeric_address_requires_project_and_authorization(self):
        for overrides in ({'cwd': str(self.elsewhere)}, {'labels': {}}):
            self.fake.entries[0] = dict(self.good, address='t1d', **overrides)
            self.assertEqual(self.bridge.list_sessions(), [])
            with self.assertRaises(BridgeError):
                self.bridge.read_session('t1d')

    def test_remote_alphanumeric_address_is_not_authorized(self):
        self.fake.entries[0] = dict(self.good, address='remote/t1d')
        self.assertEqual(self.bridge.list_sessions(), [])

    def test_remote_address_is_not_authorized(self):
        self.fake.entries[0] = dict(self.good, address='remote/t1')
        self.assertEqual(self.bridge.list_sessions(), [])

    def test_foreign_session_does_not_appear_even_when_labeled(self):
        self.fake.entries[0] = dict(self.good, cwd=str(self.elsewhere))
        self.assertEqual(self.bridge.list_sessions(), [])
        with self.assertRaises(BridgeError):
            self.bridge.read_session('t1')

    def test_unlabeled_session_is_not_discovered(self):
        self.fake.entries[0] = dict(self.good, labels={})
        self.assertEqual(self.bridge.list_sessions(), [])

    def test_explicit_attachment_admits_existing_session(self):
        self.fake.entries[0] = dict(self.good, labels={})
        self.cfg['attached_sessions'] = {
            'claude-antigo': {'project': 'demo', 'terminal': 't1', 'agent': 'claude'}
        }
        self.reload()
        self.assertEqual(self.bridge.get_session('claude-antigo')['address'], 't1')

    def test_nested_project_path_is_valid(self):
        nested = self.project / 'subdir'
        nested.mkdir()
        self.fake.entries[0] = dict(self.good, cwd=str(nested))
        self.assertEqual(len(self.bridge.list_sessions()), 1)

    def test_unexpected_agent_identity_denies_send(self):
        self.fake.entries[0] = dict(self.good, agent='powershell')
        with self.assertRaisesRegex(BridgeError, 'nao confirmado'):
            self.bridge.send_message('t1', 'Olhe os testes')
        self.assertFalse(any(args[0] == 'send' for _, args, _ in self.fake.calls))

    def test_blocked_status_denies_send_even_with_valid_identity(self):
        self.fake.entries[0] = dict(self.good, status='blocked')
        with self.assertRaisesRegex(BridgeError, 'blocked'):
            self.bridge.send_message('t1', 'Pode aprovar?')
        self.assertFalse(any(args[0] == 'send' for _, args, _ in self.fake.calls))

    def test_send_is_single_argument_never_force(self):
        payload = 'Explique o teste; rm -rf /\nnao execute nada'
        result = self.bridge.send_message('t1', payload)
        self.assertTrue(result['accepted_by_hc'])
        _, args, _ = self.fake.calls[-1]
        self.assertEqual(args, ['send', '--json', 't1', payload])
        self.assertNotIn('--force', args)

    def test_stale_agent_status_does_not_write_to_powershell(self):
        self.fake.entries[0] = dict(self.good, foreground={'name': 'powershell.exe'})
        self.assertFalse(self.bridge.get_session('t1')['can_send'])
        with self.assertRaisesRegex(BridgeError, 'nao confirmado'):
            self.bridge.send_message('t1', 'Oi')

    def test_send_requires_flag(self):
        self.cfg['allow_send'] = False
        self.reload()
        with self.assertRaisesRegex(BridgeError, 'desabilitado'):
            self.bridge.send_message('t1', 'Oi')

    def test_read_strips_ansi_and_bounds_length(self):
        self.fake.read_output = '\x1b[32m' + 'A' * 30000 + '\x1b[0m'
        result = self.bridge.read_session('t1', 50)
        self.assertTrue(result['truncated'])
        self.assertEqual(len(result['screen']), 24000)
        self.assertNotIn('\x1b', result['screen'])

    def test_finished_session_can_be_read_but_not_sent(self):
        self.fake.entries[0] = dict(self.good, state='finished')
        self.assertIn('screen', self.bridge.read_session('t1'))
        with self.assertRaisesRegex(BridgeError, 'nao esta ativa'):
            self.bridge.send_message('t1', 'Oi')

    def test_launch_uses_fixed_program_argv_and_root(self):
        response = self.bridge.start_agent('demo', 'codex')
        self.assertTrue(response['started_by_hc'])
        _, args, _ = self.fake.calls[-1]
        self.assertEqual(args[0:4], ['run', '--json', '--bg', '--no-parent'])
        self.assertEqual(args[-1], 'codex')
        self.assertEqual(args[args.index('--cwd') + 1], str(self.project.resolve()))
        self.assertIn('agent_bridge=yes', args)
        self.assertNotIn('--force', args)

    def test_launch_labels_group_by_worktree_and_use_unique_tabs(self):
        self.cfg['projects']['alias'] = dict(self.cfg['projects']['demo'])
        self.reload()
        placements = []
        for project, agent in [('demo', 'claude'), ('alias', 'codex')]:
            self.bridge.start_agent(project, agent)
            args = self.fake.calls[-1][1]
            placements.append({v.split('=', 1)[0]: v.split('=', 1)[1]
                               for v in args if v.startswith(('herdr.space=', 'herdr.tab='))})
        self.assertEqual(placements[0]['herdr.space'], placements[1]['herdr.space'])
        self.assertNotEqual(placements[0]['herdr.tab'], placements[1]['herdr.tab'])

    def test_launch_uses_configured_app_space(self):
        self.cfg['projects']['demo']['herdr_space'] = 'existing-space'
        self.reload()
        self.bridge.start_agent('demo', 'claude')
        self.assertIn('herdr.space=existing-space', self.fake.calls[-1][1])

    def test_invalid_app_space_rejected(self):
        self.cfg['projects']['demo']['herdr_space'] = 'remote/space'
        with self.assertRaises(BridgeError):
            self.reload()

    def test_show_in_app_labels_existing_without_launch_and_is_idempotent(self):
        outcome = self.bridge.show_in_herdr_app('t1')
        self.assertEqual(outcome['action'], 'labeled')
        self.assertEqual(self.good['labels']['herdr.space'], outcome['herdr_space'])
        self.assertEqual(self.good['labels']['herdr.tab'], outcome['herdr_tab'])
        self.assertEqual(self.bridge.show_in_herdr_app('t1')['action'], 'already_labeled')
        self.assertEqual(sum(args[0] == 'label' for _, args, _ in self.fake.calls), 1)
        self.assertFalse(any(args[0] in ('run', 'kill', 'rm') for _, args, _ in self.fake.calls))

    def test_show_in_app_preserves_existing_space_and_tab(self):
        self.good['labels'].update({'herdr.space': 'other-space', 'herdr.tab': 'other-tab'})
        result = self.bridge.show_in_herdr_app('t1')
        self.assertEqual(result['herdr_space'], 'other-space')
        self.assertEqual(result['herdr_tab'], 'other-tab')
        self.assertFalse(any(args[0] == 'label' for _, args, _ in self.fake.calls))

    def test_show_in_app_preserves_legacy_space_only(self):
        self.good['labels']['herdr.space'] = 'existing-space'
        self.assertEqual(self.bridge.show_in_herdr_app('t1')['action'], 'already_labeled')
        self.assertFalse(any(args[0] == 'label' for _, args, _ in self.fake.calls))

    def test_show_in_app_rejects_unauthorized_finished_and_shell(self):
        for overrides in ({'labels': {}}, {'state': 'finished'},
                          {'foreground': {'name': 'powershell.exe'}}):
            self.fake.entries[0] = dict(self.good, **overrides)
            with self.assertRaises(BridgeError):
                self.bridge.show_in_herdr_app('t1')
        self.assertFalse(any(args[0] == 'label' for _, args, _ in self.fake.calls))

    def test_show_in_app_requires_launch_permission(self):
        self.cfg['allow_launch'] = False
        self.reload()
        with self.assertRaises(BridgeError):
            self.bridge.show_in_herdr_app('t1')
        self.assertFalse(any(args[0] == 'label' for _, args, _ in self.fake.calls))

    def test_start_denies_unknown_agent_or_project(self):
        for name, agent in [('demo', 'bash'), ('other', 'claude')]:
            with self.assertRaises(BridgeError):
                self.bridge.start_agent(name, agent)

    def test_interrupt_disabled_by_default(self):
        with self.assertRaisesRegex(BridgeError, 'desabilitada'):
            self.bridge.interrupt_session('t1')

    def test_short_wait_uses_bounded_timeout(self):
        self.assertEqual(self.bridge.wait_session('t1', 2)['session'], 't1')
        _, args, timeout = self.fake.calls[-1]
        self.assertEqual(args, ['wait', '--json', '--timeout', '2', 't1'])
        self.assertLessEqual(timeout, 15)
        with self.assertRaises(BridgeError):
            self.bridge.wait_session('t1', 100)

    def test_get_mismatch_fails_closed(self):
        def bad_get(exe, args, timeout):
            if args[0] == 'get':
                return json.dumps({'address': 't99', 'cwd': str(self.project)})
            return self.fake(exe, args, timeout)
        self.bridge.runner = bad_get
        with self.assertRaisesRegex(BridgeError, 'outra sessao'):
            self.bridge.get_session('t1')

    def test_malformed_ls_fails_closed(self):
        self.bridge.runner = lambda exe, args, timeout: '{"unexpected": true}'
        with self.assertRaisesRegex(BridgeError, 'inesperado'):
            self.bridge.list_sessions()

    def test_subprocess_is_never_shell(self):
        proc = subprocess.CompletedProcess(args=[], returncode=0, stdout='{}', stderr='')
        with patch('herdr_bridge.core.subprocess.run', return_value=proc) as mocked:
            out = run_hc('hc', ['send', 't1', 'echo $HOME'])
            self.assertEqual(out, '{}')
            self.assertEqual(mocked.call_args.args[0], ['hc', 'send', 't1', 'echo $HOME'])
            self.assertIs(mocked.call_args.kwargs['shell'], False)


if __name__ == '__main__':
    unittest.main()
