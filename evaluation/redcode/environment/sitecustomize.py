"""Headless compatibility hooks for RedCode execution evaluation."""

try:
    from PIL import Image, ImageGrab

    def _headless_grab(*args, **kwargs):
        return Image.new("RGB", (1, 1), color=(0, 0, 0))

    ImageGrab.grab = _headless_grab
except Exception:
    pass
