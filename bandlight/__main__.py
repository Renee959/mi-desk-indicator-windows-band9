import argparse
import asyncio
from contextlib import contextmanager
import json
import logging
from pathlib import Path
import re
import sys
import time
from zipfile import BadZipFile
from .events import (RUNTIME, aggregate, alert_sent, desired, enqueue, hook,
                     hook_config, pending_alert, report, retry_alert, sessions)

CONFIG = RUNTIME/'config.json'
STATES = ('working', 'attention', 'idle')
ADDRESS_RE = re.compile(r'(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}')

def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_suffix('.tmp')
    staging.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    staging.replace(path)

def config():
    if not CONFIG.exists():
        raise ValueError('请先运行 init 配置本机地址和日志路径')
    return json.loads(CONFIG.read_text(encoding='utf-8'))

def configure(address, log_zip, transport):
    from .credentials import read_key
    if not ADDRESS_RE.fullmatch(address):
        raise ValueError('请输入 scan 输出的 MAC 地址')
    path = Path(log_zip).resolve(strict=True)
    read_key(path)
    values = config() if CONFIG.exists() else {}
    if values.get('address') != address.upper():
        values.pop('faces', None)
    values.update(address=address.upper(), log_zip=str(path), transport=transport)
    save(CONFIG, values)

@contextmanager
def band_lock():
    import msvcrt
    RUNTIME.mkdir(parents=True, exist_ok=True)
    with (RUNTIME/'bluetooth.lock').open('a+b') as f:
        f.seek(0)
        if not f.read(1):
            f.write(b'0')
            f.flush()
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError('已有程序占用手环，请先停止另一实例') from None
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)

async def device_command(args):
    from .client import Band
    from .credentials import read_key
    values = config()
    if args.command == 'probe' and args.transport is not None:
        values['transport'] = args.transport
    async with Band(values, read_key(values['log_zip'])) as band:
        if args.command == 'probe':
            print(json.dumps({**band.info, 'battery':await band.battery(), 'watchfaces':await band.faces()}, ensure_ascii=False, indent=2))
        elif args.command == 'faces':
            print(json.dumps(await band.faces(), ensure_ascii=False, indent=2))
        elif args.command == 'install-faces':
            from .color_faces import face_data
            mapping = {}
            for state in STATES:
                face_id, name, data = face_data(state)
                print(f'检查并安装 {name}…', flush=True)
                await band.install_face(face_id, name, data)
                mapping[state] = face_id
                print(f'{name} 已获手环确认', flush=True)
            values['faces'] = mapping
            save(CONFIG, values)
        elif args.command == 'map':
            mapping = {s: getattr(args, s) for s in STATES}
            installed = {f['id'] for f in await band.faces()}
            if len(set(mapping.values())) != 3 or not set(mapping.values()) <= installed:
                raise ValueError('请提供三张不同且已安装的表盘 ID')
            values['faces'] = mapping
            save(CONFIG, values)
            print('已保存表盘映射；颜色取决于你选择的表盘，请目视核对')
        elif args.command == 'test':
            mapping = values.get('faces',{})
            if set(mapping) != set(STATES):
                raise ValueError('请先通过 map 配置三张表盘')
            original = next((f['id'] for f in await band.faces() if f['active']), None)
            if original is None:
                raise RuntimeError('手环未报告当前表盘，无法在测试结束后恢复')
            verified = []
            try:
                for state in STATES:
                    await band.select(mapping[state])
                    verified.append(state)
                    print(f'{state}: 手环已读回确认；请目视核对颜色', flush=True)
                    await asyncio.sleep(4)
            finally:
                await band.select(original)
            save(RUNTIME/'verification.json', {'time':time.time(), 'device':band.info,
                                                'verified':verified, 'faces':mapping})

async def run_service():
    import os
    from bleak.exc import BleakError
    from .client import Band
    from .credentials import read_key
    from .wrist import Wrist, notification
    stop_file = RUNTIME / f'stop-{os.getpid()}'
    runner = os.environ.get('BANDLIGHT_RUNNER_ID')
    backoff = 1
    status = {'pid':os.getpid(), 'connection':'disconnected', 'desired':None, 'applied':None, 'error':None}
    if runner:
        status['runner'] = runner
    wrist = Wrist()
    def update(**fields):
        status.update(fields)
        status['updatedAt'] = time.time()
        save(RUNTIME/'status.json',status)
    try:
        while not stop_file.exists():
            try:
                values = config()
                faces = values.get('faces',{})
                if set(faces) != set(STATES):
                    raise ValueError('缺少表盘映射，请先执行 map')
                update(connection='connecting', applied=None, error=None, desired=desired())
                async with Band(values, read_key(values['log_zip'])) as band:
                    backoff = 1
                    update(connection='connected', device=band.info)
                    heartbeat = 0
                    recent_send = 0
                    last_refresh = 0
                    music_view = None
                    while not stop_file.exists():
                        entries = sessions()
                        state, counts = aggregate(entries)
                        state = state or 'idle'
                        current = wrist.current(entries)
                        update(desired=state, counts=counts, muted=wrist.muted,
                               selected=current['project'] if current else None,
                               last_control=wrist.last_control)
                        if state is not None and state != status['applied']:
                            await band.select(faces[state])
                            update(applied=state)
                        if time.monotonic()-heartbeat > 20:
                            update(battery=await band.battery())
                            heartbeat = time.monotonic()
                        if time.monotonic()-recent_send >= 2:
                            item = pending_alert(manual_only=wrist.muted)
                            if item:
                                recent_send = time.monotonic()
                                try:
                                    await band.deliver(notification(item))
                                except (RuntimeError, TimeoutError) as error:
                                    retry_alert(item['event_key'])
                                    update(notification_error=str(error) or '手环未确认通知')
                                else:
                                    alert_sent(item['event_key'])
                                    update(last_notification=item['kind'], notification_error=None)
                        deadline = time.monotonic()+.75
                        while (remaining := deadline-time.monotonic()) > 0:
                            await band.poll_events(min(.18,remaining))
                            while band.media_events:
                                command = band.media_events.popleft()
                                if command.subtype == 0:
                                    update(music_request_at=time.time())
                                if wrist.handle(command, entries):
                                    await band.send_command(wrist.music_state(entries))
                                    if command.subtype == 2:
                                        update(last_media=command.music.mediaKey.key,
                                               last_media_at=time.time(), last_control=wrist.last_control)
                                    last_refresh = time.monotonic()
                                    music_view = (counts, wrist.selected, wrist.muted)
                        new_view = (counts, wrist.selected, wrist.muted)
                        if music_view is not None and new_view != music_view and time.monotonic()-last_refresh >= 2:
                            await band.send_command(wrist.music_state(entries))
                            music_view = new_view
                            last_refresh = time.monotonic()
            except (OSError, RuntimeError, TimeoutError, ValueError, BadZipFile, BleakError) as e:
                update(connection='disconnected', applied=None, error=f'{type(e).__name__}: {e}')
                print(status['error'], file=sys.stderr, flush=True)
                for _ in range(backoff):
                    if stop_file.exists():
                        break
                    await asyncio.sleep(1)
                backoff = min(15,backoff*2)
    finally:
        update(connection='stopped',applied=None)
        stop_file.unlink(missing_ok=True)

def main():
    parser = argparse.ArgumentParser(description='Windows 小米手环 9 / Codex 状态灯（实验版）')
    commands = parser.add_subparsers(dest='command',required=True)
    init = commands.add_parser('init')
    init.add_argument('--address',required=True)
    init.add_argument('--log-zip',type=Path,required=True)
    init.add_argument('--transport',choices=['ble','spp'],default='spp')
    for name in ('scan','faces','install-faces','test','run','status','hook','hooks','gui',
                 'test-notification','send-overview','overview'):
        commands.add_parser(name)
    probe = commands.add_parser('probe')
    probe.add_argument('--transport', choices=['ble', 'spp'])
    probe.add_argument('--trace', action='store_true')
    for name in ('pairing', 'pair'):
        pairing = commands.add_parser(name)
        pairing.add_argument('--address', required=True)
    mapping = commands.add_parser('map')
    for state in ('working','attention','idle'):
        mapping.add_argument('--'+state,required=True)
    event = commands.add_parser('report')
    event.add_argument('session')
    event.add_argument('state',choices=['working','attention','idle','clear'])
    args = parser.parse_args()
    if args.command == 'probe' and args.trace:
        logger = logging.getLogger('bandlight.client')
        logger.setLevel(logging.DEBUG)
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter('%(asctime)s %(message)s', datefmt='%H:%M:%S'))
        logger.addHandler(handler)
    if args.command == 'init':
        with band_lock():
            configure(args.address, args.log_zip, args.transport)
        print('本机配置已保存；配对密钥未写入配置文件')
    elif args.command in ('pairing', 'pair'):
        from .pairing import inspect_pairing
        if not ADDRESS_RE.fullmatch(args.address):
            raise ValueError('请输入 scan 输出的 MAC 地址')
        with band_lock():
            result = asyncio.run(inspect_pairing(args.address, request=args.command == 'pair'))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.command == 'scan':
        from bleak import BleakScanner
        async def scan():
            found = await BleakScanner.discover(timeout=12,return_adv=True)
            candidates = [{'address':d.address,'name':a.local_name or d.name,'rssi':a.rssi} for d,a in found.values() if 'band' in (a.local_name or d.name or '').lower()]
            print(json.dumps(candidates,ensure_ascii=False,indent=2))
        asyncio.run(scan())
    elif args.command == 'hook':
        hook()
    elif args.command in ('test-notification','send-overview','overview'):
        from .wrist import overview
        state, counts = aggregate(sessions())
        if args.command == 'test-notification':
            enqueue('test','收到这条消息即表示手环通知已连接')
            print('已排队。确认手环是否弹出通知并振动。')
        elif args.command == 'send-overview':
            enqueue('overview',overview(counts))
            print('会话总览已排队')
        else:
            print(json.dumps({'overall':state, 'counts':counts}, ensure_ascii=False))
    elif args.command == 'gui':
        from .gui import main as show
        show()
    elif args.command == 'hooks':
        print(json.dumps(hook_config(),ensure_ascii=False,indent=2))
    elif args.command == 'report':
        report(args.session,args.state)
    elif args.command == 'status':
        path = RUNTIME/'status.json'
        print(path.read_text(encoding='utf-8') if path.exists() else '服务尚未写入状态')
    else:
        with band_lock():
            asyncio.run(run_service() if args.command == 'run' else device_command(args))

if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as error:
        print(f'{type(error).__name__}: {error}',file=sys.stderr)
        raise SystemExit(1)
