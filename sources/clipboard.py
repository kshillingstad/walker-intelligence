"""Accept only PNGs supplied by a screenshot producer."""
import struct

MAX_BYTES = 24 * 1024 * 1024


def read_png(stream):
    image = stream.read(MAX_BYTES + 1)
    if len(image) > MAX_BYTES or not image.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR") or len(image) < 33:
        return
    w, h = struct.unpack(">II", image[16:24])
    if 0 < w <= 16384 and 0 < h <= 16384 and w * h <= 20_000_000:
        return image
