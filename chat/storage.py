"""Where chat attachments (voice messages, documents) are stored.

The live site keeps media in Cloudinary, whose default storage accepts images only; voice
messages and PDFs / Word / Excel files must go to Cloudinary's "raw" storage. Locally
(no Cloudinary keys) it is the normal file storage."""
from django.core.files.storage import default_storage


def attachment_storage():
    from django.conf import settings
    backend = settings.STORAGES.get("default", {}).get("BACKEND", "")
    if "cloudinary" in backend:
        from cloudinary_storage.storage import RawMediaCloudinaryStorage
        return RawMediaCloudinaryStorage()
    return default_storage
