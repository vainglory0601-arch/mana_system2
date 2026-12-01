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
import os

from django.core.files.storage import Storage, default_storage
from django.utils.deconstruct import deconstructible

S3_PREFIX = "s3/"
LINK_SECONDS = 12 * 3600        # a signed link works for 12 h …
LINK_REUSE = 4 * 3600           # … and the same link is handed out for 4 h, so phones can use their cache


def s3_settings():
    keys = ("CHAT_S3_ENDPOINT", "CHAT_S3_BUCKET", "CHAT_S3_KEY", "CHAT_S3_SECRET")
    vals = {k: (os.getenv(k) or "").strip() for k in keys}
    if not all(vals.values()):
        return None
    vals["CHAT_S3_REGION"] = (os.getenv("CHAT_S3_REGION") or "auto").strip()
    return vals


def s3_enabled():
    return s3_settings() is not None


_s3 = None


def _s3_storage():
    global _s3
    if _s3 is None:
        from storages.backends.s3 import S3Storage
        cfg = s3_settings()
        _s3 = S3Storage(
            bucket_name=cfg["CHAT_S3_BUCKET"], access_key=cfg["CHAT_S3_KEY"], secret_key=cfg["CHAT_S3_SECRET"],
            endpoint_url=cfg["CHAT_S3_ENDPOINT"], region_name=cfg["CHAT_S3_REGION"],
            default_acl="private", querystring_auth=True, querystring_expire=LINK_SECONDS, file_overwrite=False,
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
        if s3_enabled():
            return S3_PREFIX + _s3_storage().save(name, content)
        return _legacy(self.raw).save(name, content)

    def _open(self, name, mode="rb"):
        st, n = self._for(name)
        return st.open(n, mode)

    def url(self, name):
        st, n = self._for(name)
        if st is default_storage or not (name or "").startswith(S3_PREFIX):
            return st.url(n)
        from django.core.cache import cache
        key = "s3url:" + name
        link = cache.get(key)
        if not link:
            link = st.url(n)
            cache.set(key, link, LINK_REUSE)
        return link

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


def image_storage():
    return HybridStorage(raw=False)


def attachment_storage():
    return HybridStorage(raw=True)
