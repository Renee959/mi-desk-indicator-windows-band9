import asyncio
import hashlib
import logging
import os
import struct
import zlib
from contextlib import suppress
from collections import deque
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from . import xiaomi_pb2 as pb
from .crypto import Session
from .protocol import frame
from .transport import BleV2, NativeSpp

log = logging.getLogger(__name__)

class Band:
    def __init__(self, config, key):
        self.config, self.key = config, key
        self.transport = BleV2() if config.get('transport', 'ble') == 'ble' else NativeSpp()
        self.seq = 0
        self.session = None
        self.media_events = deque(maxlen=32)
    async def __aenter__(self):
        stage = '建立蓝牙会话'
        try:
            await self.transport.connect(self.config['address'])
            log.info('蓝牙通道已打开：%s', getattr(self.transport, 'endpoint', 'BLE V2'))
            stage = '初始化手环协议'
            if isinstance(self.transport, BleV2):
                await self.transport.send(bytes.fromhex('badcfe00c00300000100ef'))
                await asyncio.sleep(.3)
            await self.transport.send(bytes.fromhex('a5a5020016001d4d0101030001000002020000fc03020020000402001027'))
            await asyncio.sleep(.5)
            nonce = os.urandom(16)
            request = pb.Command(type=1, subtype=26)
            request.auth.phoneNonce.nonce = nonce
            stage = '等待手环认证响应'
            reply = await self.request(request, encrypted=False)
            watch = reply.auth.watchNonce
            if len(watch.nonce) != 16:
                raise RuntimeError('认证响应缺少合法 WatchNonce')
            self.session = Session.from_handshake(self.key, nonce, watch.nonce)
            if not self.session.watch_hmac_ok(nonce, watch.nonce, watch.hmac):
                raise RuntimeError('认证 HMAC 校验失败，请核对日志来自同一只手环')
            log.info('手环返回的认证校验通过')
            # Vela AuthDeviceInfo uses a float API level (wire type 5).
            device = b'\x08\x00\x15'+struct.pack('<f',36.0)+b'\x1a\x06PLZ110\x20\xe6\xad\x80\x0c\x2a\x02CN'
            request = pb.Command(type=1, subtype=27)
            request.auth.authStep3.encryptedNonces = self.session.encrypted_nonces(nonce, watch.nonce)
            request.auth.authStep3.encryptedDeviceInfo = self.session.encrypt(device, 0)
            stage = '完成手环认证'
            await self.request(request, encrypted=False)
            log.info('已收到认证完成回应并回送 ACK')
            stage = '读取设备型号和固件'
            info = await self.request(pb.Command(type=2, subtype=2))
            if info.system.deviceInfo.model != 'M2345B1':
                raise RuntimeError('设备型号不是 M2345B1，停止操作')
            self.info = {'model':info.system.deviceInfo.model, 'firmware':info.system.deviceInfo.firmware}
            return self
        except Exception as error:
            with suppress(Exception):
                await asyncio.wait_for(self.transport.close(), 5)
            detail = str(error) or type(error).__name__
            raise RuntimeError(f'{stage}失败：{detail}') from error
        except BaseException:
            with suppress(Exception):
                await asyncio.wait_for(self.transport.close(), 5)
            raise
    async def __aexit__(self, *_):
        await self.transport.close()
    def crypt(self, data, decrypt=False):
        key = self.session.decryption_key if decrypt else self.session.encryption_key
        return Cipher(algorithms.AES(key), modes.CTR(key)).encryptor().update(data)
    async def request(self, command, encrypted=True):
        log.debug('发送命令 %d/%d (seq=%d)', command.type, command.subtype, self.seq)
        await self.send_command(command, encrypted=encrypted)
        deadline = asyncio.get_running_loop().time()+10
        while True:
            remaining = deadline-asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError(f'手环未回复命令 {command.type}/{command.subtype}')
            try:
                kind, seq, response = await self.transport.receive(remaining)
            except TimeoutError:
                raise TimeoutError(f'手环未回复命令 {command.type}/{command.subtype}') from None
            reply = await self.receive_command(kind, seq, response)
            if reply is None:
                continue
            log.debug('收到回应 %d/%d (seq=%d)', reply.type, reply.subtype, seq)
            if (reply.type, reply.subtype) != (command.type, command.subtype):
                continue
            if reply.HasField('status') and reply.status != 0:
                raise RuntimeError(f'手环拒绝命令 {command.type}/{command.subtype}: status={reply.status}')
            if reply.type == 1 and reply.auth.HasField('status') and reply.auth.status != 0:
                raise RuntimeError(f'手环拒绝认证: status={reply.auth.status}')
            return reply

    async def send_command(self, command, *, encrypted=True):
        payload = command.SerializeToString()
        if encrypted:
            payload = self.crypt(payload)
        return await self.send_data(bytes([1, 2 if encrypted else 1])+payload)

    async def send_data(self, body):
        seq = self.seq
        await self.transport.send(frame(3, seq, body))
        self.seq = (self.seq + 1) & 255
        return seq

    async def receive_command(self, kind, seq, response):
        if kind != 3:
            return None
        await self.transport.send(frame(1, seq))
        if len(response) < 2 or response[0] != 1:
            return None
        raw = response[2:]
        if response[1] == 2:
            if self.session is None:
                return None
            raw = self.crypt(raw, decrypt=True)
        command = pb.Command.FromString(raw)
        if command.type == 18 and command.subtype in (0, 2):
            self.media_events.append(command)
        return command

    async def poll_events(self, timeout=.2):
        try:
            packet = await self.transport.receive(timeout)
        except TimeoutError:
            return
        await self.receive_command(*packet)

    async def deliver(self, command, timeout=3):
        """Wait for a matching transport ACK. The device owns alert display/vibration."""
        sent = await self.send_command(command)
        deadline = asyncio.get_running_loop().time() + timeout
        while (remaining := deadline - asyncio.get_running_loop().time()) > 0:
            kind, seq, body = await self.transport.receive(remaining)
            if kind == 1 and seq == sent:
                return
            reply = await self.receive_command(kind, seq, body)
            if reply is not None and (reply.type, reply.subtype) == (command.type, command.subtype):
                if reply.HasField('status') and reply.status != 0:
                    raise RuntimeError(f'手环拒绝通知，状态 {reply.status}')
                return
        raise TimeoutError('手环未确认通知数据包')

    async def install_face(self, face_id, name, data):
        if not isinstance(self.transport, NativeSpp):
            raise ValueError('上传状态表盘需要经典蓝牙 SPP')
        if self.info != {'model':'M2345B1', 'firmware':'3.1.35'}:
            raise ValueError('随附表盘仅支持已适配的 M2345B1 固件 3.1.35')
        for face in await self.faces():
            if face['id'] == face_id:
                if face['name'] == name:
                    return
                raise ValueError(f'手环已使用表盘 ID {face_id}')
        prepare = pb.Command(type=4, subtype=4)
        prepare.watchface.watchfaceInstallStart.id = face_id
        prepare.watchface.watchfaceInstallStart.size = len(data)
        response = await self.request(prepare)
        if not response.watchface.HasField('installStatus'):
            raise RuntimeError(f'手环未返回 {name} 的安装许可')
        status = response.watchface.installStatus
        if status == 7:
            raise RuntimeError('手环已达表盘数量上限，请先腾出表盘位置（设备状态 7）')
        if status != 0:
            raise RuntimeError(f'手环未批准安装 {name}，状态 {status}')
        digest = hashlib.md5(data, usedforsecurity=False).digest()
        upload = pb.Command(type=22, subtype=0)
        upload.dataUpload.dataUploadRequest.type = 16
        upload.dataUpload.dataUploadRequest.md5sum = digest
        upload.dataUpload.dataUploadRequest.size = len(data)
        ack = (await self.request(upload)).dataUpload.dataUploadAck
        if ack.md5sum != digest or ack.unknown2 or ack.resumePosition:
            raise RuntimeError('手环未确认表盘上传请求')
        body = b'\x00\x10' + digest + struct.pack('<I', len(data)) + data
        body += struct.pack('<I', zlib.crc32(body))
        chunk_size = min(963, (ack.chunkSize or 969) - 6)
        if chunk_size <= 0:
            raise RuntimeError('手环返回了无效的上传分块大小')
        total = (len(body) + chunk_size - 1) // chunk_size
        for index in range(total):
            chunk = body[index * chunk_size:(index + 1) * chunk_size]
            await self.send_data(b'\x02\x01' + struct.pack('<HH', total, index + 1) + chunk)
            deadline = asyncio.get_running_loop().time() + .07
            while (remaining := deadline - asyncio.get_running_loop().time()) > 0:
                try:
                    packet = await self.transport.receive(remaining)
                except TimeoutError:
                    break
                await self.receive_command(*packet)
        for _ in range(5):
            await asyncio.sleep(.6)
            if any(face['id'] == face_id and face['name'] == name for face in await self.faces()):
                return
        raise RuntimeError(f'手环未读回确认 {name} 安装成功')
    async def battery(self):
        return (await self.request(pb.Command(type=2, subtype=1))).system.power.battery.level
    async def faces(self):
        reply = await self.request(pb.Command(type=4, subtype=0))
        return [{'id':f.id, 'name':f.name, 'active':f.active} for f in reply.watchface.watchfaceList.watchface]
    async def select(self, face_id):
        installed = await self.faces()
        if not any(f['id'] == face_id for f in installed):
            raise ValueError('目标表盘未安装')
        request = pb.Command(type=4, subtype=1)
        request.watchface.watchfaceId = face_id
        try:
            await self.request(request)
        except TimeoutError:
            pass  # A command ACK alone is not the success gate: read back below.
        for _ in range(3):
            if any(f['id'] == face_id and f['active'] for f in await self.faces()):
                return
            await asyncio.sleep(.5)
        raise RuntimeError('手环未确认目标表盘处于激活状态')
