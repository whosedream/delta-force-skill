"""Persistent purchase budget and monotonic game-operation deadline."""

import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from scripts.app_paths import app_root

PATH = app_root() / 'logs' / 'active_round.json'
current = None


class BudgetExceeded(RuntimeError):
    pass


class RoundTimeout(RuntimeError):
    pass


def require_time():
    if current is not None and current.close_deadline is not None:
        if time.monotonic() >= current.close_deadline:
            raise RoundTimeout('正常退出超过30秒，停止退出操作；原轮次仍计未完成')
        return
    if current is not None and current.started is not None and current.elapsed() >= 300:
        raise RoundTimeout('本轮已超过300秒，禁止继续游戏输入；未完成事项不计成功')


def count(name):
    if current is not None:
        current.data['metrics'][name] += 1


def require_transaction():
    if current is not None and current.close_deadline is not None:
        raise RoundTimeout('已进入退出阶段，禁止新交易')
    if current is not None and current.started is not None and current.elapsed() >= 240:
        raise RoundTimeout('本轮已到240秒，不再发起新交易，准备退出')


class RoundSession:
    def __init__(self, limit):
        self.started = None
        self.replay_dir = None
        self.game_handle = None
        self.game_info = {}
        self.close_deadline = None
        self.requested_limit = limit
        self.data = json.loads(PATH.read_text(encoding='utf-8')) if PATH.exists() else {'status': 'complete'}
        if any(p.get('status') != 'confirmed' for p in self.data.get('purchases', [])):
            raise RuntimeError('上次补料付款结果待核对，禁止重试')
        if self.data['status'] == 'complete':
            self.data = {'id': uuid4().hex, 'status': 'active', 'limit': limit, 'spent': 0,
                         'purchases': [], 'createdAt': datetime.now().isoformat(), 'cnuid': None}
        elif self.data['status'] in ('active', 'incomplete'):
            created = datetime.fromisoformat(self.data['createdAt'])
            if datetime.now(created.tzinfo) - created > timedelta(hours=6):
                previous = {k: v for k, v in self.data.items() if k != 'previousRound'}
                self.data = {'id': uuid4().hex, 'status': 'active', 'limit': limit, 'spent': 0,
                             'purchases': [], 'createdAt': datetime.now().isoformat(), 'cnuid': None,
                             'previousRound': previous}
        self.data['limit'] = min(limit, self.data['limit'])
        self.save()

    def bind_account(self, cnuid):
        import re
        if not isinstance(cnuid, str) or not re.fullmatch(r'\d{10,}', cnuid):
            raise RuntimeError('cnuid_not_verified')
        if any(p.get('status') != 'confirmed' for p in self.data['purchases']):
            raise RuntimeError('上次补料付款结果待核对，禁止重试')
        created = datetime.fromisoformat(self.data['createdAt'])
        expired = datetime.now(created.tzinfo) - created > timedelta(hours=6)
        changed = self.data.get('cnuid') is not None and self.data['cnuid'] != cnuid
        if self.data['status'] in ('active', 'incomplete') and (expired or changed):
            previous = {k: v for k, v in self.data.items() if k != 'previousRound'}
            self.data = {'id': uuid4().hex, 'status': 'active', 'limit': self.requested_limit, 'spent': 0,
                         'purchases': [], 'createdAt': datetime.now().isoformat(), 'cnuid': cnuid,
                         'previousRound': previous, 'metrics': self.data.get('metrics', {})}
        self.data['cnuid'] = cnuid
        self.save()

    def save(self):
        PATH.parent.mkdir(parents=True, exist_ok=True)
        temp = PATH.with_suffix('.tmp')
        temp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding='utf-8')
        temp.replace(PATH)

    def start(self):
        self.started = time.monotonic()
        self.data['metrics'] = {'ocrCalls': 0, 'inventoryPages': 0, 'recipePages': 0, 'candidateAttempts': 0}

    def elapsed(self):
        return 0 if self.started is None else time.monotonic() - self.started

    def begin_close(self):
        self.close_deadline = time.monotonic() + 30

    def observe_game(self, hwnd):
        """Hold a read-only process reference so exit evidence survives window loss."""
        import pywintypes
        import win32api
        import win32con
        import win32process

        if self.game_info:
            return
        self.game_info['hwnd'] = hwnd
        from scripts.game_backend import current_backend
        backend = current_backend()
        if backend is not None:
            self.game_info['pid'] = backend.pid
            return
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            self.game_info['pid'] = pid
            self.game_handle = win32api.OpenProcess(
                win32con.PROCESS_QUERY_LIMITED_INFORMATION | win32con.SYNCHRONIZE, False, pid)
        except pywintypes.error as exc:
            self.game_info['processQueryError'] = str(exc)

    def missing_game_window(self):
        import pywintypes
        import win32event
        import win32process

        result = dict(self.game_info, closed=False, reason='game_window_missing_process_unknown')
        from scripts.game_backend import current_backend
        backend = current_backend()
        if backend is not None and hasattr(backend, 'missing_game_window'):
            return backend.missing_game_window(self.game_info)
        if self.game_handle is None:
            return result
        try:
            if win32event.WaitForSingleObject(self.game_handle, 0) == win32event.WAIT_TIMEOUT:
                result['reason'] = 'game_window_missing_process_running'
            else:
                result['reason'] = 'game_process_exited_before_close'
                result['exitCode'] = win32process.GetExitCodeProcess(self.game_handle) & 0xffffffff
                result['exitedAt'] = win32process.GetProcessTimes(self.game_handle)['ExitTime'].astimezone().isoformat()
        except pywintypes.error as exc:
            result['processQueryError'] = str(exc)
        return result

    def reserve_purchase(self, name, amount):
        require_transaction()
        if self.data['spent'] + amount > self.data['limit']:
            raise BudgetExceeded('本轮补料额度不足')
        self.data['purchases'].append({'itemName': name, 'amount': amount, 'status': 'submitting'})
        self.save()

    def confirm_purchase(self):
        order = self.data['purchases'][-1]
        if order['status'] != 'submitting':
            raise RuntimeError('补料记录不是待确认状态')
        order['status'] = 'confirmed'
        self.data['spent'] += order['amount']
        self.save()
        print('@BUDGET ' + json.dumps({'spent': self.data['spent']}), flush=True)

    def finish(self, completed):
        self.data.update(status='complete' if completed else 'incomplete', elapsedSeconds=round(self.elapsed(), 2))
        self.save()

    def __enter__(self):
        global current
        current = self
        return self

    def __exit__(self, *args):
        global current
        current = None
        if self.game_handle is not None:
            self.game_handle.Close()
