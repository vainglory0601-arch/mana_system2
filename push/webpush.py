"""Web Push without extra packages: VAPID (RFC 8292) and message encryption (RFC 8291, aes128gcm),
built on the `cryptography` package. Works with Chrome / Android (FCM), Safari / iPhone (Apple), Firefox and Edge."""
import base64
import hashlib
import hmac
import json
import os
import struct
import threading
import time
from urllib.parse import urlsplit

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# Only the browsers' own push services: the server never posts to an address a page made up.
PUSH_HOSTS = (".googleapis.com", ".push.apple.com", ".push.services.mozilla.com", ".notify.windows.com")
MAX_PAYLOAD = 3000


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s):
    s = str(s).strip()
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def endpoint_ok(url):
    try:
        u = urlsplit(url)
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return u.scheme == "https" and not u.username and any(host.endswith(h) or host == h[1:] for h in PUSH_HOSTS)


def _pub_bytes(key):
    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


# ── keys ───────────────────────────────────────────────────────────────────
_lock = threading.Lock()
_keys = None


def _load_private(text):
    text = (text or "").strip()
    if text.startswith("-----BEGIN"):
        return serialization.load_pem_private_key(text.encode(), password=None)
    raw = unb64u(text)                      # the 32-byte secret number, as most VAPID tools print it
    return ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())


def keys():
    """(private key object, public key as base64url). From the environment, else from the database (made once)."""
    global _keys
    if _keys is not None:
        return _keys
    with _lock:
        if _keys is not None:
            return _keys
        env_priv = os.environ.get("VAPID_PRIVATE_KEY", "")
        if env_priv:
            priv = _load_private(env_priv)
            _keys = (priv, b64u(_pub_bytes(priv)))
            return _keys
        from django.db import IntegrityError, transaction
        from .models import PushKeys
        row = PushKeys.objects.filter(pk=1).first()
        if row is None:
            priv = ec.generate_private_key(ec.SECP256R1())
            pem = priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                     serialization.NoEncryption()).decode()
            try:
                with transaction.atomic():
                    row = PushKeys.objects.create(pk=1, public_key=b64u(_pub_bytes(priv)), private_key=pem)
            except IntegrityError:          # another server process made it at the same moment
                row = PushKeys.objects.get(pk=1)
        priv = _load_private(row.private_key)
        _keys = (priv, b64u(_pub_bytes(priv)))
        return _keys


def public_key():
    return keys()[1]


# ── VAPID ──────────────────────────────────────────────────────────────────
_jwt_cache = {}


def vapid_header(endpoint, sub):
    """Authorization header that proves the message comes from this site (valid 12 h, reused for 6 h)."""
    u = urlsplit(endpoint)
    aud = f"{u.scheme}://{u.netloc}"
    now = int(time.time())
    priv, pub = keys()
    hit = _jwt_cache.get((aud, sub, pub))
    if hit and hit[0] - now > 6 * 3600:
        return hit[1]
    exp = now + 12 * 3600
    head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    body = b64u(json.dumps({"aud": aud, "exp": exp, "sub": sub}, separators=(",", ":")).encode())
    der = priv.sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    sig = b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    value = f"vapid t={head}.{body}.{sig}, k={pub}"
    _jwt_cache[(aud, sub, pub)] = (exp, value)
    return value


# ── encryption (RFC 8291) ──────────────────────────────────────────────────
def _hkdf(salt, ikm, info, length):
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:length]


def encrypt(data, p256dh, auth, _server_key=None, _salt=None):
    """Encrypt `data` (bytes) for one browser subscription. Returns the request body (aes128gcm, one record)."""
    ua_pub = unb64u(p256dh)
    auth_secret = unb64u(auth)
    ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub)
    as_priv = _server_key or ec.generate_private_key(ec.SECP256R1())
    as_pub = _pub_bytes(as_priv)
    shared = as_priv.exchange(ec.ECDH(), ua_key)
    ikm = _hkdf(auth_secret, shared, b"WebPush: info\x00" + ua_pub + as_pub, 32)
    salt = _salt or os.urandom(16)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    cipher = AESGCM(cek).encrypt(nonce, data + b"\x02", None)
    return salt + struct.pack("!IB", 4096, len(as_pub)) + as_pub + cipher


def send(sub, payload, ttl=86400, urgency="normal", topic=""):
    """Send one notification. Returns the push service's HTTP status (201 = accepted, 404 / 410 = phone gone)."""
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    if len(data) > MAX_PAYLOAD:
        raise ValueError("payload too big")
    if not endpoint_ok(sub.endpoint):
        return 410
    host = sub.host or "localhost"
    headers = {
        "TTL": str(int(ttl)),
        "Urgency": urgency,
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "Authorization": vapid_header(sub.endpoint, f"https://{host}"),
    }
    if topic:
        headers["Topic"] = topic[:32]
    r = requests.post(sub.endpoint, data=encrypt(data, sub.p256dh, sub.auth), headers=headers, timeout=10)
    return r.status_code
