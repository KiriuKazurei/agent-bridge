"""Native session discovery and explicit, durable DSH operations.

Discovery follows Magpie's native-store approach (see docs/SESSION_MIGRATION.md).
Only the DSH host creates/resumes sessions. Listing never starts an agent.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

from conductor.codex_status import _path
from conductor.errors import ConductorError
from conductor.session_transfer import read_session, TransferError

_cache = {}
_latest = {}
_cache_lock = threading.RLock()
_GENERATION = re.compile(r'^session(?:\.v(\d+))?\.jsonl(\.zstd)?$')
_REQUEST_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')


def _home(name):
    return _path(os.environ.get(name.upper() + '_HOME', Path.home() / ('.' + name)))


def _read_head(path):
    if path.name.endswith('.zstd'):
        try:
            from compression import zstd
        except ImportError:
            raise ValueError('zstd discovery requires Python 3.14 or a native host snapshot')
        return zstd.open(path, 'rb')
    return path.open('rb')


def _metadata(path, harness):
    """Cache by file identity/change time too, never solely by modification time."""
    stamp = path.stat()
    key = (str(path), stamp.st_ino, stamp.st_size, stamp.st_mtime_ns, stamp.st_ctime_ns)
    with _cache_lock:
        if key in _cache:
            return dict(_cache[key])
        previous = _latest.get(str(path))
    next_snapshot = None
    with _read_head(path) as stream:
        first = stream.readline(128 * 1024)
        if not first.endswith(b'\n'):
            raise ValueError('incomplete native header')
        head = json.loads(first)
        if harness == 'codex':
            if head.get('type') != 'session_meta':
                raise ValueError('not a Codex rollout')
            head = head['payload']
        elif head.get('type') != 'session':
            raise ValueError('not a DSH session')
        if not isinstance(head.get('id'), str) or not isinstance(head.get('cwd'), str):
            raise ValueError('missing native identity')
        result = {'harness': harness, 'session_id': head['id'], 'cwd': str(_path(head['cwd'])),
                  'path': str(path), 'title': '', 'state': 'unknown', 'source': harness + '_native_store',
                  'updated_at': stamp.st_mtime, 'archived': False, 'native_parent_session_id': head.get('parentSession'),
                  'format_version': head.get('version', head.get('cli_version')),
                  'bindable': not bool(head.get('delegationDepth') or head.get('origin') == 'subagent')}
        if harness == 'dsh':
            # Titles/progress are metadata. Do not deserialize message bodies.
            # Compressed logs are streamed with a hard decompressed read budget.
            if not path.name.endswith('.zstd'):
                stream.seek(max(stream.tell(), stamp.st_size - 1024 * 1024))
                if stream.tell() > len(first):
                    stream.readline(128 * 1024)
            raw = stream.read(1024 * 1024)
            for line in raw.splitlines():
                if not any(word in line for word in (b'"session/title"', b'"turn/start"', b'"turn/end"')):
                    continue
                try:
                    row = json.loads(line)
                    if row.get('type') == 'session/title':
                        result['title'] = str(row.get('data', {}).get('title', ''))[:256]
                    # A persisted open turn is not proof of a live process.
                    elif row.get('type') == 'turn/end':
                        result['state'] = 'idle'
                    elif row.get('type') == 'turn/start':
                        result['state'] = 'unknown'
                except (ValueError, AttributeError):
                    continue  # A writer's torn tail is retried after its stamp changes.
            if path.name.endswith('.zstd') and len(raw) >= 1024 * 1024:
                result['state'] = 'unknown'  # The unread tail may contain a newer turn.
        else:
            lifecycle, activity = None, None
            incremental = False
            if previous and previous['inode'] == stamp.st_ino and previous['cursor'] <= stamp.st_size and stamp.st_size - previous['cursor'] <= 8 * 1024 * 1024:
                stream.seek(max(0, previous['cursor'] - len(previous['footer'])))
                incremental = stream.read(len(previous['footer'])) == previous['footer']
            if incremental:
                stream.seek(previous['cursor']); lifecycle = previous['result'].get('_lifecycle')
                activity = {'time': previous['result'].get('last_native_event_at')} if previous['result'].get('last_native_event_at') else None
            else:
                stream.seek(max(len(first), stamp.st_size - 8 * 1024 * 1024))
                if stream.tell() > len(first):
                    stream.readline(128 * 1024)
            start = stream.tell(); raw = stream.read(8 * 1024 * 1024)
            complete = raw.rfind(b'\n') + 1
            for line in raw[:complete].splitlines():
                if b'"event_msg"' not in line:
                    continue
                try:
                    row = json.loads(line); payload = row.get('payload', {})
                    kind = payload.get('type')
                    if row.get('type') != 'event_msg' or kind not in {'task_started', 'task_complete', 'turn_aborted', 'item_completed'}:
                        continue
                    when = datetime.fromisoformat(row['timestamp'].replace('Z', '+00:00')).timestamp()
                    if when > time.time() + 1:
                        continue
                    current = {'kind': kind, 'turn_id': payload.get('turn_id'), 'time': when}
                    if kind != 'task_started' and lifecycle and current['turn_id'] != lifecycle['turn_id']:
                        continue
                    activity = current
                    if kind != 'item_completed':
                        lifecycle = current
                except (ValueError, TypeError, KeyError, AttributeError):
                    continue
            result['_lifecycle'] = lifecycle
            result['last_native_event_at'] = activity['time'] if activity else None
            result['updated_at'] = max(result['updated_at'], result['last_native_event_at'] or 0)
            cursor = start + complete
            stream.seek(max(0, cursor - 256))
            next_snapshot = {'inode': stamp.st_ino, 'cursor': cursor, 'footer': stream.read(min(256, cursor)), 'result': dict(result)}
    with _cache_lock:
        if len(_cache) >= 4096:
            _cache.clear()
            _latest.clear()
        _cache[key] = dict(result)
        if next_snapshot:
            _latest[str(path)] = next_snapshot
    return result


def discover_sessions(project, *, all_projects=False, limit=500):
    """Read native stores, including sessions never registered with Conductor."""
    project = _path(project)
    rows, warnings, seen = [], [], set()
    codex = _home('codex')

    def add(path, harness, extra=None):
        try:
            path = _path(path)
            if not path.is_relative_to(_home(harness)):
                return
            item = _metadata(path, harness)
            if extra and extra.get('session_id') != item['session_id']:
                return
            if extra:
                item.update(extra)
            lifecycle = item.pop('_lifecycle', None)
            if lifecycle:
                if lifecycle['kind'] in {'task_complete', 'turn_aborted'}:
                    item['state'] = 'idle' if lifecycle['kind'] == 'task_complete' else 'aborted'
                elif time.time() - (item.get('last_native_event_at') or 0) < 120:
                    item['state'] = 'working'
            if not all_projects and _path(item['cwd']) != project:
                return
            key = (harness, item['session_id'])
            if key in seen:
                return
            seen.add(key)
            item['key'] = harness + ':' + item['session_id']
            item['bindable'] = item['bindable'] and not item['archived'] and _path(item['cwd']) == project
            rows.append(item)
        except (OSError, ValueError, TypeError, KeyError):
            return

    databases = sorted(codex.glob('state_*.sqlite'), key=lambda p: int(p.stem.split('_')[-1]) if p.stem.split('_')[-1].isdigit() else -1, reverse=True)
    indexed = False
    for database in databases[:3]:
        try:
            with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True, timeout=0.2)) as db:
                db.row_factory = sqlite3.Row
                columns = {r[1] for r in db.execute('PRAGMA table_info(threads)')}
                fields = ['id', 'rollout_path', 'cwd'] + [c for c in ('title', 'updated_at', 'archived') if c in columns]
                if not {'id', 'rollout_path', 'cwd'} <= columns:
                    continue
                query = 'SELECT ' + ','.join(fields) + ' FROM threads'
                values = ()
                if not all_projects:
                    # Resolve verbatim Windows paths in Python; index conventions vary.
                    query += ' WHERE cwd IN (?, ?, ?)'
                    values = (str(project), str(project).replace('\\', '/'), '\\\\?\\' + str(project))
                query += ' ORDER BY updated_at DESC' if 'updated_at' in columns else ''
                for row in db.execute(query, values):
                    if len(rows) >= limit:
                        break
                    add(row['rollout_path'], 'codex', {'session_id': row['id'], 'title': str(row['title'] or '')[:256] if 'title' in columns else '',
                        'archived': bool(row['archived']) if 'archived' in columns else False})
            indexed = True
            break
        except (OSError, sqlite3.Error):
            warnings.append('Codex native index unavailable: ' + database.name)
    if not indexed:
        for root in (codex / 'sessions', codex / 'archived_sessions'):
            for path in root.glob('**/*.jsonl'):
                if len(rows) >= limit:
                    break
                add(path, 'codex')
    dsh = _home('dsh')
    for folder in (dsh / 'sessions').glob('*/*'):
        if len(rows) >= limit:
            break
        try:
            generations = [(int(m[1] or 0), path.stat().st_mtime_ns, path) for path in folder.iterdir()
                           if (m := _GENERATION.fullmatch(path.name))]
            if generations:
                add(max(generations)[2], 'dsh')
        except OSError:
            continue
    rows.sort(key=lambda item: item['updated_at'], reverse=True)
    return {'sessions': rows[:limit], 'checked_at': time.time(), 'project': str(project),
            'warnings': warnings, 'limited': len(rows) >= limit}


def _operation_root(gateway):
    root = gateway.registry.desktop.root / 'session-operations'
    if root.is_symlink() or not root.resolve().is_relative_to(gateway.registry.desktop.root.resolve()):
        raise ConductorError('operation_path_rejected', '会话操作目录不能重定向')
    root.mkdir(parents=True, exist_ok=True)
    return root


def _operation_id(value):
    if not isinstance(value, str) or not _REQUEST_ID.fullmatch(value):
        raise ValueError('invalid session operation request_id')
    return value


def _queue(gateway, request_id, payload):
    request_id = _operation_id(request_id)
    root = _operation_root(gateway)
    request = {'version': 1, 'request_id': request_id, 'cwd': str(gateway.context.project_path), **payload}
    canonical = json.dumps(request, ensure_ascii=False, sort_keys=True)
    if len(canonical.encode('utf-8')) > 16 * 1024 * 1024:
        raise ConductorError('import_too_large', '原生导入上限为 16 MiB；请使用离线交接包')
    with gateway.ledger.configuration_guard():
        # Intent survives the consumer's rename and process restarts.
        intent = root / (request_id + '.intent.json')
        if intent.exists():
            if json.loads(intent.read_text(encoding='utf-8')) != request:
                raise ConductorError('operation_conflict', '同一操作 ID 不能用于不同会话或配置')
        else:
            presence_path = gateway.registry.desktop.root / 'presence.json'
            if presence_path.exists():
                presence = json.loads(presence_path.read_text(encoding='utf-8'))
                age = time.time() - presence.get('updated_at', 0)
                if 0 <= age < 10 and not presence.get('stopping') and 'native_sessions.v1' not in presence.get('capabilities', []):
                    raise ConductorError('native_session_plugin_upgrade_required', 'DSH 仍加载旧版插件，请在 DSH 中重载 Conductor 插件后重试')
            with intent.open('x', encoding='utf-8') as stream:
                stream.write(canonical)
        paths = [root / (request_id + suffix) for suffix in ('.request.json', '.running.json', '.result.json')]
        if not any(path.exists() for path in paths):
            temporary = root / (request_id + '.new')
            temporary.write_text(canonical, encoding='utf-8')
            temporary.replace(paths[0])
    return operation_status(gateway, request_id)


def queue_import(gateway, *, source_path, expected_sha256, request_id):
    _operation_id(request_id)
    try:
        # Check the fingerprint before parsing, so changes do not become parse errors.
        path = Path(source_path)
        if not path.is_absolute() or path.stat().st_size > 64 * 1024 * 1024:
            raise ValueError('invalid source path or size')
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha256:
            raise ConductorError('source_changed', '源会话已变化，请重新预览')
        bundle = read_session(path, harness='codex')
        if bundle['source']['sha256'] != expected_sha256:
            raise ConductorError('source_changed', '源会话已变化，请重新预览')
    except (OSError, TransferError) as exc:
        raise ConductorError('session_transfer_invalid', str(exc)) from exc
    target_id = 'session-conductor-' + hashlib.sha256((str(gateway.context.project_path) + bundle['source']['sha256']).encode()).hexdigest()[:32]
    return _queue(gateway, request_id, {'operation': 'import_codex', 'native_session_id': target_id,
        'source': bundle['source'], 'messages': bundle['messages'], 'warnings': bundle['warnings'],
        'title': 'Codex · ' + bundle['source']['session_id'][:80]})


def queue_bridge(gateway, *, request_id, codex_session_id, dsh_session_id, provider, model, expected_revision):
    _operation_id(request_id)
    if not all(isinstance(v, str) and v and len(v) <= 1024 for v in (codex_session_id, dsh_session_id, provider, model, expected_revision)):
        raise ValueError('select Codex, DSH, provider and model')
    payload = {'operation': 'bridge', 'native_session_id': dsh_session_id, 'codex_session_id': codex_session_id,
               'provider': provider, 'model': model, 'expected_revision': expected_revision}
    if (_operation_root(gateway) / (request_id + '.intent.json')).exists():
        return _queue(gateway, request_id, payload)
    candidates = discover_sessions(gateway.context.project_path)['sessions']
    for harness, sid in (('codex', codex_session_id), ('dsh', dsh_session_id)):
        if not any(item['harness'] == harness and item['session_id'] == sid and item['bindable'] for item in candidates):
            raise ConductorError('session_not_bindable', '所选原生会话不存在、已归档、属于子 Agent 或不在当前项目')
    gateway._assert_quiescent()
    from conductor.config import config_revision
    if expected_revision != config_revision(gateway.ledger.root / 'config.toml'):
        raise ConductorError('config_stale', '配置已变化，请刷新后重新选择')
    return _queue(gateway, request_id, payload)


def operation_status(gateway, request_id, *, apply_bridge=False):
    root = _operation_root(gateway)
    request_id = _operation_id(request_id)
    intent = root / (request_id + '.intent.json')
    if not intent.exists():
        raise ConductorError('operation_missing', '未找到会话操作')
    request = json.loads(intent.read_text(encoding='utf-8'))
    result_path = root / (request_id + '.result.json')
    result = json.loads(result_path.read_text(encoding='utf-8')) if result_path.exists() else {
        'status': 'pending' if (root / (request_id + '.running.json')).exists() else 'queued'}
    if result.get('request_id', request_id) != request_id or result.get('native_session_id', request['native_session_id']) != request['native_session_id']:
        raise ConductorError('operation_identity_mismatch', '原生回执与会话操作不匹配')
    if result.get('status') == 'completed' and (result.get('native_verified') is not True or result.get('native_readback') is not True):
        raise ConductorError('native_readback_missing', '原生回执缺少持久化回读证据；操作尚未确认')
    if result.get('status') == 'completed' and request['operation'] == 'import_codex' and result.get('source_sha256') != request['source']['sha256']:
        raise ConductorError('native_source_mismatch', '原生导入回执的源指纹不匹配')
    if result.get('status') == 'completed' and request['operation'] == 'bridge' and apply_bridge:
        _apply_bridge(gateway, request)
        # Existing supervisors reload the project worker at a call boundary so
        # the selected chat can use its new route without a manual config reload.
        from conductor.runtime import request_project_restart
        request_project_restart(gateway.context.project_path, 'session-bridge-' + hashlib.sha256(request_id.encode()).hexdigest()[:32])
        applied = root / (request_id + '.applied.json')
        applied.write_text(json.dumps({'bridge_saved': True, 'controller_reload_requested': True}), encoding='utf-8')
        result['bridge_saved'] = True
        result['controller_reload_requested'] = True
    return {'request_id': request_id, 'operation': request['operation'], 'native_session_id': request['native_session_id'],
            'automatic_execution': False, **result}


def _apply_bridge(gateway, request):
    from conductor.config import config_revision, load_or_create_config, patch_config
    path = gateway.ledger.root / 'config.toml'
    marker = gateway.ledger.root / 'session-bridge.json'
    applied = _operation_root(gateway) / (request['request_id'] + '.applied.json')
    with gateway.ledger.configuration_guard():
        if applied.exists():
            return
        saved = json.loads(marker.read_text(encoding='utf-8')) if marker.exists() else {}
        fresh = load_or_create_config(path)
        desired = {'dsh_session_id': request['native_session_id'], 'dsh_provider': request['provider'], 'dsh_model': request['model']}
        route_matches = all(getattr(fresh, key) == value for key, value in desired.items())
        if saved.get('request_id') == request['request_id'] and route_matches:
            gateway.config.__dict__.update(fresh.__dict__)
            applied.write_text(json.dumps({'bridge_saved': True}), encoding='utf-8')
            return
        gateway._assert_quiescent()
        if config_revision(path) != request['expected_revision'] and not route_matches:
            raise ConductorError('config_stale', '配置在恢复期间变化，请刷新后重新桥接')
        if not route_matches:
            patch_config(path, desired)
        fresh = load_or_create_config(path)
        gateway.config.__dict__.update(fresh.__dict__)
        temp = marker.with_suffix('.new')
        temp.write_text(json.dumps({k: request[k] for k in ('request_id', 'codex_session_id', 'native_session_id', 'provider', 'model')}, ensure_ascii=False), encoding='utf-8')
        temp.replace(marker)
        applied.write_text(json.dumps({'bridge_saved': True}), encoding='utf-8')


def reconcile_session_operations(gateway):
    """Finish explicitly authorized bridges even after their dialog has closed."""
    root = gateway.registry.desktop.root / 'session-operations'
    if not root.is_dir():
        return
    for result in sorted(root.glob('*.result.json'), key=lambda p: p.stat().st_mtime)[-50:]:
        request_id = result.name.removesuffix('.result.json')
        applied = root / (request_id + '.applied.json')
        if (applied.exists() and json.loads(applied.read_text(encoding='utf-8')).get('controller_reload_requested')) or (root / (request_id + '.apply-error.json')).exists():
            continue
        receipt = json.loads(result.read_text(encoding='utf-8'))
        if receipt.get('status') != 'completed' or receipt.get('operation') != 'bridge':
            continue
        try:
            operation_status(gateway, request_id, apply_bridge=True)
        except ConductorError as exc:
            (root / (request_id + '.apply-error.json')).write_text(json.dumps(exc.to_dict(), ensure_ascii=False), encoding='utf-8')
