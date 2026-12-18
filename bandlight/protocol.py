"""MiWear BLE V2 / Vela SPP framing. See THIRD_PARTY_NOTICES.md."""
import struct

def crc16(data):
    value = 0
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ (0xA001 if value & 1 else 0)
    return value

def frame(kind, seq, body=b''):
    if len(body) > 65535:
        raise ValueError('Frame too large')
    return b'\xa5\xa5' + struct.pack('<BBHH', kind, seq & 255, len(body), crc16(body)) + body

class Decoder:
    def __init__(self):
        self.buffer = bytearray()
    def feed(self, data):
        self.buffer.extend(data)
        output = []
        while True:
            pos = self.buffer.find(b'\xa5\xa5')
            if pos < 0:
                self.buffer[:] = self.buffer[-1:] if self.buffer[-1:] == b'\xa5' else b''
                break
            del self.buffer[:pos]
            if len(self.buffer) < 8:
                break
            kind, seq, size, checksum = struct.unpack_from('<BBHH', self.buffer, 2)
            if len(self.buffer) < size + 8:
                break
            body = bytes(self.buffer[8:8+size])
            if crc16(body) != checksum:
                del self.buffer[0]
                continue
            output.append((kind & 15, seq, body))
            del self.buffer[:size+8]
        return output
