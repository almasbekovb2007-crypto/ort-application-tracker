import os
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Create a localhost HTTPS certificate and its local trust certificate.'

    def add_arguments(self, parser):
        parser.add_argument('directory', type=Path)

    def handle(self, directory, **options):
        directory.mkdir(parents=True, exist_ok=True)
        files = {name: directory / name for name in ('fullchain.pem', 'privkey.pem', 'local-ca.pem')}
        existing = [file.exists() for file in files.values()]
        if all(existing):
            certificate = x509.load_pem_x509_certificate(files['fullchain.pem'].read_bytes())
            if certificate.not_valid_after_utc > datetime.now(timezone.utc):
                self.stdout.write('Existing localhost certificate retained.')
                return
        if any(existing):
            raise CommandError('Use a fresh certificate directory or supply a complete, valid certificate pair.')

        now = datetime.now(timezone.utc)
        ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Bagyt Local CA')])
        leaf_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')])
        ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
              .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
              .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=365))
              .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
              .sign(ca_key, hashes.SHA256()))
        leaf = (x509.CertificateBuilder().subject_name(leaf_name).issuer_name(ca_name)
                .public_key(leaf_key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=180))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.SubjectAlternativeName([
                    x509.DNSName('localhost'), x509.IPAddress(ip_address('127.0.0.1')),
                ]), critical=False)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .sign(ca_key, hashes.SHA256()))
        key = leaf_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                     serialization.NoEncryption())
        with os.fdopen(os.open(files['privkey.pem'], os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as private:
            private.write(key)
        files['local-ca.pem'].write_bytes(ca.public_bytes(serialization.Encoding.PEM))
        files['fullchain.pem'].write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
        self.stdout.write('Created localhost certificate and local-ca.pem.')
