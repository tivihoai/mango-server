"""Test Ed25519 thuan Python (mangoclient.ed25519_verify) doi chieu voi
thu vien `cryptography`: ky bang cryptography -> verify bang module
thuan Python phai True; sua 1 byte chu ky / doi version / doi hash /
doi khoa -> False. Chay duoc tren Linux (khong can Windows).
"""
import base64
import hashlib
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "client-2.0", "client"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))

from mangoclient.ed25519_verify import (
    public_key_bytes_from_pem,
    signed_payload,
    verify,
    verify_package,
)


def _make_keypair():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519
    priv = ed25519.Ed25519PrivateKey.generate()
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    pub_raw = priv.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw)
    return priv, pub_pem, pub_raw


def _sign(priv, version, sha256_hex):
    return priv.sign(signed_payload(version, sha256_hex))


class TestEd25519Verify(unittest.TestCase):
    def test_verify_ok_against_cryptography(self):
        priv, pub_pem, pub_raw = _make_keypair()
        payload = signed_payload("2.2.1", "ab" * 32)
        sig = priv.sign(payload)
        self.assertTrue(verify(pub_raw, payload, sig))
        self.assertTrue(verify_package(pub_pem, "2.2.1", "ab" * 32,
                                       base64.b64encode(sig).decode("ascii")))

    def test_tampered_signature_fails(self):
        priv, pub_pem, pub_raw = _make_keypair()
        sig = bytearray(_sign(priv, "2.2.1", "ab" * 32))
        sig[10] ^= 0x01
        self.assertFalse(verify(pub_raw, signed_payload("2.2.1", "ab" * 32),
                                bytes(sig)))
        self.assertFalse(verify_package(pub_pem, "2.2.1", "ab" * 32,
                                        base64.b64encode(bytes(sig)).decode("ascii")))

    def test_wrong_version_or_hash_fails(self):
        priv, pub_pem, _ = _make_keypair()
        sig = _sign(priv, "2.2.1", "ab" * 32)
        sig_b64 = base64.b64encode(sig).decode("ascii")
        self.assertFalse(verify_package(pub_pem, "2.2.2", "ab" * 32, sig_b64))
        self.assertFalse(verify_package(pub_pem, "2.2.1", "cd" * 32, sig_b64))

    def test_wrong_key_fails(self):
        priv, pub_pem, _ = _make_keypair()
        _priv2, pub_pem2, _ = _make_keypair()
        sig = _sign(priv, "2.2.1", "ab" * 32)
        sig_b64 = base64.b64encode(sig).decode("ascii")
        self.assertFalse(verify_package(pub_pem2, "2.2.1", "ab" * 32, sig_b64))

    def test_bad_inputs_return_false_not_raise(self):
        priv, pub_pem, pub_raw = _make_keypair()
        sig = _sign(priv, "2.2.1", "ab" * 32)
        self.assertFalse(verify(pub_raw, b"x", b"ngan"))
        self.assertFalse(verify(b"ngan", b"x", sig))
        self.assertFalse(verify_package(pub_pem, "2.2.1", "ab" * 32, "!!!"))
        self.assertFalse(verify_package("khong-phai-pem", "2.2.1", "ab" * 32,
                                        base64.b64encode(sig).decode("ascii")))
        # S >= L bi tu choi.
        bad_sig = sig[:32] + (2 ** 253).to_bytes(32, "little")
        self.assertFalse(verify(pub_raw, signed_payload("2.2.1", "ab" * 32),
                                bad_sig))

    def test_public_key_from_pem(self):
        _priv, pub_pem, pub_raw = _make_keypair()
        self.assertEqual(public_key_bytes_from_pem(pub_pem), pub_raw)
        with self.assertRaises(ValueError):
            public_key_bytes_from_pem("khong-phai-pem")

    def test_matches_server_signer(self):
        # Ky bang PackageSigner cua Server -> verify bang client.
        import tempfile

        from mangoserver.packages import PackageSigner
        signer = PackageSigner(os.path.join(tempfile.mkdtemp(), "signing_key.pem"))
        version, sha = "2.2.1", hashlib.sha256(b"fake-zip").hexdigest()
        sig = signer.sign(version, sha)
        self.assertTrue(verify_package(signer.public_key_pem(), version, sha, sig))
        self.assertTrue(PackageSigner.verify(signer.public_key_pem(), version, sha, sig))


if __name__ == "__main__":
    unittest.main()
