"""Validated Band 9 artifacts for the traffic-light states."""
from hashlib import sha256
from .events import ROOT

FACES = {
    'working': ('167219941', 'Codex Working', '4691e6284b28baaa179e3ddb5dcc0da73a0dd9ff103341b68928fd620d65861e'),
    'attention': ('167219942', 'Codex Waiting', '1d962bcdc61420fe40cda007a6c0f9af46ebc267d2a19b0392f65653d7c9a372'),
    'idle': ('167219943', 'Codex Ready', 'ea9dc4cc9c17bccb42f8b882b15202e2edcef0251c8b4a08165def9137ba0406'),
}

def face_data(state):
    face_id, name, digest = FACES[state]
    payload = (ROOT / 'watchfaces' / f'{state}.face').read_bytes()
    if sha256(payload).hexdigest() != digest:
        raise ValueError(f'{name} 表盘文件校验失败')
    return face_id, name, payload
