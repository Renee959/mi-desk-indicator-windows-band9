import hashlib
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / 'runtime'
PYTHON = Path(sys.executable)
if PYTHON.name.lower() == 'pythonw.exe':
    PYTHON = PYTHON.with_name('python.exe')
EVENTS = {'UserPromptSubmit':'working', 'PostToolUse':'working', 'PermissionRequest':'attention', 'Stop':'idle', 'Interrupt':'idle', 'SessionEnd':'clear'}
STATES = {'working', 'attention', 'idle', 'clear'}

def report(session, state):
    if state not in STATES or not isinstance(session,str) or not 1 <= len(session) <= 512:
        raise ValueError('无效的状态或会话标识')
    RUNTIME.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(RUNTIME / 'events.sqlite3', timeout=.5)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS events (session TEXT PRIMARY KEY, state TEXT, updated REAL)')
        db.execute('DELETE FROM events WHERE updated < ?', (time.time()-3600,))
        key = hashlib.sha256(session.encode()).hexdigest()
        if state == 'clear':
            db.execute('DELETE FROM events WHERE session=?', (key,))
        else:
            db.execute('INSERT INTO events VALUES (?,?,?) ON CONFLICT(session) DO UPDATE SET state=excluded.state, updated=excluded.updated', (key, state, time.time()))

def desired():
    if not (RUNTIME/'events.sqlite3').exists():
        return None
    with closing(sqlite3.connect(RUNTIME/'events.sqlite3', timeout=.5)) as db:
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone()
        if not exists:
            return None
        states = {row[0] for row in db.execute('SELECT state FROM events WHERE updated>=?', (time.time()-3600,))}
    return next((state for state in ('attention','working','idle') if state in states), None)

def hook():
    # Observational hook: never return approval decisions or block Codex.
    try:
        data = json.loads(sys.stdin.buffer.read(1_000_001))
        state = EVENTS.get(data.get('hook_event_name'))
        if state:
            report(data['session_id'], state)
    except Exception as error:
        print(f'bandlight hook: {type(error).__name__}', file=sys.stderr)
    print('{}')

def hook_config():
    # Run via an absolute launcher, so hook execution does not depend on cwd.
    command = subprocess.list2cmdline([str(PYTHON), str(ROOT/'hook_launcher.py')])
    return {'hooks': {event:[{'hooks':[{'type':'command', 'command':command, 'timeout':3}]}] for event in EVENTS}}
