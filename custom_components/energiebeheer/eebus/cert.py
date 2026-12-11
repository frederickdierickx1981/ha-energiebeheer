"""SHIP certificate and SKI (ship-go cert/cert.go): self-signed ECDSA P-256, SKI = SHA-1 of the public point."""

from __future__ import annotations

import datetime
import hashlib
import secrets
import ssl
import tempfile
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

# SHIP 9.1: AES_128_CBC_SHA256 is required, AES_128_GCM_SHA256 optional.
SHIP_CIPHERS = "ECDHE-ECDSA-AES128-SHA256:ECDHE-ECDSA-AES128-GCM-SHA256"


def _ski(key: ec.EllipticCurvePublicKey) -> bytes:
    point = key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return hashlib.sha1(point).digest()  # noqa: S324 - mandated by SHIP


def create_certificate(common_name: str) -> tuple[str, str]:
    """Return (certificate PEM, private key PEM)."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "BE"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Energiebeheer"),
            x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, "Energiebeheer"),
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
        ]
    )
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(secrets.randbits(130))
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), critical=True)
        .add_extension(x509.SubjectKeyIdentifier(_ski(key.public_key())), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode(), key_pem.decode()


def _ski_of(cert: x509.Certificate) -> str:
    public_key = cert.public_key()
    if not isinstance(public_key, ec.EllipticCurvePublicKey):
        raise ValueError("SHIP requires an ECDSA certificate")
    return _ski(public_key).hex()


def ski_from_pem(pem: str) -> str:
    return _ski_of(x509.load_pem_x509_certificate(pem.encode()))


def ski_from_der(der: bytes) -> str:
    return _ski_of(x509.load_der_x509_certificate(der))


def normalize_ski(ski: str) -> str:
    return ski.replace(" ", "").replace("-", "").lower()


def is_valid_ski(ski: str) -> bool:
    ski = normalize_ski(ski)
    return len(ski) == 40 and all(c in "0123456789abcdef" for c in ski)


def ssl_context(cert_pem: str, key_pem: str, *, server: bool = False) -> ssl.SSLContext:
    """Blocking (reads the key files): call it in an executor."""
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH if server else ssl.Purpose.SERVER_AUTH)
    ctx.check_hostname = False
    # Peers are self-signed; trust is the SKI check after the TLS handshake (SHIP 12.1).
    ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.set_ciphers(SHIP_CIPHERS)
    with tempfile.TemporaryDirectory() as tmp:
        cert_file, key_file = Path(tmp, "cert.pem"), Path(tmp, "key.pem")
        cert_file.write_text(cert_pem)
        key_file.write_text(key_pem)
        ctx.load_cert_chain(cert_file, key_file)
    return ctx
