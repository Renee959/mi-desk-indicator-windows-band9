"""
Criptografia do protocolo Xiaomi (Mi Band 8 e outros "encrypted").

Portado de Gadgetbridge: service/devices/xiaomi/XiaomiAuthService.java (AGPL-3.0).

Resumo:
  1. O app manda um nonce aleatório de 16 bytes (phone_nonce).
  2. A pulseira responde com watch_nonce (16 bytes) + hmac.
  3. Os dois lados derivam 64 bytes com HMAC-SHA256 ("miwear-auth"):
       [0:16]  chave de decriptação (pulseira -> PC)
       [16:32] chave de encriptação (PC -> pulseira)
       [32:36] nonce base de decriptação
       [36:40] nonce base de encriptação
  4. Cada mensagem vai em AES-CCM com tag de 4 bytes e nonce de 12 bytes:
       nonce_base(4) + 0(u32 LE) + contador(u32 LE)
"""
from __future__ import annotations

import hashlib
import hmac
import struct
from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers.aead import AESCCM

MIWEAR_AUTH = b"miwear-auth"
TAG_LEN = 4


def parse_auth_key(text: str) -> bytes:
    """Aceita a chave com ou sem '0x' (32 caracteres hex)."""
    s = text.strip().lower()
    if s.startswith("0x"):
        s = s[2:]
    key = bytes.fromhex(s)
    if len(key) != 16:
        raise ValueError(f"A chave precisa ter 16 bytes (32 hex), veio {len(key)} bytes")
    return key


def hmac_sha256(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def derive_session(secret_key: bytes, phone_nonce: bytes, watch_nonce: bytes) -> bytes:
    """computeAuthStep3Hmac: devolve 64 bytes de material de sessão (estilo HKDF-expand)."""
    prk = hmac_sha256(phone_nonce + watch_nonce, secret_key)
    out = b""
    tmp = b""
    counter = 1
    while len(out) < 64:
        tmp = hmac_sha256(prk, tmp + MIWEAR_AUTH + bytes([counter]))
        out += tmp
        counter += 1
    return out[:64]


@dataclass
class Session:
    decryption_key: bytes
    encryption_key: bytes
    decryption_nonce: bytes
    encryption_nonce: bytes

    @classmethod
    def from_handshake(cls, secret_key: bytes, phone_nonce: bytes, watch_nonce: bytes) -> "Session":
        m = derive_session(secret_key, phone_nonce, watch_nonce)
        return cls(m[0:16], m[16:32], m[32:36], m[36:40])

    def watch_hmac_ok(self, phone_nonce: bytes, watch_nonce: bytes, watch_hmac: bytes) -> bool:
        expected = hmac_sha256(self.decryption_key, watch_nonce + phone_nonce)
        return hmac.compare_digest(expected, watch_hmac)

    def encrypted_nonces(self, phone_nonce: bytes, watch_nonce: bytes) -> bytes:
        return hmac_sha256(self.encryption_key, phone_nonce + watch_nonce)

    def encrypt(self, plaintext: bytes, counter: int) -> bytes:
        nonce = self.encryption_nonce + struct.pack("<II", 0, counter)
        return AESCCM(self.encryption_key, tag_length=TAG_LEN).encrypt(nonce, plaintext, None)

    def decrypt(self, ciphertext: bytes) -> bytes:
        # A pulseira sempre usa contador 0 nas mensagens que manda.
        nonce = self.decryption_nonce + struct.pack("<II", 0, 0)
        return AESCCM(self.decryption_key, tag_length=TAG_LEN).decrypt(nonce, ciphertext, None)
