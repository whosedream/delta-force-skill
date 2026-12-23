"""Remember explicit exit for this Windows session; logon starts in work mode."""

import json
import os
from pathlib import Path

import psutil
import win32ts

from scripts.app_paths import app_root

EXIT_PATH = app_root() / 'logs' / 'assistant_exit.json'


def session_key():
    return f'{psutil.boot_time()}:{win32ts.ProcessIdToSessionId(os.getpid())}'


def mark_exit():
    EXIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    EXIT_PATH.write_text(json.dumps({'session': session_key()}), encoding='utf-8')


def should_start(*, login=False):
    if login:
        EXIT_PATH.unlink(missing_ok=True)
        return True
    return not EXIT_PATH.exists() or json.loads(EXIT_PATH.read_text(encoding='utf-8'))['session'] != session_key()
