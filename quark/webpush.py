"""Web Push for `quark web` installed as an app (PWA): the phone's browser gives a subscription
(an address at its push service, such as Google's for Chrome, and two keys), and Quark sends the
notice there, encrypted for that browser only (RFC 8291) and signed with this computer's own
VAPID key (RFC 8292). The service worker (desktop/web/sw.js) shows it; tapping it opens the
conversation. It's the second channel beside ntfy: nothing to install, but it needs the browser's
push service (Chrome uses Google's), and an installed app on Android for it to be reliable.

Kept in ~/.quark/web-push.json (0600): the VAPID key pair and the subscriptions, each tied to the
device that made it, so revoking a device (`quark web --revoke`) also stops its notices.

Needs the `cryptography` package (`pip install "quark-ai[push]"`, or `pipx inject quark-ai
cryptography`). Without it everything else works and the page just doesn't offer it.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import socket
import struct
import sys
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from . import config

TTL = 6 * 3600  # seconds the push service keeps a notice for a phone that's offline
RECORD_SIZE = 4096
CONTACT = "https://github.com/rmoya81/Quark"  # the VAPID "sub": who sends, for the push service
MAX_SUBSCRIPTIONS = 20
INSTALL_HINT = 'Web Push needs the `cryptography` package: pip install "quark-ai[push]" (or pipx inject quark-ai cryptography).'


def push_path() -> Path:
    return config.CONFIG_DIR / "web-push.json"


def available() -> bool:
    try:
        import cryptography.hazmat.primitives.asymmetric.ec  # noqa: F401
    except ImportError:
        return False
    return True


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    """HKDF-SHA256 with a single block of output (all that Web Push needs)."""
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:length]


def encrypt(payload: bytes, p256dh: str, auth: str, *, salt: bytes | None = None, private=None) -> bytes:
    """The body of a Web Push message: `payload` encrypted for the browser with the "aes128gcm"
    content coding (RFC 8291, RFC 8188), in one record. `salt`, `private`: for tests only."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    ua_public = unb64url(p256dh)
    auth_secret = unb64url(auth)
    if len(ua_public) != 65 or len(auth_secret) < 16:
        raise ValueError("Not a Web Push subscription key.")
    browser_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    own = private or ec.generate_private_key(ec.SECP256R1())
    as_public = own.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = own.exchange(ec.ECDH(), browser_key)
    ikm = _hkdf(auth_secret, shared, b"WebPush: info\x00" + ua_public + as_public, 32)
    salt = salt or os.urandom(16)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    if len(payload) + 1 + 16 > RECORD_SIZE:
        raise ValueError("Push payload too large.")
    sealed = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)  # \x02: the last record
    return salt + struct.pack("!IB", RECORD_SIZE, len(as_public)) + as_public + sealed


def decrypt(body: bytes, ua_private, auth: str) -> bytes:
    """The other end of `encrypt` (what the browser does). For tests."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt, (_size, idlen) = body[:16], struct.unpack("!IB", body[16:21])
    as_public = body[21 : 21 + idlen]
    ua_public = ua_private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = ua_private.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public))
    ikm = _hkdf(unb64url(auth), shared, b"WebPush: info\x00" + ua_public + as_public, 32)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    plain = AESGCM(cek).decrypt(nonce, body[21 + idlen :], None)
    return plain.rstrip(b"\x00")[:-1]  # drop the padding and the record delimiter


def vapid_header(private, endpoint: str, now: float | None = None) -> str:
    """`Authorization: vapid t=<JWT signed with ES256>, k=<public key>` for this endpoint's origin."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

    parts = urlsplit(endpoint)
    claims = {"aud": f"{parts.scheme}://{parts.netloc}", "exp": int((now or time.time()) + 12 * 3600), "sub": CONTACT}
    head = b64url(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    body = b64url(json.dumps(claims, separators=(",", ":")).encode())
    r, s = decode_dss_signature(private.sign(f"{head}.{body}".encode("ascii"), ec.ECDSA(hashes.SHA256())))
    token = f"{head}.{body}.{b64url(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
    public = private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return f"vapid t={token}, k={b64url(public)}"


def public_host(host: str | None) -> bool:
    """Whether a push endpoint's host can be a push service on the internet: not this computer
    or the local network, which a signed-in client could otherwise make Quark send requests to.
    (A name is taken as it is: what it resolves to isn't looked up.)"""
    if not host:
        return False
    host = host.strip("[]").rstrip(".").lower()
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".lan", ".home.arpa")):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return "." in host  # a bare name ("router") is a local one
    return address.is_global


def valid_subscription(sub) -> dict | None:
    """The parts of a PushSubscription (its toJSON()) that matter, or None if it isn't one."""
    if not isinstance(sub, dict):
        return None
    endpoint, keys = sub.get("endpoint"), sub.get("keys")
    if not isinstance(endpoint, str) or urlsplit(endpoint).scheme != "https" or not urlsplit(endpoint).netloc:
        return None
    try:
        if not public_host(urlsplit(endpoint).hostname):
            return None
    except ValueError:
        return None
    if len(endpoint) > 2048 or not isinstance(keys, dict):
        return None
    p256dh, auth = keys.get("p256dh"), keys.get("auth")
    if not isinstance(p256dh, str) or not isinstance(auth, str):
        return None
    try:
        if len(unb64url(p256dh)) != 65 or len(unb64url(auth)) < 16:
            return None
    except ValueError:
        return None
    return {"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}}


class WebPush:
    """This computer's VAPID key and the browsers subscribed to its notices."""

    def __init__(self, path: Path | None = None, post: Callable[[Request], int] | None = None):
        self.path = path or push_path()
        self.lock = threading.Lock()
        self._post = post or _post
        self._key = None
        self.failed = False

    # -- the file

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        if not isinstance(data.get("subscriptions"), list):
            data["subscriptions"] = []
        return data

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, indent=2)
        os.replace(temp, self.path)

    def private_key(self):
        """The VAPID key, made the first time (a browser's subscription is tied to it: a new one
        means subscribing again)."""
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        with self.lock:
            if self._key is not None:
                return self._key
            data = self._load()
            pem = data.get("vapid_private")
            if isinstance(pem, str):
                try:
                    self._key = serialization.load_pem_private_key(pem.encode("ascii"), password=None)
                    return self._key
                except ValueError:
                    pass
            self._key = ec.generate_private_key(ec.SECP256R1())
            data["vapid_private"] = self._key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            ).decode("ascii")
            self._save(data)
            return self._key

    def public_key(self) -> str:
        """The applicationServerKey a page subscribes with (base64url, uncompressed point)."""
        from cryptography.hazmat.primitives import serialization

        public = self.private_key().public_key()
        return b64url(public.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))

    # -- subscriptions

    def subscribe(self, sub: dict, device: str) -> None:
        self.private_key()  # the file exists with its key before any subscription is in it
        with self.lock:
            data = self._load()
            kept = [s for s in data["subscriptions"] if s.get("endpoint") != sub["endpoint"]]
            kept.append({**sub, "device": device, "added": int(time.time())})
            data["subscriptions"] = kept[-MAX_SUBSCRIPTIONS:]
            self._save(data)

    def unsubscribe(self, endpoint: str) -> bool:
        with self.lock:
            data = self._load()
            kept = [s for s in data["subscriptions"] if s.get("endpoint") != endpoint]
            if len(kept) == len(data["subscriptions"]):
                return False
            data["subscriptions"] = kept
            self._save(data)
            return True

    def has(self, endpoint: str) -> bool:
        with self.lock:
            return any(s.get("endpoint") == endpoint for s in self._load()["subscriptions"])

    def subscriptions(self) -> list[dict]:
        with self.lock:
            return list(self._load()["subscriptions"])

    # -- sending

    @staticmethod
    def _resolves_public(endpoint: str) -> bool:
        """Whether every address the endpoint's name resolves to is on the internet."""
        host = urlsplit(endpoint).hostname or ""
        try:
            found = socket.getaddrinfo(host, urlsplit(endpoint).port or 443, proto=socket.IPPROTO_TCP)
        except (OSError, UnicodeError):
            return False
        addresses = {info[4][0].split("%")[0] for info in found}
        return bool(addresses) and all(public_host(address) for address in addresses)

    def send(self, notice: dict, alive: Callable[[str], bool] = lambda device: True) -> int:
        """Sends `notice` (title, body, url, tag, urgent) to every subscription whose device is
        still signed in; forgets the ones the push service says are gone. Returns how many went."""
        subs = self.subscriptions()
        if not subs:
            return 0
        key = self.private_key()
        payload = json.dumps(notice, ensure_ascii=False).encode("utf-8")
        sent, gone = 0, []
        for sub in subs:
            if not alive(str(sub.get("device", ""))):
                gone.append(sub["endpoint"])
                continue
            if not self._resolves_public(sub["endpoint"]):
                # A name that now points at this computer or the local network: not sent there
                # (the subscription stays, in case it was a passing DNS answer).
                continue
            try:
                body = encrypt(payload, sub["keys"]["p256dh"], sub["keys"]["auth"])
                request = Request(
                    sub["endpoint"],
                    data=body,
                    method="POST",
                    headers={
                        "Content-Type": "application/octet-stream",
                        "Content-Encoding": "aes128gcm",
                        "TTL": str(TTL),
                        "Urgency": "high" if notice.get("urgent") else "normal",
                        "Authorization": vapid_header(key, sub["endpoint"]),
                    },
                )
                status = self._post(request)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                if not self.failed:
                    print(f"Couldn't send a Web Push notice: {exc}", file=sys.stderr)
                self.failed = True
                continue
            if status in (404, 410):  # unsubscribed, or the browser's data was cleared
                gone.append(sub["endpoint"])
            elif 200 <= status < 300:
                sent += 1
        for endpoint in gone:
            self.unsubscribe(endpoint)
        return sent


def _post(request: Request) -> int:
    try:
        with urlopen(request, timeout=10) as answer:
            return answer.status
    except HTTPError as exc:
        return exc.code
