"""Generate local Root CA and TLS server certificates for FF7FS preservation server."""
import datetime
import hashlib
import os
import subprocess
from cryptography import x509
from cryptography.x509.oid import NameOID
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CERT_DIR = os.environ.get("FF7FS_CERT_DIR") or os.path.join(PROJECT_ROOT, "build", "certs")
os.makedirs(CERT_DIR, exist_ok=True)


def android_subject_hash_old(cert: x509.Certificate) -> str:
    """Compute OpenSSL -subject_hash_old (MD5 of canonical DER subject) used by Android /system/etc/security/cacerts."""
    der = cert.subject.public_bytes()
    digest = hashlib.md5(der).digest()
    val = int.from_bytes(digest[:4], "little")
    return f"{val:08x}"


def main():
    now = datetime.datetime.now(datetime.timezone.utc)

    # 1. Root CA
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME, "US"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "FF7FS Preservation Local CA"),
        x509.NameAttribute(NameOID.COMMON_NAME, "FF7FS Preservation Local CA"),
    ])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True,
                crl_sign=True, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )

    ca_pem = ca_cert.public_bytes(serialization.Encoding.PEM)
    ca_key_pem = ca_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    with open(os.path.join(CERT_DIR, "ff7fs_ca.crt"), "wb") as f:
        f.write(ca_pem)
    with open(os.path.join(CERT_DIR, "ff7fs_ca.key"), "wb") as f:
        f.write(ca_key_pem)

    # 2. Leaf server cert for *.ffviifs.com and prod-auth.ffviifs.com
    srv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    srv_name = x509.Name([
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "FF7FS Local Server"),
        x509.NameAttribute(NameOID.COMMON_NAME, "prod-auth.ffviifs.com"),
    ])
    san = x509.SubjectAlternativeName([
        x509.DNSName("prod-auth.ffviifs.com"),
        x509.DNSName("*.ffviifs.com"),
        x509.DNSName("*.aws.ast.ent.ate.am"),
        x509.DNSName("localhost"),
    ])
    srv_cert = (
        x509.CertificateBuilder()
        .subject_name(srv_name)
        .issuer_name(ca_name)
        .public_key(srv_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1825))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(san, critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    with open(os.path.join(CERT_DIR, "server.crt"), "wb") as f:
        f.write(srv_cert.public_bytes(serialization.Encoding.PEM))
    with open(os.path.join(CERT_DIR, "server.key"), "wb") as f:
        f.write(srv_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        ))

    h = android_subject_hash_old(ca_cert)
    with open(os.path.join(CERT_DIR, f"{h}.0"), "wb") as f:
        f.write(ca_pem)

    print(f"Generated CA & server certs in {CERT_DIR}")
    print(f"  CA cert:        {os.path.join(CERT_DIR, 'ff7fs_ca.crt')}")
    print(f"  Android CA:     {os.path.join(CERT_DIR, f'{h}.0')}")
    print(f"  Server cert:    {os.path.join(CERT_DIR, 'server.crt')}")


if __name__ == "__main__":
    main()
