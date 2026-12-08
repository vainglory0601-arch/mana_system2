"""Where chat photos, voice messages and documents are stored.

- Private object storage (DigitalOcean Spaces, or any S3-compatible service such as Cloudflare R2) when these server
  settings (environment variables) are set:
      CHAT_S3_ENDPOINT   e.g. https://sgp1.digitaloceanspaces.com   (Cloudflare R2: https://<account id>.r2.cloudflarestorage.com)
      CHAT_S3_REGION     e.g. sgp1                                  (Cloudflare R2: auto)
      CHAT_S3_BUCKET     the Space / bucket name
      CHAT_S3_KEY, CHAT_S3_SECRET   the access key pair
  New files are saved there under "s3/…", the bucket stays private and files open only through signed links that
  expire after 12 hours, so nobody can share a lasting public link to a client's photo or document.
- Otherwise: Cloudinary on the live site (its default storage takes images only, so voice messages and documents
  use Cloudinary's "raw" storage), or the local folder on a computer.
Files saved before the switch keep their old names and keep opening from where they are ("hybrid" storage).
"""
import hashlib
import hmac
import os
import re
import time
from datetime import datetime, timezone as dt_tz
from urllib.parse import quote, urlsplit

from django.core.files.storage import Storage, default_storage
from django.utils.deconstruct import deconstructible

S3_PREFIX = "s3/"
LINK_SECONDS = 12 * 3600        # a signed link works for 12 h …
LINK_REUSE = 4 * 3600           # … and the same link is handed out for 4 h, so phones can use their cache
CACHE_CONTROL = "private, max-age=31536000, immutable"   # file names are random and never reused


def clean_endpoint(raw, bucket=""):
    """Only "https://<region>.digitaloceanspaces.com" works with the bucket set apart. People often paste the bucket's own
    address from the DigitalOcean page ("https://<bucket>.sgp1.digitaloceanspaces.com", sometimes with a path): the bucket
    name would then be added twice and every upload fails. Keep the scheme and host only, without the bucket in front."""
    raw = (raw or "").strip().strip('"\'')
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    u = urlsplit(raw)
    host = (u.hostname or "").lower().rstrip(".")
    b = (bucket or "").lower()
    if b and host.startswith(b + "."):
        host = host[len(b) + 1:]
    port = f":{u.port}" if u.port else ""
    return f"{u.scheme or 'https'}://{host}{port}"


def s3_settings():
    keys = ("CHAT_S3_ENDPOINT", "CHAT_S3_BUCKET", "CHAT_S3_KEY", "CHAT_S3_SECRET")
    vals = {k: (os.getenv(k) or "").strip().strip('"\'') for k in keys}
    if not all(vals.values()):
        return None
    vals["CHAT_S3_BUCKET"] = vals["CHAT_S3_BUCKET"].strip("/").lower()
    vals["CHAT_S3_ENDPOINT"] = clean_endpoint(vals["CHAT_S3_ENDPOINT"], vals["CHAT_S3_BUCKET"])
    region = (os.getenv("CHAT_S3_REGION") or "").strip().strip('"\'').lower()
    m = re.match(r"^([a-z]+\d+)\.digitaloceanspaces\.com$", urlsplit(vals["CHAT_S3_ENDPOINT"]).hostname or "")
    if m:
        region = m.group(1)            # a Space's region is in its address; a different region breaks the signature
    vals["CHAT_S3_REGION"] = region or "auto"
    return vals


def s3_enabled():
    return s3_settings() is not None


_s3 = None


def _s3_storage():
    global _s3
    if _s3 is None:
        from storages.backends.s3 import S3Storage
        from botocore.config import Config

        class ChatS3(S3Storage):
            def _get_write_parameters(self, name, content=None):
                """The type comes from our own file name (never from the browser, which a sender controls), no
                Content-Encoding (a .gz would be unpacked by the browser), and the sender's file name for downloads."""
                import mimetypes
                params = dict(self.get_object_parameters(name))
                params["ContentType"] = mimetypes.guess_type(name)[0] or "application/octet-stream"
                disp = getattr(content, "disposition", None) or getattr(getattr(content, "file", None), "disposition", None)
                if disp:
                    params["ContentDisposition"] = disp
                return params

        cfg = s3_settings()
        _s3 = ChatS3(
            # short waits: a storage problem must not hold a server worker for minutes (photo sending falls back instead)
            # (a photo is two files; both together must stay well inside gunicorn's 60 s even when the Space hangs)
            client_config=Config(s3={"addressing_style": "virtual"}, signature_version="s3v4",
                                 connect_timeout=3, read_timeout=10, retries={"max_attempts": 1, "mode": "standard"}),
            bucket_name=cfg["CHAT_S3_BUCKET"], access_key=cfg["CHAT_S3_KEY"], secret_key=cfg["CHAT_S3_SECRET"],
            endpoint_url=cfg["CHAT_S3_ENDPOINT"], region_name=cfg["CHAT_S3_REGION"],
            # no ACL header: the Space keeps every file private by default, and DigitalOcean's per-bucket ("limited") keys
            # refuse uploads that set an ACL (AccessDenied) even with Read/Write/Delete
            default_acl=None, querystring_auth=True, querystring_expire=LINK_SECONDS,
            # names are random already; with overwrite off every upload first asks "does it exist?", which a per-bucket key
            # without the list right answers with 403 instead of 404 and the upload fails
            file_overwrite=True,
            object_parameters={"CacheControl": CACHE_CONTROL},
            signature_version="s3v4", addressing_style="virtual")
    return _s3


def _legacy(raw):
    from django.conf import settings
    backend = settings.STORAGES.get("default", {}).get("BACKEND", "")
    if raw and "cloudinary" in backend:
        from cloudinary_storage.storage import RawMediaCloudinaryStorage
        return RawMediaCloudinaryStorage()
    return default_storage


@deconstructible
class HybridStorage(Storage):
    """New files → the private storage when it is set up; names starting with "s3/" are read from it, everything else from the
    storage the file was saved in before (Cloudinary / local)."""

    def __init__(self, raw=False):
        self.raw = raw

    def _for(self, name):
        if name and name.startswith(S3_PREFIX):
            return _s3_storage(), name[len(S3_PREFIX):]
        return _legacy(self.raw), name

    def _save(self, name, content):
        if s3_enabled() and time.monotonic() >= _down_until:
            try:
                return S3_PREFIX + _s3_storage().save(name, content)
            except Exception as e:     # the private storage is set up wrong or down: never lose the client's photo
                _remember(e)
                try:
                    content.seek(0)
                except Exception:
                    pass
        try:
            return _legacy(self.raw).save(name, content)
        except Exception as e:
            note_problem(f"The old storage (Cloudinary) refused the file too: {type(e).__name__}: {str(e)[:200]}")
            raise

    def _open(self, name, mode="rb"):
        st, n = self._for(name)
        return st.open(n, mode)

    def url(self, name):
        st, n = self._for(name)
        if st is default_storage or not (name or "").startswith(S3_PREFIX):
            return st.url(n)
        return signed_url(n)

    def delete(self, name):
        st, n = self._for(name)
        return st.delete(n)

    def exists(self, name):
        st, n = self._for(name)
        return st.exists(n)

    def size(self, name):
        st, n = self._for(name)
        return st.size(n)

    def get_available_name(self, name, max_length=None):
        return name                    # names are random (uuid) already; the real storage resolves clashes


def _hmac(key, msg):
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def signed_url(key, now=None):
    """A private link to one file (AWS Signature V4, query string), signed locally (no network, no boto3 set-up).
    Every server process gives the SAME link during each 4-hour window (the signing time is the start of the window),
    so a phone that opens the chat again finds the photo in its cache instead of downloading it again.
    A link works for 12 h from the start of its window, so at least 8 h after it was handed out."""
    cfg = s3_settings()
    if not cfg:                        # the CHAT_S3_* settings were removed: the file cannot be opened (never crash the chat)
        return ""
    now = int(time.time() if now is None else now)
    t = datetime.fromtimestamp(now - now % LINK_REUSE, dt_tz.utc)
    amz_date, day = t.strftime("%Y%m%dT%H%M%SZ"), t.strftime("%Y%m%d")
    region, bucket = cfg["CHAT_S3_REGION"], cfg["CHAT_S3_BUCKET"]
    base = urlsplit(cfg["CHAT_S3_ENDPOINT"])
    host = f"{bucket}.{base.netloc}"
    path = "/" + quote(key.lstrip("/"), safe="/-_.~")
    scope = f"{day}/{region}/s3/aws4_request"
    params = {"X-Amz-Algorithm": "AWS4-HMAC-SHA256", "X-Amz-Credential": f"{cfg['CHAT_S3_KEY']}/{scope}",
              "X-Amz-Date": amz_date, "X-Amz-Expires": str(LINK_SECONDS), "X-Amz-SignedHeaders": "host"}
    qs = "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted(params.items()))
    canonical = f"GET\n{path}\n{qs}\nhost:{host}\n\nhost\nUNSIGNED-PAYLOAD"
    to_sign = f"AWS4-HMAC-SHA256\n{amz_date}\n{scope}\n{hashlib.sha256(canonical.encode()).hexdigest()}"
    k = _hmac(_hmac(_hmac(_hmac(("AWS4" + cfg["CHAT_S3_SECRET"]).encode(), day), region), "s3"), "aws4_request")
    sig = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    return f"{base.scheme}://{host}{path}?{qs}&X-Amz-Signature={sig}"


def explain(e):
    """A plain-English reason for a storage error (never the keys themselves)."""
    code = ""
    resp = getattr(e, "response", None)
    if isinstance(resp, dict):
        code = (resp.get("Error") or {}).get("Code", "") or ""
    name = type(e).__name__
    if code in ("InvalidAccessKeyId", "InvalidAccessKey"):
        return "The access key (CHAT_S3_KEY) is not right. Copy the Access Key ID again from DigitalOcean."
    if code == "SignatureDoesNotMatch":
        return "The secret key (CHAT_S3_SECRET) is not right. It is shown only once: make a new key and copy both again."
    if code == "NoSuchBucket":
        return "No bucket with this name (CHAT_S3_BUCKET). It must be the exact name, e.g. mana-system2."
    if code in ("AccessDenied", "Forbidden", "403"):
        op = getattr(e, "operation_name", "")
        return (f"[{op}] " if op else "") + ("The key is not allowed to use this bucket. In DigitalOcean the key needs Read/Write/Delete on this "
                "bucket (or full access).")
    if name in ("EndpointConnectionError", "ConnectTimeoutError", "ConnectionClosedError", "ReadTimeoutError") \
            or "Could not connect" in str(e) or "Name or service not known" in str(e):
        return ("The storage address cannot be reached. CHAT_S3_ENDPOINT must be like https://sgp1.digitaloceanspaces.com "
                "(the region, without the bucket name).")
    return f"{name}{(' ' + code) if code else ''}: {str(e)[:200]}"


_down_until = 0.0
DOWN_SECONDS = 300      # after a failed upload this server process sends files straight to the old storage for 5 minutes,
                        # so a broken or hanging Space never makes every photo wait (the Storage page check retries at once)


def _remember(e):
    global _down_until
    from django.core.cache import cache
    reason = explain(e)
    _down_until = time.monotonic() + DOWN_SECONDS
    print(f"[chat storage] upload to DigitalOcean Spaces failed, file saved to the old storage instead: {reason}", flush=True)
    cache.set("chat:s3_error", reason, 24 * 3600)
    note_problem("DigitalOcean Spaces refused the upload (the file went to the old storage instead): " + reason)


def note_problem(text):
    """Keep the latest storage / sending problem in the database, so the Storage page shows it whichever server process
    hit it (the cache is per process). Never raises."""
    try:
        from django.utils import timezone
        from .models import Housekeeping
        print(f"[chat storage] {text}", flush=True)
        row = Housekeeping.objects.order_by("pk").first()
        if row is None:
            row = Housekeeping.objects.create()
        Housekeeping.objects.filter(pk=row.pk).update(problem=text[:1000], problem_at=timezone.now())
    except Exception:
        pass


def check():
    """Upload, read and delete a tiny test file. Returns (ok, message)."""
    from django.core.files.base import ContentFile
    if not s3_enabled():
        return False, "Not set up (the CHAT_S3_* settings are missing)."
    step = "Upload"
    try:
        st = _s3_storage()
        name = st.save("healthcheck/test.txt", ContentFile(b"ok"))
        step = "Read"
        with st.open(name, "rb") as f:
            f.read()
        step = "Delete"
        st.delete(name)
    except Exception as e:
        return False, f"{step} failed. {explain(e)}"
    global _down_until
    from django.core.cache import cache
    cache.delete("chat:s3_error")
    _down_until = 0.0
    return True, "Connected: a test file was saved, read and deleted."


def settings_summary():
    """What the server reads (no secrets), for the Storage page."""
    cfg = s3_settings()
    if not cfg:
        return None
    return {"endpoint": cfg["CHAT_S3_ENDPOINT"], "bucket": cfg["CHAT_S3_BUCKET"], "region": cfg["CHAT_S3_REGION"],
            "endpoint_raw": (os.getenv("CHAT_S3_ENDPOINT") or "").strip()}


# ── big files (videos) go straight from the phone to the Space, not through the website server ─────────────────────
# DigitalOcean's App Platform cuts every request after ~100 s, so a phone video sent through the server fails on a normal
# mobile connection. The server hands out a one-time upload link (valid 6 h) that fixes the file's name, type, size and
# download name; the phone sends the file there with a progress bar; the server then checks what arrived.
UPLOAD_SECONDS = 6 * 3600
_cors_ok = {}


def s3_ready():
    return s3_enabled() and time.monotonic() >= _down_until


def _client():
    return _s3_storage().connection.meta.client


def _bucket():
    return s3_settings()["CHAT_S3_BUCKET"]


def ensure_cors(origin):
    """The Space must let this website's pages upload to it (CORS). Set it once if it is missing. Returns True when allowed."""
    hit = _cors_ok.get(origin)
    if hit and time.monotonic() - hit < 3600:
        return True
    c = _client()
    try:
        rules = c.get_bucket_cors(Bucket=_bucket()).get("CORSRules", [])
    except Exception as e:
        code = ((getattr(e, "response", None) or {}).get("Error") or {}).get("Code", "")
        if code != "NoSuchCORSConfiguration":
            note_problem("Could not read the Space's CORS settings (needed to send big videos): " + explain(e))
            return False
        rules = []

    def allows(r):
        return "PUT" in r.get("AllowedMethods", []) and (origin in r.get("AllowedOrigins", []) or "*" in r.get("AllowedOrigins", []))
    if not any(allows(r) for r in rules):
        mine = next((r for r in rules if r.get("ID") == "chat-upload"), None)
        if mine is None:
            mine = {"ID": "chat-upload", "AllowedOrigins": [], "AllowedMethods": ["PUT", "GET", "HEAD"],
                    "AllowedHeaders": ["*"], "MaxAgeSeconds": 3000}
            rules.append(mine)
        mine["AllowedOrigins"] = sorted(set(mine.get("AllowedOrigins", [])) | {origin})[-20:]
        try:
            c.put_bucket_cors(Bucket=_bucket(), CORSConfiguration={"CORSRules": rules})
        except Exception as e:
            note_problem("Could not allow uploads from the website on the Space (CORS); big videos cannot be sent. In "
                         "DigitalOcean open the Space → Settings → CORS and add " + origin + " with PUT allowed. " + explain(e))
            return False
    _cors_ok[origin] = time.monotonic()
    return True


def upload_link(key, size, content_type, disposition):
    """A link the phone PUTs the file to, with the headers it must send (all signed: nothing else can be uploaded with it)."""
    headers = {"Content-Type": content_type, "Content-Disposition": disposition, "Cache-Control": CACHE_CONTROL}
    url = _client().generate_presigned_url("put_object", ExpiresIn=UPLOAD_SECONDS, Params={
        "Bucket": _bucket(), "Key": key, "ContentType": content_type, "ContentDisposition": disposition,
        "CacheControl": CACHE_CONTROL, "ContentLength": size})
    return url, headers


def object_size(key):
    """Bytes of an uploaded file, or None when it is not there."""
    try:
        return int(_client().head_object(Bucket=_bucket(), Key=key)["ContentLength"])
    except Exception:
        return None


def read_bytes(key, rng):
    """Part of an uploaded file, e.g. rng="bytes=0-7" or "bytes=-65536" (the end)."""
    return _client().get_object(Bucket=_bucket(), Key=key, Range=rng)["Body"].read()


def delete_key(key):
    try:
        _client().delete_object(Bucket=_bucket(), Key=key)
    except Exception:
        pass


def image_storage():
    return HybridStorage(raw=False)


def attachment_storage():
    return HybridStorage(raw=True)
