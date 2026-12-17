"""Génère SECRET_KEY, OM_WEBHOOK_SECRET et une nouvelle paire de clés VAPID.
Usage : python deploy/generer_cles.py   (puis copie les lignes dans .env)
"""
import base64
import secrets

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

cle = ec.generate_private_key(ec.SECP256R1())
pem = cle.private_bytes(serialization.Encoding.PEM,
                        serialization.PrivateFormat.TraditionalOpenSSL,
                        serialization.NoEncryption())
pub = cle.public_key().public_bytes(serialization.Encoding.X962,
                                     serialization.PublicFormat.UncompressedPoint)

print(f"SECRET_KEY={secrets.token_hex(32)}")
print(f"OM_WEBHOOK_SECRET={secrets.token_hex(32)}")
print(f"VAPID_PUBLIC_KEY={base64.urlsafe_b64encode(pub).decode().rstrip('=')}")
print(f"VAPID_PRIVATE_KEY={base64.urlsafe_b64encode(pem).decode().rstrip('=')}")
