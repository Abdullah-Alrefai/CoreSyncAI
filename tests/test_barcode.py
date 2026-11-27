import io

import numpy as np
import zxingcpp
from PIL import Image

from core.services.barcode import decode_barcode


def _png(content: str, fmt, *, rotate: int = 0) -> bytes:
    bitmap = zxingcpp.create_barcode(content, fmt).to_image(scale=4)
    image = Image.fromarray(np.array(bitmap)).rotate(rotate, expand=True, fillcolor=255)
    # Some white margin, like a photo of a package would have.
    canvas = Image.new("L", (image.width + 80, image.height + 80), 255)
    canvas.paste(image, (40, 40))
    buffer = io.BytesIO()
    canvas.convert("RGB").save(buffer, "JPEG", quality=90)
    return buffer.getvalue()


def test_decodes_ean13():
    assert decode_barcode(_png("5901234123457", zxingcpp.BarcodeFormat.EAN13)) == "5901234123457"


def test_upca_comes_back_as_13_digits():
    assert decode_barcode(_png("042100005264", zxingcpp.BarcodeFormat.UPCA)) == "0042100005264"


def test_decodes_sideways_photo():
    image = _png("5901234123457", zxingcpp.BarcodeFormat.EAN13, rotate=90)
    assert decode_barcode(image) == "5901234123457"


def test_no_barcode_or_not_an_image():
    blank = io.BytesIO()
    Image.new("RGB", (200, 100), "white").save(blank, "PNG")
    assert decode_barcode(blank.getvalue()) is None
    assert decode_barcode(b"definitely not an image") is None


def test_ignores_qr_codes():
    assert decode_barcode(_png("https://example.com", zxingcpp.BarcodeFormat.QRCode)) is None
