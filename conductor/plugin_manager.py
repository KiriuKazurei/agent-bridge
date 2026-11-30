"""Offline, transactional management of the Conductor-owned DSH package only."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import uuid

PLUGIN = 'conductor-dsh'
SOURCE = Path(__file__).resolve().parent.parent / 'plugins' / PLUGIN
if not SOURCE.is_dir():
    SOURCE = Path(sys.prefix) / 'share/conductor' / PLUGIN
MARKER = re.compile(r'# BEGIN conductor-dsh activation\r?\n[\s\S]*?# END conductor-dsh activation\r?\n?')


def _safe(path, recursive=False):
    # Check ancestors as well as descendants, including Windows junctions.
    for entry in [path, *path.parents]:
        if entry.is_symlink() or (hasattr(entry, 'is_junction') and entry.is_junction()):
            raise ValueError(f'拒绝重定向路径：{entry}')
    if recursive and path.is_dir():
        for entry in path.iterdir():
            _safe(entry, recursive=True)


def _atomic_write(path, data):
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.new')
    with temporary.open('xb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def _json(path, value):
    _atomic_write(path, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))


def _copy(source, destination):
    _safe(source, recursive=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        shutil.copytree(source, destination, ignore=shutil.ignore_patterns('.verify-install.json', 'node_modules') if source == SOURCE else None)
    else:
        shutil.copy2(source, destination)


def _hashes(folder):
    return {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.rglob('*') if p.is_file() and p.name != 'receipt.json'}


def _drained(projects):
    checked = set()
    while projects:
        project = Path(projects.pop()).resolve()
        if project in checked:
            continue
        checked.add(project)
        mailbox = project / '.conductor/dsh'
        presence = mailbox / 'presence.json'
        if presence.exists():
            projects.extend(json.loads(presence.read_text(encoding='utf-8')).get('projects', []))
        for request in mailbox.glob('*.request.json'):
            raise ValueError(f'任务尚未排空：{request.name}')
        for state_path in {*mailbox.glob('*.state.json'),
                           *(p.with_name(p.name.replace('.running.json', '.state.json')) for p in mailbox.glob('*.running.json'))}:
            state = json.loads(state_path.read_text(encoding='utf-8')) if state_path.exists() else {}
            if state.get('status') not in {'completed', 'failed', 'cancelled'} or state.get('drained') is False:
                raise ValueError(f'任务尚未排空：{state_path.name}')


def inventory():
    home = Path(os.environ.get('DSH_HOME', Path.home() / '.dsh'))
    profiles = home / 'profiles'
    items = []
    for profile in sorted(profiles.iterdir()) if profiles.is_dir() else []:
        if not (profile / 'package.json').is_file():
            continue
        try:
            data = json.loads((profile / 'package.json').read_text(encoding='utf-8-sig'))
            package = profile / 'node_modules' / PLUGIN / 'package.json'
            installed = json.loads(package.read_text(encoding='utf-8')) if package.is_file() else {}
            items.append({'profile': str(profile), 'name': profile.name, 'version': installed.get('version'),
                          'installed': bool(installed), 'registered': PLUGIN in data.get('dsh', {}).get('profile', {}).get('bundles', []),
                          'recovery_pending': (profile / '.plugin-manager/conductor-pending.json').exists()})
        except (OSError, ValueError) as error:
            items.append({'profile': str(profile), 'name': profile.name, 'error': str(error)})
    return {'plugins': items, 'available_version': json.loads((SOURCE / 'package.json').read_text())['version']}


def _restore(profile, backup, receipt):
    if _hashes(backup) != receipt['hashes']:
        raise ValueError('备份校验失败，保留现场，未覆盖当前文件')
    quarantine = profile / '.plugin-manager' / ('conductor-failed-' + uuid.uuid4().hex)
    quarantine.mkdir()
    for relative in receipt['paths']:
        target = profile / relative
        if Path(relative).is_absolute() or '..' in Path(relative).parts or relative not in {'package.json', 'cordis.patch.yml', str(Path('node_modules') / PLUGIN)} and not re.fullmatch(r'plugin-packages[\\/]conductor-dsh-[\w.-]+', relative):
            raise ValueError('备份路径异常')
        _safe(target, recursive=True)
        if target.exists():
            held = quarantine / relative
            held.parent.mkdir(parents=True, exist_ok=True)
            target.rename(held)
        saved = backup / relative
        if saved.exists():
            _copy(saved, target)
    return str(quarantine)


def manage(profile, project, action):
    if action not in {'install', 'remove', 'recover'}:
        raise ValueError('未知插件操作')
    profile, project = Path(profile), Path(project)
    if not profile.is_absolute() or not project.is_absolute():
        raise ValueError('需要绝对路径')
    _safe(profile)
    manager = profile / '.plugin-manager'
    _safe(manager)
    manager.mkdir(exist_ok=True)
    lock = manager / 'conductor-operation.lock'
    _safe(lock)
    # OS advisory lock is released even if the process crashes. The file is retained.
    with lock.open('a+b') as stream:
        if stream.tell() == 0:
            stream.write(b'0'); stream.flush()
        stream.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _manage_locked(profile, project, action)


def _manage_locked(profile, project, action):
    manager = profile / '.plugin-manager'
    pending = manager / 'conductor-pending.json'
    if pending.exists():
        _safe(pending)
        record = json.loads(pending.read_text(encoding='utf-8'))
        if not re.fullmatch(r'[a-f0-9]{32}', record['backup_id']):
            raise ValueError('恢复记录异常')
        backup = manager / 'conductor-backups' / record['backup_id']
        _safe(backup)
        receipt = json.loads((backup / 'receipt.json').read_text(encoding='utf-8'))
        _drained([str(project), *receipt.get('projects', [])])
        quarantine = _restore(profile, backup, receipt)
        pending.unlink()
        return {'ok': False, 'restored': True, 'backup': str(backup), 'quarantine': quarantine,
                'message': '上次操作中断，已恢复备份。请重新执行本次操作。'}
    if action == 'recover':
        return {'ok': True, 'message': '没有待恢复的操作'}
    manifest = json.loads((profile / 'package.json').read_text(encoding='utf-8-sig'))
    bundles = manifest.get('dsh', {}).get('profile', {}).get('bundles')
    if not isinstance(bundles, list):
        raise ValueError('不是有效的 DSH profile')
    patch = (profile / 'cordis.patch.yml').read_text(encoding='utf-8')
    projects = [str(project)]
    for value in re.findall(r'^\s*project:\s*(.+)$', patch, re.M):
        value = value.strip()
        projects.append(json.loads(value) if value.startswith('"') else value.strip("'"))
    _drained(list(projects))
    dependency = manifest.get('dependencies', {}).get(PLUGIN)
    if dependency and not re.fullmatch(r'file:plugin-packages/conductor-dsh-[\w.-]+', dependency):
        raise ValueError('不是 Conductor 管理的离线安装，拒绝覆盖')
    if patch.count('# BEGIN conductor-dsh activation') != patch.count('# END conductor-dsh activation') or patch.count('# BEGIN conductor-dsh activation') > 1:
        raise ValueError('插件配置标记异常')
    remaining_patch = MARKER.sub('', patch)
    if re.search(r'\bid:\s*[\'"]?conductor-dsh\b', remaining_patch):
        raise ValueError('发现非托管插件配置，拒绝覆盖')
    runtime = Path('node_modules') / PLUGIN
    if (profile / runtime).exists() and not dependency:
        raise ValueError('发现非托管插件目录，拒绝覆盖')
    version = json.loads((SOURCE / 'package.json').read_text())['version']
    release = Path(dependency[5:]) if dependency else Path('plugin-packages') / f'{PLUGIN}-{version}'
    if not dependency and (profile / release).exists():
        raise ValueError('发现非托管发布目录，拒绝覆盖')
    paths = ['package.json', 'cordis.patch.yml', str(runtime), str(release)]
    for relative in paths:
        _safe(profile / relative, recursive=True)
    backup_id = uuid.uuid4().hex
    backup = manager / 'conductor-backups' / backup_id
    backup.mkdir(parents=True)
    for relative in paths:
        target = profile / relative
        if target.exists():
            _copy(target, backup / relative)
    receipt = {'paths': paths, 'action': action, 'projects': projects, 'hashes': _hashes(backup)}
    _json(backup / 'receipt.json', receipt)
    _json(pending, {'backup_id': backup_id})
    try:
        # Retain displaced package directories as recovery evidence, never delete them.
        held = manager / ('conductor-displaced-' + backup_id)
        for relative in (runtime, release):
            target = profile / relative
            if target.exists():
                destination = held / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                target.rename(destination)
        if action == 'install':
            _copy(SOURCE, profile / release)
            _copy(profile / release, profile / runtime)
            manifest.setdefault('dependencies', {})[PLUGIN] = 'file:' + release.as_posix()
            if PLUGIN not in bundles:
                bundles.append(PLUGIN)
            activation = (f'# BEGIN conductor-dsh activation\n- id: conductor-dsh\n  disabled: false\n'
                          f'  config:\n    project: {json.dumps(str(project))}\n    autoDiscover: true\n'
                          '    maxActive: 4\n# END conductor-dsh activation\n')
            if not MARKER.search(patch):
                patch += ('\n' if patch and not patch.endswith('\n') else '') + activation
        else:
            manifest.get('dependencies', {}).pop(PLUGIN, None)
            bundles[:] = [item for item in bundles if item != PLUGIN]
            patch = remaining_patch
        _json(profile / 'package.json', manifest)
        _atomic_write(profile / 'cordis.patch.yml', patch.encode('utf-8'))
        pending.unlink()
        return {'ok': True, 'backup': str(backup), 'action': action, 'reload_required': True,
                'message': '安装完成，请在 DSH 重载插件。' if action == 'install' else '移除完成，请在 DSH 重载或重启以释放已加载的钩子。'}
    except Exception as error:
        try:
            quarantine = _restore(profile, backup, receipt)
            pending.unlink()
            return {'ok': False, 'restored': True, 'backup': str(backup), 'quarantine': quarantine,
                    'message': f'操作失败，已恢复操作前备份：{error}'}
        except Exception as recovery_error:
            return {'ok': False, 'restored': False, 'backup': str(backup),
                    'message': f'操作失败：{error}；恢复失败：{recovery_error}。保留备份与恢复记录，请重试恢复。'}
