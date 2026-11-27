"""Read a product barcode (EAN/UPC) from a photo."""

from __future__ import annotations

import io

import zxingcpp
from PIL import Image, ImageOps

# EAN-13, EAN-8, UPC-A and UPC-E (the codes on food packages).
_FORMATS = zxingcpp.BarcodeFormat.EANUPC


def decode_barcode(image_bytes: bytes) -> str | None:
    """Return the barcode digits found in the image, or None.

    UPC-A codes come back as 13 digits with a leading 0, which is the form
    Open Food Facts uses.
    """
    try:
        image = Image.open(io.BytesIO(image_bytes))
        image = ImageOps.exif_transpose(image).convert("L")  # phone photos may be rotated
    except (OSError, ValueError):  # not an image, or a broken one
        return None
    results = zxingcpp.read_barcodes(image, formats=_FORMATS)
    return results[0].text if results else None
