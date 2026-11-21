import json
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Engine'))
from storage import Store, RelayError, atomic_json, read_json
import shared_tools as tools


class SharedToolsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.store = Store(self.base / 'relay', self.base / '.claude')
        self.store.initialize()
        self.store.default.mkdir()
        self.primary = {'id': 'default', 'isDefault': True, 'configDir': str(self.store.default)}
        self.store.mutate(lambda s: s.update(accounts=[self.primary]))
        self.primary_path = self.base / '.claude.json'
        atomic_json(self.primary_path, {'oauthAccount': {'accountUuid': 'private-primary'},
            'projects': {'/private/project': {'allowedTools': ['Read']}}, 'theme': 'dark',
            'mcpServers': {'docs': {'type': 'http', 'url': 'https://example.com/mcp',
                                   'headers': {'Authorization': 'private-token'}}}})
        self.writes = []
        self.native_writer = tools._apply_config_entry
        self.writer = patch.object(tools, '_apply_config_entry', side_effect=self.apply)
        self.writer.start()

    def tearDown(self):
        self.writer.stop()
        self.temp.cleanup()

    def apply(self, store, account, name, definition, expected=tools.UNSET):
        self.native_writer(store, account, name, definition, expected=expected)
        self.writes.append((account['id'], name))

    def add_account(self, name):
        root = self.store.prepare_profile(name)
        account = {'id': name, 'configDir': str(root), 'isDefault': False}
        self.store.mutate(lambda s: s['accounts'].append(account))
        return account

    def test_five_accounts_get_user_tools_without_identity_or_project_changes(self):
        accounts = [self.primary] + [self.add_account('extra' + str(i)) for i in range(4)]
        for a in accounts[1:]:
            path = tools.config_path(self.store, a)
            data = read_json(path, {})
            data['oauthAccount'] = {'accountUuid': a['id']}
            atomic_json(path, data)
        before = {a['id']: read_json(tools.config_path(self.store, a)) for a in accounts}
        tools.import_primary(self.store)
        tools.provision_all(self.store)
        for a in accounts:
            actual = read_json(tools.config_path(self.store, a))
            self.assertEqual(actual['mcpServers']['docs']['headers']['Authorization'], 'private-token')
            for key in before[a['id']]:
                if key != 'mcpServers':
                    self.assertEqual(actual[key], before[a['id']][key])

    def test_default_global_config_is_outside_config_directory(self):
        self.assertEqual(tools.config_path(self.store, self.primary), self.primary_path.resolve())
        tools.import_primary(self.store)
        self.assertFalse((self.store.default / '.claude.json').exists())

    def test_tools_can_be_imported_from_any_account_without_identity(self):
        account = self.add_account('extra')
        atomic_json(tools.config_path(self.store, account), {'oauthAccount': {'accountUuid': 'private'},
            'mcpServers': {'extra-tool': {'command': '/local/tool', 'args': ['serve']}}})
        tools.import_account(self.store, 'extra')
        tools.provision_all(self.store)
        self.assertIn('extra-tool', read_json(self.primary_path)['mcpServers'])
        self.assertEqual(read_json(self.primary_path)['oauthAccount']['accountUuid'], 'private-primary')

    def test_managed_browser_guidance_is_shared_and_preserves_an_independent_skill(self):
        account = self.add_account('extra')
        tools.install_browser_guidance(self.store)
        path = self.store.default / 'skills/relay-workspace/SKILL.md'
        self.assertTrue((Path(account['configDir']) / 'skills/relay-workspace/SKILL.md').samefile(path))
        self.assertIn('relay_browser_context', path.read_text())
        before = path.stat().st_mtime_ns
        tools.install_browser_guidance(self.store)
        self.assertEqual(path.stat().st_mtime_ns, before)
        path.write_text('Keep this independent skill')
        with self.assertRaises(RelayError):
            tools.install_browser_guidance(self.store)
        self.assertEqual(path.read_text(), 'Keep this independent skill')

    def test_independent_destination_definition_is_preserved(self):
        account = self.add_account('extra')
        path = tools.config_path(self.store, account)
        atomic_json(path, {'oauthAccount': {'accountUuid': 'keep'}, 'mcpServers': {
            'docs': {'type': 'http', 'url': 'https://independent.example/mcp'}}})
        tools.import_primary(self.store)
        tools.provision_all(self.store)
        self.assertEqual(read_json(path)['mcpServers']['docs']['url'], 'https://independent.example/mcp')
        status = tools.status(self.store)
        self.assertEqual(status['tools'][0]['conflictAccountIds'], ['extra'])

    def test_registry_update_changes_only_unchanged_managed_entries(self):
        a, b = self.add_account('a'), self.add_account('b')
        tools.import_primary(self.store)
        tools.provision_all(self.store)
        data = read_json(tools.config_path(self.store, b))
        data['mcpServers']['docs']['url'] = 'https://custom.example/mcp'
        atomic_json(tools.config_path(self.store, b), data)
        tools.set_tool(self.store, 'docs', {'type': 'http', 'url': 'https://updated.example/mcp'})
        tools.provision_all(self.store)
        self.assertEqual(read_json(tools.config_path(self.store, a))['mcpServers']['docs']['url'], 'https://updated.example/mcp')
        self.assertEqual(read_json(tools.config_path(self.store, b))['mcpServers']['docs']['url'], 'https://custom.example/mcp')

    def test_deleted_managed_tool_is_not_silently_resurrected(self):
        account = self.add_account('extra')
        tools.import_primary(self.store)
        tools.provision_all(self.store)
        path = tools.config_path(self.store, account)
        data = read_json(path)
        del data['mcpServers']['docs']
        atomic_json(path, data)
        tools.provision_all(self.store)
        self.assertNotIn('docs', read_json(path)['mcpServers'])
        self.assertIn('extra', tools.status(self.store)['tools'][0]['optOutAccountIds'])

    def test_future_account_inherits_registry_and_repeated_sync_does_not_write(self):
        tools.import_primary(self.store)
        tools.provision_all(self.store)
        account = self.add_account('future')
        tools.provision_account(self.store, account)
        self.assertIn('docs', read_json(tools.config_path(self.store, account))['mcpServers'])
        count = len(self.writes)
        configured_at = self.store.account('future').get('toolsConfiguredAt')
        tools.provision_all(self.store)
        self.assertEqual(len(self.writes), count)
        self.assertEqual(self.store.account('future').get('toolsConfiguredAt'), configured_at)

    def test_disabled_entry_removes_only_owned_unchanged_definitions(self):
        a, b = self.add_account('a'), self.add_account('b')
        tools.import_primary(self.store)
        tools.provision_all(self.store)
        data = read_json(tools.config_path(self.store, b))
        data['mcpServers']['docs']['url'] = 'https://custom.example/mcp'
        atomic_json(tools.config_path(self.store, b), data)
        tools.set_enabled(self.store, 'docs', False)
        tools.provision_all(self.store)
        self.assertNotIn('docs', read_json(tools.config_path(self.store, a))['mcpServers'])
        self.assertIn('docs', read_json(tools.config_path(self.store, b))['mcpServers'])
        tools.set_enabled(self.store, 'docs', True)
        tools.provision_all(self.store)
        self.assertIn('docs', read_json(tools.config_path(self.store, a))['mcpServers'])

    def test_aside_wraps_once_and_uses_immutable_helper(self):
        tools.set_tool(self.store, 'aside', {'command': '/local/aside', 'args': ['--account', 'u0', 'mcp']}, coordination='browser')
        tools.provision_all(self.store)
        first = read_json(self.primary_path)['mcpServers']['aside']
        self.assertEqual(first['command'], '/usr/bin/python3')
        self.assertTrue(Path(first['args'][0]).is_file())
        self.assertIn('integration', first['args'][0])
        self.assertIn('--account', first['args'])
        tools.import_primary(self.store)
        tools.provision_all(self.store)
        self.assertEqual(first, read_json(self.primary_path)['mcpServers']['aside'])
        self.assertEqual(tools.registry(self.store)['tools']['aside']['definition']['command'], '/local/aside')

    def test_status_never_contains_secrets_urls_args_or_identity(self):
        tools.import_primary(self.store)
        tools.provision_all(self.store)
        report = json.dumps(tools.status(self.store))
        for private in ('private-token', 'example.com', 'private-primary', 'Authorization', 'headers', 'definition'):
            self.assertNotIn(private, report)

    def test_unsupported_or_malformed_transport_does_not_enter_registry(self):
        for definition in ({'type': 'sdk', 'name': 'host-owned'}, {'url': 'https://example.com'},
                           {'command': 'aside', 'args': 'mcp'}, {'type': 'http', 'url': 4}):
            with self.assertRaises(RelayError):
                tools.set_tool(self.store, 'bad', definition)
        self.assertEqual(tools.registry(self.store)['tools'], {})

    def test_all_supported_transports_preserve_provider_configuration(self):
        for transport in ('http', 'streamable-http', 'sse', 'ws'):
            definition = {'type': transport, 'url': 'https://example.com/mcp',
                          'oauth': {'clientId': 'public-client'}, 'headersHelper': '/local/helper'}
            tools.set_tool(self.store, transport, definition)
        tools.provision_all(self.store)
        self.assertEqual(len(read_json(self.primary_path)['mcpServers']), 5)

    def test_corrupt_registry_or_user_config_is_not_replaced(self):
        tools.import_primary(self.store)
        self.primary_path.write_text('{broken')
        with self.assertRaises(RelayError):
            tools.provision_all(self.store)
        self.assertEqual(self.primary_path.read_text(), '{broken')

    def test_relocated_profile_is_never_written(self):
        account = self.add_account('extra')
        account['configDir'] = str(self.base / 'foreign')
        self.store.mutate(lambda s: s['accounts'][-1].update(configDir=account['configDir']))
        tools.import_primary(self.store)
        with self.assertRaises(RelayError):
            tools.provision_account(self.store, account)
        self.assertFalse((self.base / 'foreign').exists())

    def test_failed_native_write_is_not_recorded_as_applied(self):
        self.add_account('extra')
        tools.import_primary(self.store)
        with patch.object(tools, '_apply_config_entry', side_effect=RelayError('write did not finish')):
            with self.assertRaises(RelayError):
                tools.provision_all(self.store)
        self.assertNotIn('docs', tools.registry(self.store).get('profiles', {}).get('extra', {}).get('tools', {}))

    def test_user_config_backup_is_private_and_saved_before_mutation(self):
        account = self.add_account('extra')
        before = read_json(tools.config_path(self.store, account))
        tools.import_primary(self.store)
        tools.provision_all(self.store)
        backups = list((self.store.root / 'tools' / 'backups' / 'extra').glob('*.json'))
        self.assertTrue(backups)
        self.assertEqual(read_json(backups[0]), before)
        self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)

    def test_config_link_to_another_account_is_not_followed(self):
        account = self.add_account('extra')
        path = tools.config_path(self.store, account)
        path.unlink()
        path.symlink_to(self.primary_path)
        with self.assertRaises(RelayError):
            tools.config_path(self.store, account)

    def test_config_entry_update_preserves_provider_stores_and_unrelated_state(self):
        before = read_json(self.primary_path)
        desired = {'type': 'http', 'url': 'https://updated.example/mcp'}
        private = self.store.default / '.credentials.json'
        private.write_bytes(b'test-provider-oauth-cache')
        with patch('config_file.os.system', side_effect=AssertionError('No external CLI calls')):
            self.native_writer(self.store, self.primary, 'docs', desired, expected=before['mcpServers']['docs'])
        after = read_json(self.primary_path)
        self.assertEqual(after['mcpServers']['docs'], desired)
        self.assertEqual({k:v for k,v in after.items() if k != 'mcpServers'}, {k:v for k,v in before.items() if k != 'mcpServers'})
        self.assertEqual(private.read_bytes(), b'test-provider-oauth-cache')
        self.assertFalse(Path(str(self.primary_path) + '.lock').exists())

    def test_config_writer_rejects_a_concurrent_definition(self):
        desired = {'type': 'http', 'url': 'https://updated.example/mcp'}
        concurrent = {'type': 'http', 'url': 'https://independent.example/mcp'}
        self.apply(self.store, self.primary, 'docs', concurrent)
        with self.assertRaises(RelayError):
            self.native_writer(self.store, self.primary, 'docs', desired, expected=None)
        self.assertEqual(read_json(self.primary_path)['mcpServers']['docs'], concurrent)

    def test_opt_out_survives_global_disable_and_reenable(self):
        account = self.add_account('extra')
        tools.import_primary(self.store)
        tools.provision_all(self.store)
        path = tools.config_path(self.store, account)
        data = read_json(path); del data['mcpServers']['docs']; atomic_json(path, data)
        tools.set_enabled(self.store, 'docs', False)
        tools.provision_all(self.store)
        tools.set_enabled(self.store, 'docs', True)
        tools.provision_all(self.store)
        self.assertNotIn('docs', read_json(path)['mcpServers'])

    def test_status_reflects_external_changes_without_reprovisioning(self):
        account = self.add_account('extra')
        tools.import_primary(self.store); tools.provision_all(self.store)
        path = tools.config_path(self.store, account)
        data = read_json(path); del data['mcpServers']['docs']; atomic_json(path, data)
        report = tools.status(self.store)['tools'][0]
        self.assertNotIn('extra', report['configuredAccountIds'])
        self.assertIn('extra', report['optOutAccountIds'])

    def test_native_legacy_config_selector_is_honored_without_competing_files(self):
        legacy = self.store.default / '.config.json'
        atomic_json(legacy, {'mcpServers': {'legacy': {'command': '/local/legacy'}}})
        self.assertEqual(tools.config_path(self.store, self.primary), legacy.resolve())
        tools.import_primary(self.store)
        self.assertIn('legacy', tools.registry(self.store)['tools'])
        self.assertNotIn('docs', tools.registry(self.store)['tools'])

    def test_normal_aside_sync_preserves_local_removal_edit_and_global_disable(self):
        account = self.add_account('extra')
        binary = self.base / '.local/bin/aside'
        binary.parent.mkdir(parents=True); binary.write_text('test only'); binary.chmod(0o755)
        with patch.object(tools.Path, 'home', return_value=self.base):
            tools.setup(self.store)
            path = tools.config_path(self.store, account)
            data = read_json(path); del data['mcpServers']['aside']; atomic_json(path, data)
            tools.setup(self.store)
            self.assertNotIn('aside', read_json(path)['mcpServers'])
            custom = {'command': '/local/custom-aside', 'args': ['mcp']}
            data = read_json(path); data['mcpServers']['aside'] = custom; atomic_json(path, data)
            tools.setup(self.store)
            self.assertEqual(read_json(path)['mcpServers']['aside'], custom)
            tools.set_enabled(self.store, 'aside', False); tools.provision_all(self.store)
            tools.setup(self.store)
            self.assertFalse(tools.registry(self.store)['tools']['aside']['enabled'])

    def test_app_update_upgrades_managed_helpers_without_touching_old_workers(self):
        tools.set_tool(self.store, 'aside', {'command': '/local/aside', 'args': ['mcp']}, coordination='browser')
        old, new = self.store.root / 'integration/old', self.store.root / 'integration/new'
        old.mkdir(parents=True); new.mkdir(parents=True)
        (old / 'tool_proxy.py').write_text('old worker')
        (new / 'tool_proxy.py').write_text('new worker')
        with patch('integration.stage', return_value=old):
            tools.provision_all(self.store)
        with patch('integration.stage', return_value=new):
            tools.upgrade_helpers(self.store)
        self.assertEqual(read_json(self.primary_path)['mcpServers']['aside']['args'][0], str(new / 'tool_proxy.py'))
        self.assertEqual((old / 'tool_proxy.py').read_text(), 'old worker')

    def test_startup_remains_available_when_optional_tool_upgrade_fails(self):
        tools.set_tool(self.store, 'aside', {'command': '/local/aside'}, coordination='browser')
        tools.provision_all(self.store)
        self.primary_path.write_text('{invalid-native-config')
        tools.upgrade_helpers(self.store)
        self.assertTrue(self.store.account('default')['toolSetupIssue'])
        self.assertEqual(self.primary_path.read_text(), '{invalid-native-config')
        self.assertEqual(len(self.store.state()['accounts']), 1)
        (self.store.root / 'shared-tools.json').write_text('{invalid-registry')
        tools.upgrade_helpers(self.store)
        self.assertTrue(self.store.state()['sharedTools']['issue'])


if __name__ == '__main__':
    unittest.main()
