import unittest
from bandlight.protocol import Decoder, crc16, frame

class ProtocolTests(unittest.TestCase):
    def test_known_session_config(self):
        body=bytes.fromhex('0101030001000002020000fc03020020000402001027')
        self.assertEqual(frame(2,0,body).hex(),'a5a5020016001d4d0101030001000002020000fc03020020000402001027')
    def test_crc_reference(self):
        self.assertEqual(crc16(b'123456789'),0xbb3d)
    def test_split_magic_and_multiple_frames(self):
        d=Decoder()
        raw=frame(3,255,b'one')+frame(1,0)
        self.assertEqual(d.feed(b'garbage'+raw[:1]),[])
        self.assertEqual(d.feed(raw[1:7]),[])
        self.assertEqual(d.feed(raw[7:]),[(3,255,b'one'),(1,0,b'')])
    def test_corrupt_frame_resynchronizes(self):
        d=Decoder()
        bad=bytearray(frame(3,1,b'bad'))
        bad[-1]^=1
        self.assertEqual(d.feed(bad+frame(3,2,b'good')),[(3,2,b'good')])
    def test_truncated_body_waits(self):
        d=Decoder()
        raw=frame(3,1,b'12345')
        self.assertEqual(d.feed(raw[:-1]),[])
        self.assertEqual(d.feed(raw[-1:]),[(3,1,b'12345')])

if __name__=='__main__':
    unittest.main()
