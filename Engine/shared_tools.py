"""Portable MCP definitions, provisioned under Claude's native config lock.

Only mcpServers entries enter the registry. Identity, OAuth caches, approvals,
runtime and project settings remain owned by each native Claude profile.
"""
from __future__ import annotations
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
import uuid

from storage import RelayError, atomic_json, identifier, locked, read_json
from config_file import read_object, update_mcp_entry, UNSET


def config_path(store, account):
    account_id = identifier(account['id'])
    root = Path(account['configDir']).expanduser().resolve()
    expected = store.default if account.get('isDefault') else store.profiles / account_id
    if root != expected.resolve() or (account.get('isDefault') and account_id != 'default'):
        raise RelayError('This account’s tool configuration location needs review. No settings were replaced.')
    path = store.default.parent / '.claude.json' if account.get('isDefault') else root / '.claude.json'
    legacy = root / '.config.json'
    if legacy.exists() or legacy.is_symlink():
        if legacy.is_symlink() or not legacy.is_file():
            raise RelayError('Claude’s legacy configuration location needs review. No settings were replaced.')
        # The vendor prefers a nonempty legacy file; an empty one wins only
        # when the new file is missing. Never create a competing user config.
        if legacy.stat().st_size > 0 or not path.exists():
            path = legacy
    if path.is_symlink():
        raise RelayError('This account’s tool configuration is linked elsewhere. No settings were replaced.')
    return path


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        allow_nan=False, separators=(',', ':')).encode()).hexdigest()


def validate_definition(definition):
    if not isinstance(definition, dict) or len(json.dumps(definition, allow_nan=False)) > 131072:
        raise RelayError('The tool definition is missing or too large.')
    transport = definition.get('type', 'stdio')
    if transport == 'stdio':
        if not isinstance(definition.get('command'), str) or not definition['command'].strip() or 'url' in definition:
            raise RelayError('A local tool needs a command and valid argument list.')
        if not isinstance(definition.get('args', []), list) or any(not isinstance(x, str) for x in definition.get('args', [])):
            raise RelayError('A local tool needs a command and valid argument list.')
        if not isinstance(definition.get('env', {}), dict) or any(not isinstance(k, str) or not isinstance(v, str)
                for k, v in definition.get('env', {}).items()):
            raise RelayError('Tool environment values must be strings.')
    elif transport in {'http', 'streamable-http', 'sse', 'ws'}:
        if not isinstance(definition.get('url'), str) or not definition['url'].strip() or 'command' in definition:
            raise RelayError('A remote tool needs an explicit transport and address.')
    else:
        raise RelayError('This tool transport is owned by its host or is unsupported. Its configuration was kept.')
    return copy.deepcopy(definition)


def registry(store):
    value = read_json(store.root / 'shared-tools.json', {'version': 1, 'tools': {}, 'profiles': {}})
    if not isinstance(value, dict) or value.get('version') != 1 or not isinstance(value.get('tools'), dict) or not isinstance(value.get('profiles', {}), dict):
        raise RelayError('The shared tool registry needs review. No tool configuration was replaced.')
    for name, tool in value['tools'].items():
        identifier(name)
        if not isinstance(tool, dict) or tool.get('coordination', 'parallel') not in {'parallel', 'serial', 'browser'}:
            raise RelayError('The shared tool registry needs review. No tool configuration was replaced.')
        validate_definition(tool.get('definition'))
    return value


def _save(store, value):
    value['updatedAt'] = time.time()
    atomic_json(store.root / 'shared-tools.json', value)


def set_tool(store, name, definition, coordination='parallel', label=None):
    name = identifier(name)
    definition = validate_definition(definition)
    if coordination not in {'parallel', 'serial', 'browser'} or (coordination != 'parallel' and definition.get('type', 'stdio') != 'stdio'):
        raise RelayError('Coordinated tools currently require a local stdio server.')
    with locked(store.root / 'shared-tools.lock'):
        value = registry(store)
        enabled = value['tools'].get(name, {}).get('enabled', True)
        value['tools'][name] = {'definition': definition, 'enabled': enabled,
                               'coordination': coordination, 'label': str(label or name)[:80]}
        _save(store, value)


def set_enabled(store, name, enabled):
    with locked(store.root / 'shared-tools.lock'):
        value = registry(store)
        if name not in value['tools']:
            raise RelayError('This tool is no longer shared.')
        value['tools'][name]['enabled'] = enabled is True
        _save(store, value)


def _is_wrapper(store, definition):
    if not isinstance(definition, dict):
        return False
    args = definition.get('args', []) if isinstance(definition, dict) else []
    return (definition.get('command') == '/usr/bin/python3' and isinstance(args, list) and bool(args) and
            str(Path(args[0]).parent.parent) == str(store.root / 'integration') and
            Path(args[0]).name == 'tool_proxy.py')


def import_primary(store):
    return import_account(store)


def import_account(store, account_id=None):
    primary = store.account(account_id) if account_id else next((a for a in store.state()['accounts'] if a.get('isDefault')), None)
    if not primary:
        raise RelayError('Connect your original Claude account before sharing its tools.')
    data, _ = read_object(config_path(store, primary))
    servers = data.get('mcpServers', {})
    if not isinstance(servers, dict):
        raise RelayError('Claude’s user tool settings need review. No configuration was replaced.')
    with locked(store.root / 'shared-tools.lock'):
        value = registry(store)
        skipped = []
        for name, definition in servers.items():
            try:
                identifier(name)
                if _is_wrapper(store, definition):
                    if name not in value['tools']:
                        skipped.append(name)
                    continue
                definition = validate_definition(definition)
            except (RelayError, TypeError, ValueError):
                skipped.append(str(name)[:80])
                continue
            existing = value['tools'].get(name, {})
            value['tools'][name] = dict(existing, definition=definition,
                enabled=existing.get('enabled', True), coordination=existing.get('coordination', 'parallel'),
                label=existing.get('label', name))
        value['skippedNames'] = skipped
        _save(store, value)
    return status(store)


def emitted_definition(store, account, name, tool, integration=None):
    if tool.get('coordination', 'parallel') == 'parallel':
        return copy.deepcopy(tool['definition'])
    if integration is None:
        from integration import stage
        integration = stage(store)
    return {'type': 'stdio', 'command': '/usr/bin/python3', 'args': [str(integration / 'tool_proxy.py'),
            '--root', str(store.root), '--account', account['id'], '--server', name]}


def _apply_config_entry(store, account, name, definition, expected=UNSET):
    update_mcp_entry(store, config_path(store, account), account['id'], name, definition, expected)


def _provision(store, account, value, integration, replace_names=()):
    path = config_path(store, account)
    initial, _ = read_object(path)
    if not isinstance(initial, dict) or not isinstance(initial.get('mcpServers', {}), dict):
        raise RelayError('This account’s user tool settings need review. No configuration was replaced.')
    profile = value.setdefault('profiles', {}).setdefault(account['id'], {'tools': {}})
    manifest = profile.setdefault('tools', {})
    changed = False
    for name, tool in value['tools'].items():
        current = read_object(path)[0].get('mcpServers', {}).get(name)
        prior = manifest.get(name, {})
        current_hash = fingerprint(current) if current is not None else None
        enabled = tool.get('enabled', True)
        desired = emitted_definition(store, account, name, tool, integration) if enabled else None
        desired_hash = fingerprint(desired) if desired is not None else None
        was_managed = 'appliedHash' in prior
        if current is None and name not in replace_names and (prior.get('optedOut') or
                (was_managed and prior.get('appliedHash') and not prior.get('disabled'))):
            manifest[name] = dict(prior, optedOut=True)
            continue
        if current_hash == desired_hash:
            manifest[name] = {'appliedHash': desired_hash, 'disabled': not enabled}
            continue
        # A user edit belongs to that profile; never silently overwrite it.
        managed_current = was_managed and current_hash == prior.get('appliedHash')
        if current is None and was_managed and prior.get('appliedHash') and name not in replace_names:
            manifest[name] = dict(prior, optedOut=True)
            continue
        if prior.get('optedOut') and name not in replace_names:
            continue
        if current is not None and not managed_current and name not in replace_names:
            manifest[name] = dict(prior, conflict=True)
            continue
        _apply_config_entry(store, account, name, desired, expected=current)
        actual = read_json(path, {}).get('mcpServers', {}).get(name)
        if actual != desired:
            raise RelayError('Claude did not confirm the shared tool change. Try Sync again.')
        manifest[name] = {'appliedHash': desired_hash, 'disabled': not enabled}
        changed = True
    return changed


def provision_account(store, account, replace_names=()):
    if isinstance(account, str):
        account = store.account(account)
    if not account:
        raise RelayError('This account is no longer connected.')
    from integration import stage
    with locked(store.root / 'shared-tools.lock'):
        value = registry(store)
        integration = stage(store) if any(t.get('coordination') != 'parallel' for t in value['tools'].values()) else None
        try:
            _provision(store, account, value, integration, replace_names)
        finally:
            _save(store, value)
            if value['tools']:
                # Track actual definitions even after a partially completed
                # update. Ordinary Sync never advances an unchanged generation.
                generation = fingerprint(read_object(config_path(store, account))[0].get('mcpServers', {}))
                latest = store.account(account['id']) or {}
                if latest.get('toolsConfigurationGeneration') != generation:
                    configured_at = time.time()
                    store.mutate(lambda s: [a.update(toolsConfiguredAt=configured_at,
                        toolsConfigurationGeneration=generation) for a in s['accounts'] if a['id'] == account['id']])
    if account.get('toolSetupIssue'):
        store.mutate(lambda s: [a.pop('toolSetupIssue', None) for a in s['accounts'] if a['id'] == account['id']])
    return status(store)


def provision_all(store, replace_names=()):
    for account in store.state()['accounts']:
        provision_account(store, account, replace_names)
    return refresh_status(store)


def status(store):
    value = registry(store)
    accounts = store.state()['accounts']
    current = {}
    for account in accounts:
        try:
            servers = read_object(config_path(store, account))[0].get('mcpServers', {})
            current[account['id']] = servers if isinstance(servers, dict) else None
        except (RelayError, OSError):
            current[account['id']] = None
    reports = []
    for name, tool in value['tools'].items():
        configured, conflicts, opt_out = [], [], []
        for account in accounts:
            prior = value.get('profiles', {}).get(account['id'], {}).get('tools', {}).get(name, {})
            servers = current[account['id']]
            actual = servers.get(name) if isinstance(servers, dict) else None
            actual_hash = fingerprint(actual) if actual is not None else None
            if servers is None:
                conflicts.append(account['id'])
            elif actual is None and (prior.get('optedOut') or prior.get('appliedHash')):
                opt_out.append(account['id'])
            elif actual is not None and actual_hash != prior.get('appliedHash'):
                conflicts.append(account['id'])
            elif actual is not None and actual_hash == prior.get('appliedHash'):
                configured.append(account['id'])
        reports.append({'id': name, 'label': tool.get('label', name), 'enabled': tool.get('enabled', True),
            'transport': tool['definition'].get('type', 'stdio'), 'coordinated': tool.get('coordination', 'parallel') != 'parallel',
            'configuredAccountIds': configured, 'conflictAccountIds': conflicts, 'optOutAccountIds': opt_out})
    return {'version': 1, 'tools': sorted(reports, key=lambda r: (r['id'] != 'aside', r['label'].lower())),
            'accountCount': len(accounts), 'skippedNames': value.get('skippedNames', [])}


def refresh_status(store):
    try:
        report = status(store)
    except (RelayError, OSError):
        report = {'version': 1, 'tools': [], 'accountCount': len(store.state()['accounts']), 'skippedNames': [],
            'issue': 'The shared tool registry needs review. Existing tool configuration was kept intact.'}
    if store.state().get('sharedTools') != report:
        store.mutate(lambda state: state.update(sharedTools=report))
    return report


def install_browser_guidance(store):
    directory = store.default / 'skills' / 'relay-workspace'
    path = directory / 'SKILL.md'
    marker = '<!-- Managed by Claude Relay: shared workspace browser guidance -->'
    if path.exists() and marker not in path.read_text():
        raise RelayError('A different relay-workspace skill already exists. It was kept intact.')
    contents = '''---
name: relay-workspace
description: Continue browser work across Claude accounts managed by Relay. Use when browsing, using shared Aside, or resuming a conversation with browser tabs.
---
''' + marker + '''

Use the local `aside` MCP server for shared browser work, unless the user requests
another browser. Its `relay_browser_context` and `relay_browser_tabs` tools coordinate
conversation-owned tab IDs across account changes. An account-bound browser connector
does not participate in that coordination.

First verify that this session exposes the local Aside tools. If they are absent,
report that the session needs reconnecting. Do not repeatedly search unrelated
tools, substitute another browser, or claim that browser verification succeeded.

1. Call `relay_browser_context` before browser work. It returns remembered target IDs
   and whether the current conversation has verified portable context.
2. Relay keeps the verified conversation's Aside connection alive across account
   changes. Recheck the returned context, then use `attachBrowserTab(targetId)` for
   remembered tabs when needed. Rebuild missing variables or handles; do not assume
   that a browser restart or a changed tool definition preserves a REPL.
   If Aside reports `REPL session not found`, its client reconnects on the next
   call. Read the Relay context again and verify remembered IDs against
   `listBrowserTabs()` before rebuilding handles. Missing tabs or variables are
   state loss, not a successful handoff check. Do not replay a browser action
   without verifying its target and whether it already happened.
3. Use an existing tab only when it is the user's requested tab or belongs to this
   conversation. Otherwise create a new background tab. Never take over another
   conversation's tab or navigate a tab being used by the user.
4. After creating a tab, identify its target ID with `listBrowserTabs()` and remember
   it using `relay_browser_tabs`. Release a claim after intentionally closing its tab.
5. Unverified connections have temporary context. Do not infer session identity from
   the foreground window or claim that temporary context will survive a handoff.

Other shared MCP tools keep their normal interfaces and provider sign-in requirements.
Memory, instructions, files and saved transcripts share local roots; live processes,
remote connections and REPL variables do not move as files. Respect the user's
current instructions and preserve ongoing work when reconnecting.
'''
    if path.exists() and path.read_text() == contents:
        return
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = directory / ('.SKILL.' + uuid.uuid4().hex)
    try:
        with temporary.open('x') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def setup(store, aside_account='u0', source_account=None):
    """Explicit user action: adopt selected user tools and install shared Aside."""
    import_account(store, source_account)
    previous = registry(store)['tools'].get('aside', {})
    adopted = previous.get('definition') if previous.get('coordination', 'parallel') == 'parallel' else None
    binary = Path.home() / '.local/bin/aside'
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise RelayError('Install the Aside command-line tools from Aside Settings before sharing the browser.')
    if not isinstance(aside_account, str) or not aside_account or len(aside_account) > 80 or any(c.isspace() for c in aside_account):
        raise RelayError('Choose a valid local Aside account.')
    set_tool(store, 'aside', {'type': 'stdio', 'command': str(binary), 'args': ['--account', aside_account, 'mcp']},
             coordination='browser', label='Aside')
    install_browser_guidance(store)
    for account in store.state()['accounts']:
        current = read_object(config_path(store, account))[0].get('mcpServers', {}).get('aside')
        # Only the exact upstream definition explicitly adopted during first
        # setup can be converted. Normal Sync respects later edits/opt-outs.
        replace = {'aside'} if adopted is not None and current == adopted else ()
        provision_account(store, account, replace_names=replace)
    return refresh_status(store)


def upgrade_helpers(store):
    try:
        value = registry(store)
    except (RelayError, OSError):
        refresh_status(store)
        return
    if not any(t.get('enabled', True) and t.get('coordination', 'parallel') != 'parallel' for t in value['tools'].values()):
        return
    # Provision compares last-applied hashes before updating, preserving local
    # edits and opt-outs. Old helper directories stay valid for running workers.
    for account in store.state()['accounts']:
        try:
            provision_account(store, account)
        except (RelayError, OSError):
            store.mutate(lambda s: [a.update(toolSetupIssue='Sync shared tools in Relay Settings to finish setup.')
                for a in s['accounts'] if a['id'] == account['id']])
    refresh_status(store)
