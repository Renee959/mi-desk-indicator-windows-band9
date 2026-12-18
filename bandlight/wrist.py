"""Notifications and opt-in navigation via the band's Xiaomi music controls."""
from datetime import datetime
import os
import time
import zlib

from . import xiaomi_pb2 as pb
from .events import TITLES, aggregate

STATES = {'working':'工作中', 'attention':'待处理', 'idle':'已结束', 'failed':'执行失败'}

def overview(counts):
    if not any(counts.values()):
        return '暂无活动会话'
    return (f"工作 {counts['working']} · 待处理 {counts['attention']} · "
            f"完成 {counts['idle']} · 失败 {counts['failed']}")

def notification(alert):
    command = pb.Command(type=7, subtype=0)
    item = command.notification.notification2.notification3
    item.id = zlib.crc32(alert['event_key'].encode()) & 0x7fffffff
    item.package = 'local.bandlight.codex'
    item.appName = 'Codex'
    item.title = TITLES[alert['kind']]
    item.body = ' · '.join(filter(None, (alert['project'], alert['detail'])))[:60]
    item.unknown4 = ''
    item.timestamp = datetime.fromtimestamp(alert['created']).astimezone().isoformat(timespec='milliseconds')
    return command

class Wrist:
    def __init__(self, opener=None):
        self.selected = None
        self.mute_until = 0
        self.last_control = None
        self.opener = opener or self.open_thread

    @property
    def muted(self):
        return self.mute_until > time.time()

    @staticmethod
    def open_thread(thread_id):
        from uuid import UUID
        os.startfile('codex://threads/' + str(UUID(thread_id)))

    def current(self, sessions):
        available = [session for session in sessions if session['thread_id']]
        selected = next((session for session in available if session['thread_id'] == self.selected), None)
        return selected or (available[0] if available else None)

    def music_state(self, sessions):
        command = pb.Command(type=18, subtype=1)
        music = command.music.musicInfo
        music.state = 2 if self.muted else 1
        music.volume = 0
        music.position = 0
        music.duration = 1
        current = self.current(sessions)
        music.track = (f"{STATES[current['state']]} · {current['project']}" if current
                       else 'Codex 会话总览')
        music.artist = ('提醒暂停 30 分钟' if self.muted else overview(aggregate(sessions)[1]))[:42]
        return command

    def handle(self, command, sessions):
        if command.subtype == 0:
            return True
        if not (command.subtype == 2 and command.music.HasField('mediaKey')
                and command.music.mediaKey.HasField('key')):
            return False
        key = command.music.mediaKey.key
        if key == 1:
            self.mute_until = time.time()+30*60
            self.last_control = '已暂停腕上提醒 30 分钟'
        elif key == 0:
            self.mute_until = 0
            current = self.current(sessions)
            if current:
                try:
                    self.opener(current['thread_id'])
                    self.last_control = '已发送打开 Codex 会话的请求'
                except (OSError, ValueError, AttributeError):
                    self.last_control = 'Windows 未能打开 Codex 会话'
            else:
                self.last_control = '提醒已恢复，暂无可打开的会话'
        elif key in (3, 4):
            available = [session['thread_id'] for session in sessions if session['thread_id']]
            if available:
                current = self.current(sessions)['thread_id']
                offset = -1 if key == 3 else 1
                self.selected = available[(available.index(current)+offset) % len(available)]
                self.last_control = '已切换所选 Codex 会话'
            else:
                self.last_control = '暂无可切换的 Codex 会话'
        else:
            return False
        return True
