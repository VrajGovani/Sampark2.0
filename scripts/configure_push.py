"""Create a stable Web Push key pair in local .env without printing secrets."""
import base64
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from dotenv import dotenv_values, set_key


def encoded(value):
    return base64.urlsafe_b64encode(value).rstrip(b'=').decode()


def main():
    path = Path(__file__).resolve().parent.parent / '.env'
    values = dotenv_values(path)
    public, private = values.get('VAPID_PUBLIC_KEY'), values.get('VAPID_PRIVATE_KEY')
    if bool(public) != bool(private):
        raise SystemExit('Only one VAPID key is configured. Restore the matching pair before continuing.')
    if not public:
        key = ec.generate_private_key(ec.SECP256R1())
        set_key(str(path), 'VAPID_PRIVATE_KEY', encoded(key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())))
        set_key(str(path), 'VAPID_PUBLIC_KEY', encoded(key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)))
        print('Generated and saved VAPID keys privately in .env.')
    else:
        print('Existing VAPID key pair preserved.')
    if not values.get('VAPID_SUBJECT'):
        sender = (values.get('BREVO_FROM_EMAIL') or '').strip()
        if '@' in sender:
            set_key(str(path), 'VAPID_SUBJECT', 'mailto:' + sender)
            print('Set VAPID contact from the existing sender address.')
        else:
            print('Set VAPID_SUBJECT to mailto:your-contact-address in .env and on your host.')
    print('Copy VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY and VAPID_SUBJECT from .env to your hosting environment, then redeploy.')


if __name__ == '__main__':
    main()
