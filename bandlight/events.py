import hashlib
from contextlib import closing
from collections import Counter
import json
from pathlib import Path, PureWindowsPath
import re
import sqlite3
import subprocess
import sys
import time
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / 'runtime'
PYTHON = Path(sys.executable)
if PYTHON.name.lower() == 'pythonw.exe':
    PYTHON = PYTHON.with_name('python.exe')
EVENTS = {'UserPromptSubmit':'working', 'PostToolUse':'working', 'PermissionRequest':'attention', 'Stop':'idle', 'Interrupt':'idle', 'SessionEnd':'clear'}
EXTRA_EVENTS = ('PreToolUse', 'PreModelRequest', 'PostModelRequest')
STATES = {'working', 'attention', 'idle', 'clear', 'failed'}
TITLES = {'complete': 'Codex 已完成', 'failure': 'Codex 执行失败',
          'approval': 'Codex 等待审批', 'input': 'Codex 等待输入',
          'overview': 'Codex 会话总览', 'test': 'Codex 提醒测试'}
TTL = 3600
ALERT_TTL = 600

def _schema(db):
    db.execute('CREATE TABLE IF NOT EXISTS events (session TEXT PRIMARY KEY, state TEXT, updated REAL)')
    db.execute('''CREATE TABLE IF NOT EXISTS session_details
        (session TEXT PRIMARY KEY, thread_id TEXT, project TEXT, detail TEXT, turn_id TEXT)''')
    db.execute('''CREATE TABLE IF NOT EXISTS alerts
        (event_key TEXT PRIMARY KEY, kind TEXT, project TEXT, detail TEXT,
         created REAL, available REAL, sent REAL)''')

def _db():
    RUNTIME.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(RUNTIME / 'events.sqlite3', timeout=.8)
    conn.row_factory = sqlite3.Row
    return conn

def _prune(db, now):
    db.execute('DELETE FROM events WHERE updated < ?', (now-TTL,))
    db.execute('DELETE FROM session_details WHERE session NOT IN (SELECT session FROM events)')
    db.execute('DELETE FROM alerts WHERE created < ?', (now-ALERT_TTL,))

def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()

def _alert(db, key, kind, project, detail, now, delay=0):
    db.execute('INSERT OR IGNORE INTO alerts VALUES (?,?,?,?,?,?,NULL)',
               (key, kind, project, detail, now, now+delay))

def _short(value, limit):
    return ' '.join(re.sub(r'[\x00-\x1f\x7f]', ' ', str(value)).split())[:limit]

def _project(cwd):
    if not isinstance(cwd, str) or not cwd:
        return '本地会话'
    name = PureWindowsPath(cwd).name
    return _short(name,18) if name else '本地会话'

def _thread_id(value):
    try:
        return str(UUID(value))
    except (AttributeError, TypeError, ValueError):
        return ''

def summarize_response(message):
    """Use fixed phrases. Do not retain or forward arbitrary chat text."""
    if not isinstance(message, str):
        return 'complete', '本轮已结束'
    summary = message.casefold()[:2400]
    result = []
    for pattern, kind, detail in (
        (r'测试(?:仍然|仍|全部)?失败|tests? failed|\b[1-9]\d* failed\b', 'failure', '测试失败'),
        (r'(?:构建|编译)(?:仍然|仍)?失败|build failed|compilation failed', 'failure', '构建失败'),
        (r'(?:任务|本轮)(?:执行)?失败|turn failed', 'failure', '本轮执行失败'),
        (r'测试(?:全部|均|已)?通过|tests? passed|\b[1-9]\d* passed\b', 'complete', '测试通过'),
        (r'(?:构建|编译)(?:已)?成功|build (?:passed|succeeded)', 'complete', '构建成功'),
    ):
        for match in re.finditer(pattern, summary):
            before = summary[max(0,match.start()-7):match.start()]
            if not before.endswith(('没有','未发现','如果','若','例如',' no ',' if ')):
                result.append((match.start(), kind, detail))
    if result:
        _, kind, detail = max(result)
        return kind, detail
    if re.search(r'(?:需要你(?:提供|补充|确认)|请(?:提供|补充|告诉我|选择)|waiting for (?:your )?input)', summary):
        return 'input', '需要你补充信息'
    return 'complete', '本轮已结束'

def report(session, state, *, data=None, kind=None, detail=None):
    if state not in STATES or not isinstance(session,str) or not 1 <= len(session) <= 512:
        raise ValueError('无效的状态或会话标识')
    data = data or {}
    with closing(_db()) as db, db:
        _schema(db)
        now = time.time()
        _prune(db, now)
        key = _hash(session)
        previous = db.execute('SELECT * FROM session_details WHERE session=?', (key,)).fetchone()
        turn = _short(data.get('turn_id') or (previous['turn_id'] if previous else '') or 'session', 128)
        project = _project(data.get('cwd')) if data.get('cwd') else (previous['project'] if previous else '本地会话')
        thread = _thread_id(session) if data else (previous['thread_id'] if previous else '')
        old_detail = previous['detail'] if previous and previous['turn_id'] == turn else ''
        if state == 'clear':
            db.execute('DELETE FROM events WHERE session=?', (key,))
            db.execute('DELETE FROM session_details WHERE session=?', (key,))
        else:
            db.execute('INSERT INTO events VALUES (?,?,?) ON CONFLICT(session) DO UPDATE SET state=excluded.state, updated=excluded.updated', (key, state, now))
            db.execute('INSERT OR REPLACE INTO session_details VALUES (?,?,?,?,?)',
                       (key, thread, project, detail or (old_detail if state != 'working' else ''), turn))
        if kind:
            suffix = data.get('tool_use_id') or data.get('call_id') or ''
            suffix = _short(suffix, 128) if kind == 'approval' else ''
            _alert(db, _hash(f'{key}:{turn}:{kind}:{suffix}'), kind, project, detail, now)

def sessions():
    if not (RUNTIME/'events.sqlite3').exists():
        return []
    with closing(_db()) as db:
        _schema(db)
        entries = db.execute('''SELECT events.state, events.updated, session_details.thread_id,
             COALESCE(session_details.project,'本地会话') AS project, session_details.detail
             FROM events LEFT JOIN session_details USING(session) WHERE updated >= ?
             ORDER BY CASE events.state WHEN 'attention' THEN 0 WHEN 'working' THEN 1
                 WHEN 'failed' THEN 2 ELSE 3 END, updated DESC, events.session''', (time.time()-TTL,))
        return [dict(entry) for entry in entries]

def aggregate(entries):
    counts = Counter(entry['state'] for entry in entries)
    target = next((state for state in ('attention','working','idle')
                   if counts[state] or state=='attention' and counts['failed']), None)
    return target, {state:counts[state] for state in ('working','attention','idle','failed')}

def desired():
    return aggregate(sessions())[0]

def enqueue(kind, detail, project=''):
    with closing(_db()) as db, db:
        _schema(db)
        now = time.time()
        _prune(db, now)
        _alert(db, uuid4().hex, kind, _short(project,18), _short(detail,40), now)

def pending_alert(manual_only=False):
    with closing(_db()) as db:
        _schema(db)
        now = time.time()
        result = db.execute('''SELECT * FROM alerts WHERE sent IS NULL AND created >= ? AND available <= ?
           AND (? = 0 OR kind IN ('test','overview'))
           ORDER BY created LIMIT 1''', (now-ALERT_TTL, now, manual_only)).fetchone()
        return dict(result) if result else None

def alert_sent(key):
    with closing(_db()) as db, db:
        _schema(db)
        db.execute('UPDATE alerts SET sent=? WHERE event_key=?', (time.time(), key))

def retry_alert(key):
    with closing(_db()) as db, db:
        _schema(db)
        db.execute('UPDATE alerts SET available=? WHERE event_key=?', (time.time()+20, key))

def _model_event(data):
    turn = data.get('turn_id')
    if data.get('agent_id') or not isinstance(turn, str):
        return
    key = _hash(f"{data['session_id']}:{turn}:model-failure")
    with closing(_db()) as db, db:
        _schema(db)
        now = time.time()
        _prune(db, now)
        if data['hook_event_name'] == 'PostModelRequest' and data.get('status') == 'failed':
            _alert(db, key, 'failure', _project(data.get('cwd')), '模型请求失败', now, delay=45)
        else:
            db.execute('DELETE FROM alerts WHERE event_key=? AND sent IS NULL', (key,))

def handle_hook(data):
    event = data.get('hook_event_name')
    if event in ('PreModelRequest','PostModelRequest'):
        _model_event(data)
        return
    session = data['session_id']
    if event == 'PreToolUse':
        name = str(data.get('tool_name','')).casefold()
        if 'request_user_input' in name:
            report(session, 'attention', data=data, kind='input', detail='需要你补充信息')
    elif event == 'PermissionRequest':
        report(session, 'attention', data=data, kind='approval', detail='请回电脑查看审批')
    elif event == 'Stop':
        kind, detail = summarize_response(data.get('last_assistant_message'))
        if data.get('status') == 'failed':
            kind, detail = 'failure', '本轮执行失败'
        state = {'failure':'failed', 'input':'attention', 'complete':'idle'}[kind]
        report(session, state, data=data, kind=kind, detail=detail)
    elif event in EVENTS:
        report(session, EVENTS[event], data=data)

def hook():
    # Observational hook: never return approval decisions or block Codex.
    try:
        data = json.loads(sys.stdin.buffer.read(1_000_001))
        handle_hook(data)
    except Exception as error:
        print(f'bandlight hook: {type(error).__name__}', file=sys.stderr)
    print('{}')

def hook_config():
    # Run via an absolute launcher, so hook execution does not depend on cwd.
    command = subprocess.list2cmdline([str(PYTHON), str(ROOT/'hook_launcher.py')])
    return {'hooks': {event:[{'hooks':[{'type':'command', 'command':command, 'timeout':3}]}]
                      for event in (*EVENTS, *EXTRA_EVENTS)}}
