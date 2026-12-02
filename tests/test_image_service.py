"""
Unit tests for services.image_service.process_and_persist_image.
"""

import io
import os
import pytest
from PIL import Image
from werkzeug.datastructures import FileStorage
from werkzeug.exceptions import RequestEntityTooLarge

from app import create_app
from services.image_service import process_and_persist_image


def _make_png_bytes(size=(32, 32), color=(0, 180, 90)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, color=color)
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def flask_app(tmp_path):
    app = create_app("testing")
    app.static_folder = str(tmp_path / "static")
    app.config["DISABLE_FILE_UPLOADS"] = False
    return app


def test_process_and_persist_image_valid_png_and_disk_backup(flask_app):
    raw_bytes = _make_png_bytes()
    fs = FileStorage(stream=io.BytesIO(raw_bytes), filename="fresh_apple.png", content_type="image/png")

    with flask_app.app_context():
        result = process_and_persist_image(fs)

    assert result.startswith("data:image/webp;base64,")
    uploads_dir = os.path.join(flask_app.static_folder, "uploads")
    saved_files = os.listdir(uploads_dir)
    assert len(saved_files) == 1
    assert saved_files[0].endswith("_fresh_apple.webp")


def test_process_and_persist_image_empty_returns_empty_string(flask_app):
    with flask_app.app_context():
        assert process_and_persist_image(None) == ""
        empty_fs = FileStorage(stream=io.BytesIO(b""), filename="", content_type="image/png")
        assert process_and_persist_image(empty_fs) == ""


def test_process_and_persist_image_rejects_disallowed_extension_and_mime(flask_app):
    raw_bytes = _make_png_bytes()
    bad_ext = FileStorage(stream=io.BytesIO(raw_bytes), filename="evil.svg", content_type="image/png")
    bad_mime = FileStorage(stream=io.BytesIO(raw_bytes), filename="ok.png", content_type="application/x-php")

    with flask_app.app_context():
        with pytest.raises(ValueError, match="Invalid image format"):
            process_and_persist_image(bad_ext)
        with pytest.raises(ValueError, match="Invalid image MIME type"):
            process_and_persist_image(bad_mime)


def test_process_and_persist_image_rejects_oversized_file(flask_app):
    flask_app.config["MAX_FILE_SIZE"] = 64
    raw_bytes = _make_png_bytes(size=(64, 64))
    assert len(raw_bytes) > 64
    fs = FileStorage(stream=io.BytesIO(raw_bytes), filename="big.png", content_type="image/png")

    with flask_app.app_context():
        with pytest.raises(RequestEntityTooLarge):
            process_and_persist_image(fs)


def test_process_and_persist_image_rejects_corrupted_payload(flask_app):
    fs = FileStorage(stream=io.BytesIO(b"not-a-real-png-at-all"), filename="fake.png", content_type="image/png")

    with flask_app.app_context():
        with pytest.raises(ValueError, match="Invalid or corrupted image file"):
            process_and_persist_image(fs)


def test_process_and_persist_image_sanitizes_traversal_filename(flask_app):
    raw_bytes = _make_png_bytes()
    fs = FileStorage(stream=io.BytesIO(raw_bytes), filename="../../etc/passwd.png", content_type="image/png")

    with flask_app.app_context():
        result = process_and_persist_image(fs)

    assert result.startswith("data:image/webp;base64,")
    uploads_dir = os.path.join(flask_app.static_folder, "uploads")
    saved_files = os.listdir(uploads_dir)
    assert len(saved_files) == 1
    assert ".." not in saved_files[0]
    assert saved_files[0].endswith("_passwd.webp")
