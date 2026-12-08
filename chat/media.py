"""Chat photos: open every photo type people send (like Telegram) and turn it into a small WebP for the chat.

- Opens JPEG, PNG, WebP, GIF, HEIC / HEIF (iPhone, Mac, Samsung; pillow-heif), AVIF, BMP, TIFF, ICO, JPEG 2000, TGA, PSD
  (the flat picture) and the other formats Pillow reads.
- Keeps transparency (a PNG logo stays see-through), turns 16-bit / CMYK / palette pictures into normal colours, follows
  the phone's rotation (EXIF; a broken EXIF block is ignored).
- An animated GIF / WebP / PNG stays animated (an animated WebP, at most 480 px and 300 frames).
- A file that is not a photo raises NotAPhoto: the chat then sends it as a file instead, so nothing is refused."""
import io
import uuid

from django.core.files.base import ContentFile
from PIL import Image, ImageOps, ImageSequence, UnidentifiedImageError

try:     # HEIC / HEIF
    from pillow_heif import register_heif_opener
    register_heif_opener()
except Exception:
    pass

MAX_PHOTO = 25 * 1024 * 1024          # bigger files are sent as a file (still in the chat, just not as a picture)
PHOTO_SIDE, PREVIEW_SIDE, ANIM_SIDE = 1280, 480, 480
MAX_FRAMES = 300
MAX_ANIM_BYTES = 8 * 1024 * 1024


class NotAPhoto(Exception):
    """The file cannot be opened as a picture (SVG, camera RAW, a renamed document …): send it as a file."""


def _colours(img):
    """Normal 8-bit RGB / RGBA, whatever the picture used (16-bit, CMYK, palette, black-and-white, LAB …)."""
    if img.mode in ("I;16", "I;16B", "I;16L", "I"):
        img = img.point(lambda v: v * (1 / 256)).convert("L")
    elif img.mode == "F":
        img = img.convert("L")
    alpha = img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info) or \
        (img.mode in ("RGB", "L") and "transparency" in img.info)
    img = img.convert("RGBA" if alpha else "RGB")
    if alpha and img.getchannel("A").getextrema()[0] == 255:      # fully solid: no need to keep the alpha layer
        img = img.convert("RGB")
    return img


def _upright(img):
    try:
        return ImageOps.exif_transpose(img)
    except Exception:          # a damaged EXIF block must not stop the photo
        return img


def _webp(img, side, quality):
    img = img.copy()
    img.thumbnail((side, side), Image.Resampling.LANCZOS, reducing_gap=3.0)
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=quality, method=4)
    return buf.getvalue()


def _animated(img):
    """Animated WebP bytes (or None when the animation is too long / too big: then the first frame is sent)."""
    frames, durations = [], []
    for i, fr in enumerate(ImageSequence.Iterator(img)):
        if i >= MAX_FRAMES:
            break
        f = _colours(fr.copy()).convert("RGBA")
        f.thumbnail((ANIM_SIDE, ANIM_SIDE), Image.Resampling.LANCZOS)
        frames.append(f)
        durations.append(max(20, int(fr.info.get("duration") or img.info.get("duration") or 100)))
    if len(frames) < 2:
        return None
    buf = io.BytesIO()
    frames[0].save(buf, format="WEBP", save_all=True, append_images=frames[1:], duration=durations,
                   loop=int(img.info.get("loop", 0) or 0), quality=70, method=3)
    data = buf.getvalue()
    return data if len(data) <= MAX_ANIM_BYTES else None


def open_photo(f):
    """Open an uploaded picture or raise NotAPhoto / ValueError (too large)."""
    if getattr(f, "size", 0) > MAX_PHOTO:
        raise NotAPhoto("too large for a photo")
    try:
        f.seek(0)
    except Exception:
        pass
    try:
        img = Image.open(f)
        if img.format == "JPEG":
            img.draft("RGB", (PHOTO_SIDE * 2, PHOTO_SIDE * 2))      # big camera photos decode fast at a smaller size
        img.load()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError, ValueError) as e:
        raise NotAPhoto(f"{type(e).__name__}: {e}") from e
    return img


def make_photo(f, side=PHOTO_SIDE, quality=76):
    """One picture as WebP (profile / group photos). Returns a ContentFile with a random name."""
    img = open_photo(f)
    out = ContentFile(_webp(_colours(_upright(img)), side, quality), name=f"{uuid.uuid4().hex}.webp")
    return out


def photo_and_preview(f):
    """The chat photo (1280 px WebP) and the bubble preview (480 px), or one animated WebP for both.
    Returns (photo, preview, bytes of both, animated)."""
    img = open_photo(f)
    name = uuid.uuid4().hex
    if getattr(img, "is_animated", False) and getattr(img, "n_frames", 1) > 1:
        data = _animated(img)
        if data:
            photo = ContentFile(data, name=f"{name}.webp")
            thumb = ContentFile(data, name=f"{name}-s.webp")
            return photo, thumb, 2 * len(data), True
        img.seek(0)
    pic = _colours(_upright(img))
    big = _webp(pic, PHOTO_SIDE, 76)
    small = _webp(pic, PREVIEW_SIDE, 68)
    return ContentFile(big, name=f"{name}.webp"), ContentFile(small, name=f"{name}-s.webp"), len(big) + len(small), False
