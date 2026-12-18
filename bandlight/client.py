import asyncio
import os
import struct
from contextlib import suppress
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from . import xiaomi_pb2 as pb
from .crypto import Session
from .protocol import frame
from .transport import BleV2, NativeSpp

class Band:
    def __init__(self, config, key):
        self.config, self.key = config, key
        self.transport = BleV2() if config.get('transport', 'ble') == 'ble' else NativeSpp()
        self.seq = 0
        self.session = None
    async def __aenter__(self):
        stage = '建立蓝牙会话'
        try:
            await self.transport.connect(self.config['address'])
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
            # Vela AuthDeviceInfo uses a float API level (wire type 5).
            device = b'\x08\x00\x15'+struct.pack('<f',36.0)+b'\x1a\x06PLZ110\x20\xe6\xad\x80\x0c\x2a\x02CN'
            request = pb.Command(type=1, subtype=27)
            request.auth.authStep3.encryptedNonces = self.session.encrypted_nonces(nonce, watch.nonce)
            request.auth.authStep3.encryptedDeviceInfo = self.session.encrypt(device, 0)
            stage = '完成手环认证'
            await self.request(request, encrypted=False)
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
        payload = command.SerializeToString()
        if encrypted:
            payload = self.crypt(payload)
        body = bytes([1, 2 if encrypted else 1]) + payload
        await self.transport.send(frame(3, self.seq, body))
        self.seq = (self.seq+1) & 255
        deadline = asyncio.get_running_loop().time()+10
        while True:
            remaining = deadline-asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError(f'手环未回复命令 {command.type}/{command.subtype}')
            try:
                kind, seq, response = await self.transport.receive(remaining)
            except TimeoutError:
                raise TimeoutError(f'手环未回复命令 {command.type}/{command.subtype}') from None
            if kind != 3:
                continue
            await self.transport.send(frame(1, seq))
            if len(response) < 2 or response[0] != 1:
                continue
            raw = response[2:]
            if response[1] == 2:
                if self.session is None:
                    continue
                raw = self.crypt(raw, decrypt=True)
            reply = pb.Command.FromString(raw)
            if (reply.type, reply.subtype) != (command.type, command.subtype):
                continue
            if reply.HasField('status') and reply.status != 0:
                raise RuntimeError(f'手环拒绝命令 {command.type}/{command.subtype}: status={reply.status}')
            if reply.type == 1 and reply.auth.HasField('status') and reply.auth.status != 0:
                raise RuntimeError(f'手环拒绝认证: status={reply.auth.status}')
            return reply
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
