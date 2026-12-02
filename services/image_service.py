"""
Image processing and persistence service for uploaded product catalog assets.
"""

import base64
import io
import logging
import os
import uuid

from flask import current_app
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.utils import secure_filename

logger = logging.getLogger(__name__)


def process_and_persist_image(file_storage) -> str:
    """
    Validate, sanitize, and optimize an uploaded image file:
      1. Enforces extension and MIME type allowlists (PNG/JPEG/WEBP).
      2. Enforces Config.MAX_FILE_SIZE (raises HTTP 413 RequestEntityTooLarge).
      3. Verifies actual image integrity with Pillow Image.open() + verify() (raises ValueError -> 400).
      4. Re-encodes to WebP Data URL for PostgreSQL persistence and writes any local disk
         backup using a UUID + secure_filename safe path (no user-controlled paths).
    """
    if not file_storage or not getattr(file_storage, "filename", None):
        return ""

    raw_filename = os.path.basename(str(file_storage.filename))
    ext = os.path.splitext(raw_filename)[1].lower()
    allowed_exts = current_app.config.get("ALLOWED_IMAGE_EXTENSIONS", {".png", ".jpg", ".jpeg", ".webp"})
    if ext not in allowed_exts:
        raise ValueError(f"Invalid image format '{ext}'. Allowed formats: {', '.join(sorted(allowed_exts))}")

    allowed_mimes = current_app.config.get("ALLOWED_IMAGE_MIMES", {"image/png", "image/jpeg", "image/webp"})
    mimetype = (getattr(file_storage, "mimetype", None) or "").split(";")[0].strip().lower()
    if mimetype and mimetype not in allowed_mimes:
        raise ValueError(f"Invalid image MIME type '{mimetype}'. Allowed types: {', '.join(sorted(allowed_mimes))}")

    max_size = int(current_app.config.get("MAX_FILE_SIZE", 5 * 1024 * 1024))
    file_bytes = file_storage.read(max_size + 1)
    if not file_bytes:
        return ""
    if len(file_bytes) > max_size:
        raise RequestEntityTooLarge(f"Uploaded file exceeds maximum allowed size of {max_size // (1024 * 1024)} MB.")

    from PIL import Image, ImageOps, UnidentifiedImageError

    # 1. Structurally verify image integrity before decoding pixels
    try:
        with io.BytesIO(file_bytes) as verify_buf:
            with Image.open(verify_buf) as verify_img:
                verify_img.verify()
                detected_format = (verify_img.format or "").upper()
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise ValueError("Invalid or corrupted image file.") from exc

    if detected_format not in {"PNG", "JPEG", "WEBP"}:
        raise ValueError(f"Unsupported image format '{detected_format}'. Allowed formats: PNG, JPEG, WEBP.")

    # 2. Re-open verified image, normalize orientation, downsample, and transcode to WebP
    try:
        with io.BytesIO(file_bytes) as decode_buf:
            with Image.open(decode_buf) as opened_img:
                img: Image.Image = ImageOps.exif_transpose(opened_img)
                img.thumbnail((600, 600), Image.Resampling.LANCZOS)

                with io.BytesIO() as buffer:
                    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                        img.save(buffer, format="WEBP", quality=82, method=6)
                    else:
                        img = img.convert("RGB")
                        img.save(buffer, format="WEBP", quality=82, method=6)

                    compressed_bytes = buffer.getvalue()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ValueError("Failed to decode or process image file.") from exc
    finally:
        del file_bytes

    b64_str = base64.b64encode(compressed_bytes).decode("utf-8")
    data_url = f"data:image/webp;base64,{b64_str}"

    # 3. Optional local backup copy using strictly sanitized UUID + secure_filename
    if not current_app.config.get("DISABLE_FILE_UPLOADS", False):
        try:
            stem = os.path.splitext(raw_filename)[0]
            clean_base = secure_filename(stem)[:60] or "uploaded_image"
            filename = f"{uuid.uuid4().hex}_{clean_base}.webp"
            uploads_dir = os.path.realpath(os.path.join(current_app.static_folder or "static", "uploads"))
            os.makedirs(uploads_dir, exist_ok=True)
            dest_path = os.path.realpath(os.path.join(uploads_dir, filename))
            if not dest_path.startswith(uploads_dir + os.sep):
                raise ValueError("Invalid upload destination path.")
            with open(dest_path, "wb") as f:
                f.write(compressed_bytes)
        except ValueError:
            raise
        except OSError as backup_err:
            logger.warning(f"Could not save local disk backup: {backup_err}")

    return data_url
