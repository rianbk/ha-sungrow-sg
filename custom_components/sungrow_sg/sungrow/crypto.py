"""Sungrow's AES envelope for Modbus TCP, used by SG-D dongles.

Wire format of one encrypted frame::

    [0x01, 0x00, frame_length, padding] + AES-128-ECB(0x6868 + frame[2:] + 0xFF * padding)

The plaintext is an ordinary Modbus TCP frame whose two-byte transaction id is replaced
by 0x6868, padded with 0xFF to a 16-byte boundary. The session key is the dongle's
16-byte public key XOR a fixed vendor key. ECB is what the dongle firmware speaks;
there is no other interoperable mode.
"""

from __future__ import annotations

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

VENDOR_KEY = b"Grow#0*2Sun68CbE"
MAGIC = b"\x68\x68"
BLOCK = 16
ENVELOPE_HEADER_LEN = 4
# The envelope holds the frame length in one byte.
MAX_FRAME_LEN = 255

# A dongle that does not encrypt answers the key request with one of these.
_NO_CRYPTO = (b"\x00" * BLOCK, b"\xff" * BLOCK)


def is_encrypting(public_key: bytes) -> bool:
    """Return True if a key-request reply means the dongle encrypts its traffic."""
    return len(public_key) == BLOCK and public_key not in _NO_CRYPTO


def session_key(public_key: bytes) -> bytes:
    """Derive the AES-128 session key from the dongle's public key."""
    if len(public_key) != BLOCK:
        raise ValueError(f"public key must be {BLOCK} bytes, got {len(public_key)}")
    return bytes(p ^ v for p, v in zip(public_key, VENDOR_KEY))


class Envelope:
    """Seals outgoing and opens incoming Modbus TCP frames with one session key."""

    def __init__(self, key: bytes) -> None:
        self._cipher = Cipher(algorithms.AES(key), modes.ECB())

    def seal(self, frame: bytes) -> bytes:
        """Wrap one Modbus TCP frame."""
        if len(frame) > MAX_FRAME_LEN:
            raise ValueError(f"frame of {len(frame)} bytes exceeds {MAX_FRAME_LEN}")
        padding = BLOCK - len(frame) % BLOCK
        plain = MAGIC + frame[2:] + b"\xff" * padding
        enc = self._cipher.encryptor()
        body = enc.update(plain) + enc.finalize()
        return bytes((0x01, 0x00, len(frame), padding)) + body

    @staticmethod
    def body_length(header: bytes) -> int:
        """Return how many ciphertext bytes follow a 4-byte envelope header."""
        if len(header) != ENVELOPE_HEADER_LEN:
            raise ValueError("envelope header must be 4 bytes")
        length, padding = header[2], header[3]
        total = length + padding
        if total == 0 or total % BLOCK:
            raise ValueError(f"bad envelope header {header.hex()}")
        return total

    def open(self, header: bytes, body: bytes, transaction_id: bytes) -> bytes:
        """Unwrap one envelope, restoring the caller's transaction id."""
        if len(body) != self.body_length(header):
            raise ValueError("envelope body length does not match its header")
        dec = self._cipher.decryptor()
        plain = dec.update(body) + dec.finalize()
        return (transaction_id + plain[2:])[: header[2]]
