"""ينشئ مفتاح توقيع التطبيق مرة واحدة فقط. / Crée la clé de signature (une seule fois).

    pip install cryptography
    python android/make_key.py

الناتج في مجلد PrintCanon-key داخل مجلد المستخدم، خارج المشروع. احتفظ بنسخة احتياطية منه:
إذا ضاع المفتاح فلن يمكن تحديث التطبيق دون حذفه، ومن يملكه يستطيع توقيع تحديثات باسمك.
"""
import base64
import datetime
import secrets
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import BestAvailableEncryption, pkcs12
from cryptography.x509.oid import NameOID

for stream in (sys.stdout, sys.stderr):  # نافذة ويندوز قد لا تدعم العربية
    stream.reconfigure(encoding="utf-8", errors="replace")

out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / "PrintCanon-key"
if out.exists():
    sys.exit(f"المجلد موجود، ولن أستبدل مفتاحًا / Le dossier existe déjà : {out}")

password = secrets.token_urlsafe(24)
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Print Canon")])
now = datetime.datetime.now(datetime.timezone.utc)
cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=365 * 30)).sign(key, hashes.SHA256()))
data = pkcs12.serialize_key_and_certificates(b"printcanon", key, cert, None, BestAvailableEncryption(password.encode()))

out.mkdir(parents=True)
(out / "printcanon.p12").write_bytes(data)
(out / "ANDROID_KEYSTORE_B64.txt").write_text(base64.b64encode(data).decode())
(out / "ANDROID_KEYSTORE_PASSWORD.txt").write_text(password)
print(f"تم / Terminé : {out}")
print("GitHub > Settings > Secrets and variables > Actions > New repository secret :")
print("  ANDROID_KEYSTORE_B64, ANDROID_KEYSTORE_PASSWORD  (المحتوى من الملفين / contenu des deux fichiers)")
