"""Read selected registered Codex thread metadata and whitelisted lifecycle events only."""
from __future__ import annotations
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import time


def _path(value):
    value = str(value)
    if value.startswith('\\\\?\\'):
        value = value[4:]
    return Path(value).resolve()


def native_codex_status(project, session_id, *, now=None):
    now = time.time() if now is None else now
    home = _path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    missing = {"state": "unknown", "runtime_source": "unavailable", "runtime_detail": "未找到此项目的 Codex 原生会话证据"}
    if not isinstance(session_id, str) or not session_id or len(session_id) > 1024:
        return missing
    databases = sorted(home.glob("state_*.sqlite"), key=lambda p: int(p.stem.split('_')[-1]) if p.stem.split('_')[-1].isdigit() else -1, reverse=True)[:3]
    for database in databases:
        try:
            with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True, timeout=0.2)) as db:
                row = db.execute('SELECT rollout_path, cwd, archived FROM threads WHERE id=?', (session_id,)).fetchone()
            if not row or _path(row[1]) != _path(project):
                continue
            file = _path(row[0])
            if not file.is_relative_to(home):
                return missing
            with file.open('rb') as stream:
                header = json.loads(stream.readline(128 * 1024))
                if header.get('type') != 'session_meta' or header.get('payload', {}).get('id') != session_id:
                    return missing
                size = file.stat().st_size
                start = max(0, size - 8 * 1024 * 1024)
                stream.seek(start)
                if start:
                    stream.readline()
                raw = stream.read(8 * 1024 * 1024)
            lifecycle, activity = None, None
            for line in raw.splitlines():
                try:
                    event = json.loads(line)
                    if event.get('type') != 'event_msg':
                        continue
                    payload = event.get('payload', {}); kind = payload.get('type')
                    if kind not in {'task_started', 'task_complete', 'turn_aborted', 'item_completed'}:
                        continue
                    stamp = datetime.fromisoformat(event['timestamp'].replace('Z', '+00:00')).timestamp()
                    if stamp > now + 1:
                        continue
                    observed = {'kind': kind, 'time': stamp, 'turn_id': payload.get('turn_id')}
                    if (kind != 'task_started' and lifecycle is not None
                            and observed['turn_id'] != lifecycle['turn_id']):
                        continue  # A late event from an older turn cannot finish the current turn.
                    activity = observed
                    if kind != 'item_completed':
                        lifecycle = observed
                except (ValueError, TypeError, KeyError, AttributeError):
                    continue  # A live writer may not have finished its final line yet.
            result = {'state': 'unknown', 'runtime_source': 'codex_native_events', 'runtime_detail': '原生会话已识别，当前执行状态待确认',
                      'last_native_event_at': activity['time'] if activity else None, 'archived': bool(row[2]), 'native_verified': True}
            if row[2]:
                result.update(state='archived', runtime_detail='Codex 原生索引标记此会话已归档')
            elif lifecycle and lifecycle['kind'] == 'task_complete':
                result.update(state='idle', runtime_detail='最后一轮已由 Codex 原生完成事件确认结束')
            elif lifecycle and lifecycle['kind'] == 'turn_aborted':
                result.update(state='aborted', runtime_detail='最后一轮已由 Codex 原生中止事件确认')
            elif lifecycle and lifecycle['kind'] == 'task_started' and activity and now - activity['time'] < 120:
                result.update(state='working', runtime_detail='Codex 原生轮次已开始，且最近 120 秒内有运行事件')
            elif lifecycle and lifecycle['kind'] == 'task_started':
                result.update(progress='no_recent_events', runtime_detail='Codex 轮次尚无结束事件，最近 120 秒未观察到新的运行事件')
            return result
        except (OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error):
            continue
    return missing
