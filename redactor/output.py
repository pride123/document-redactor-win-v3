"""Publish a new, sanitized file without overwriting an existing path."""
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from .pdf_output import ImagePdf


@contextmanager
def publish(target, source=None):
    target = Path(target).resolve()
    if target == source or target.exists():
        raise FileExistsError(target)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w+b", dir=target.parent, prefix=".redacted-",
                                suffix=".part", delete=False) as stream:
            temporary = Path(stream.name)
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        # os.rename on Windows will refuse an existing destination, even after a race.
        temporary.rename(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def raster_pdf(document, target, boxes_by_page, progress):
    if len(boxes_by_page) != document.pages:
        raise ValueError("Page count mismatch")
    with publish(target, document.path) as stream:
        writer = ImagePdf(stream, document.pages)
        for index, boxes in enumerate(boxes_by_page):
            progress(index + 1, document.pages)
            image, points = document.raster(index, boxes)
            with image:
                writer.add_page(image, points)
        writer.finish()
