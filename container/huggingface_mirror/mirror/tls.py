import ipaddress
import re
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .settings import write_private


def names_from(value):
    names = []
    for pair in value.split(","):
        kind, _, name = pair.strip().partition(":")
        if kind == "IP":
            names.append(x509.IPAddress(ipaddress.ip_address(name)))
        elif kind == "DNS" and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", name):
            names.append(x509.DNSName(name))
        else:
            raise ValueError("TLS_SAN muss DNS:Namen und IP:Adressen durch Kommas trennen.")
    return x509.SubjectAlternativeName(names)


def certificate(subject, issuer, key, now, days):
    return (
        x509.CertificateBuilder().subject_name(subject).issuer_name(issuer)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=days))
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
    )


def write_key(path, key):
    write_private(path, key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))


def prepare_tls(settings):
    custom_cert = settings.tls / "cert.pem"
    custom_key = settings.tls / "key.pem"
    if custom_cert.exists() or custom_key.exists():
        if not custom_cert.is_file() or not custom_key.is_file():
            raise ValueError("Für eigenes TLS werden cert.pem und key.pem gemeinsam benötigt.")
        return custom_cert, custom_key

    san = names_from(settings.tls_san)
    now = datetime.now(timezone.utc)
    ca_cert_path = settings.state / "tls-ca.crt"
    ca_key_path = settings.state / "tls-ca.key"
    leaf_cert_path = settings.state / "tls-server.crt"
    leaf_key_path = settings.state / "tls-server.key"

    if ca_cert_path.exists() != ca_key_path.exists():
        raise ValueError("Das TLS-CA-Zertifikat und der Schlüssel müssen gemeinsam wiederhergestellt werden.")
    if ca_cert_path.exists():
        ca_cert = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())
        ca_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), password=None)
        if ca_cert.not_valid_after_utc <= now + timedelta(days=30):
            raise ValueError("Das Zertifikat der lokalen CA läuft ab. Bitte ein neues Vertrauenszertifikat einrichten.")
    else:
        ca_key = ec.generate_private_key(ec.SECP256R1())
        ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Hugging Face Mirror lokale CA")])
        ca_cert = (
            certificate(ca_name, ca_name, ca_key, now, 3650)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, None, None), critical=True)
            .sign(ca_key, hashes.SHA256())
        )
        write_key(ca_key_path, ca_key)
        write_private(ca_cert_path, ca_cert.public_bytes(serialization.Encoding.PEM))

    public_cert = settings.tls / "ca.crt"
    pem = ca_cert.public_bytes(serialization.Encoding.PEM)
    if not public_cert.exists() or public_cert.read_bytes() != pem:
        # The mounted directory exposes the public certificate to the NAS operator.
        temporary = public_cert.with_suffix(".tmp")
        temporary.write_bytes(pem)
        temporary.chmod(0o644)
        temporary.replace(public_cert)

    if leaf_cert_path.exists() and leaf_key_path.exists():
        leaf = x509.load_pem_x509_certificate(leaf_cert_path.read_bytes())
        leaf_key = serialization.load_pem_private_key(leaf_key_path.read_bytes(), password=None)
        if (
            leaf.not_valid_after_utc > now + timedelta(days=14)
            and leaf.issuer == ca_cert.subject
            and leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value == san
            and leaf.public_key().public_numbers() == leaf_key.public_key().public_numbers()
            and leaf.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value.key_identifier
                == x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()).digest
        ):
            return leaf_cert_path, leaf_key_path

    days = max(1, min(365, (ca_cert.not_valid_after_utc - now).days))
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Hugging Face Mirror")])
    leaf = (
        certificate(name, ca_cert.subject, leaf_key, now, days)
        .add_extension(san, critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, None, None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    write_key(leaf_key_path, leaf_key)
    write_private(leaf_cert_path, leaf.public_bytes(serialization.Encoding.PEM))
    return leaf_cert_path, leaf_key_path
