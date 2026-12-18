import asyncio
import ctypes
import logging
import select
from uuid import UUID
from .protocol import Decoder
from .windows_scan import refresh_device

log = logging.getLogger('bandlight.client')

class BleV2:
    async def connect(self, address):
        from bleak import BleakClient, BleakScanner
        from bleak.backends.device import BLEDevice
        self.queue = asyncio.Queue()
        self.decoder = Decoder()
        device = await BleakScanner.find_device_by_address(address, timeout=5)
        if device is None:
            # A paired device can stop advertising while still reachable.
            device = BLEDevice(address, 'Xiaomi Smart Band 9', None)
        def disconnected(_):
            self.queue.put_nowait(None)
        self.client = BleakClient(device, timeout=13, disconnected_callback=disconnected,
                                  winrt={'use_cached_services': False})
        await self.client.connect()
        self.write = self.client.services.get_characteristic('0000005f-0000-1000-8000-00805f9b34fb')
        if self.write is None:
            raise RuntimeError('设备未提供 BLE V2 的 5f 特征')
        def receive(_, data):
            for packet in self.decoder.feed(data):
                self.queue.put_nowait(packet)
        await self.client.start_notify('0000005e-0000-1000-8000-00805f9b34fb', receive)
    async def send(self, data):
        size = min(244, self.write.max_write_without_response_size)
        for offset in range(0, len(data), size):
            await self.client.write_gatt_char(self.write, data[offset:offset+size], response=False)
    async def receive(self, timeout=10):
        packet = await asyncio.wait_for(self.queue.get(), timeout)
        if packet is None:
            raise ConnectionError('Windows 报告手环 BLE 已断开')
        return packet
    async def close(self):
        if hasattr(self, 'client'):
            await self.client.disconnect()

class NativeSpp:
    """Use native WinSock, with the same fallback order as AstroBox."""
    async def connect(self, address):
        self.decoder = Decoder()
        self.pending = []
        self.sock = None
        self.started = False
        self.ws = ctypes.WinDLL('ws2_32.dll')
        for name in ('connect', 'send', 'recv'):
            getattr(self.ws, name).restype = ctypes.c_int
        self.ws.socket.restype = ctypes.c_size_t
        self.ws.socket.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
        self.ws.connect.argtypes = [ctypes.c_size_t, ctypes.c_void_p, ctypes.c_int]
        self.ws.send.argtypes = [ctypes.c_size_t, ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        self.ws.recv.argtypes = self.ws.send.argtypes
        self.ws.closesocket.argtypes = [ctypes.c_size_t]
        self.ws.ioctlsocket.argtypes = [ctypes.c_size_t, ctypes.c_long, ctypes.POINTER(ctypes.c_ulong)]
        self.ws.getsockopt.argtypes = [ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
        startup = ctypes.create_string_buffer(512)
        if self.ws.WSAStartup(0x0202, startup):
            raise OSError('WSAStartup failed')
        self.started = True
        errors = []
        for name, channel, service in (
            ('通道 5', 5, None),
            ('主动搜索后重试通道 5', 5, None),
            ('通道 1', 1, None),
            ('SPP 服务发现', 0xffffffff, UUID('00001101-0000-1000-8000-00805f9b34fb')),
        ):
            try:
                if name == '主动搜索后重试通道 5':
                    log.info('首次直连失败，主动搜索经典蓝牙设备')
                    await asyncio.to_thread(refresh_device, address)
                await self.connect_socket(address, channel, service)
                self.endpoint = name
                return
            except OSError as error:
                errors.append(f'{name} {error}')
                self.close_socket()
        raise OSError('；'.join(errors))

    async def connect_socket(self, address, channel, service):
        self.sock = self.ws.socket(32, 1, 3)
        if self.sock == ctypes.c_size_t(-1).value:
            raise OSError(f'无法创建 RFCOMM socket ({self.ws.WSAGetLastError()})')
        class Address(ctypes.Structure):
            _pack_ = 1
            _fields_ = [('family', ctypes.c_ushort), ('address', ctypes.c_ulonglong), ('uuid', ctypes.c_ubyte*16), ('port', ctypes.c_ulong)]
        addr = Address(family=32, address=int(address.replace(':',''), 16), port=channel)
        if service is not None:
            addr.uuid[:] = service.bytes_le
        mode = ctypes.c_ulong(1)
        if self.ws.ioctlsocket(self.sock, -2147195266, ctypes.byref(mode)):
            raise OSError(f'无法设置 RFCOMM socket 模式: {self.ws.WSAGetLastError()}')
        result = self.ws.connect(self.sock, ctypes.byref(addr), ctypes.sizeof(addr))
        if result and self.ws.WSAGetLastError() not in (10035, 10036):
            raise OSError(f'RFCOMM connect: {self.ws.WSAGetLastError()}')
        if result:
            _, writable, failed = await asyncio.to_thread(select.select, [], [self.sock], [self.sock], 9)
            if not writable and not failed:
                raise OSError('连接超时')
            error = ctypes.c_int()
            size = ctypes.c_int(ctypes.sizeof(error))
            if self.ws.getsockopt(self.sock, 0xffff, 0x1007, ctypes.byref(error), ctypes.byref(size)):
                raise OSError(f'RFCOMM 查询失败: {self.ws.WSAGetLastError()}')
            if failed or not writable or error.value:
                raise OSError(f'连接失败 ({error.value})')
    async def send(self, data):
        offset = 0
        end = asyncio.get_running_loop().time()+10
        while offset < len(data):
            part = data[offset:]
            buf = ctypes.create_string_buffer(part)
            count = self.ws.send(self.sock, buf, len(part), 0)
            if count <= 0:
                if self.ws.WSAGetLastError() == 10035 and asyncio.get_running_loop().time() < end:
                    await asyncio.sleep(.01)
                    continue
                raise OSError('RFCOMM send failed')
            offset += count
    async def receive(self, timeout=10):
        end = asyncio.get_running_loop().time()+timeout
        while not self.pending:
            if asyncio.get_running_loop().time() >= end:
                raise TimeoutError('RFCOMM response timeout')
            readable, _, _ = await asyncio.to_thread(select.select, [self.sock], [], [], .1)
            if readable:
                buf = ctypes.create_string_buffer(4096)
                size = self.ws.recv(self.sock, buf, 4096, 0)
                if size <= 0:
                    raise OSError('RFCOMM connection closed')
                self.pending.extend(self.decoder.feed(buf.raw[:size]))
        return self.pending.pop(0)
    def close_socket(self):
        if self.sock is not None and self.sock != ctypes.c_size_t(-1).value:
            self.ws.closesocket(self.sock)
        self.sock = None

    async def close(self):
        self.close_socket()
        if self.started:
            self.ws.WSACleanup()
            self.started = False
