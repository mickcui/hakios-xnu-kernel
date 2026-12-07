#!/usr/bin/env python3
"""Compare the fifth MiB boundary in two fajita xl screenshots of the same home screen."""
import argparse
import hashlib
from pathlib import Path
import struct
import zlib


def xl_rgb(path):
    # xl writes a single RGB8 IDAT with filter 0 on every scanline.
    with path.open("rb") as f:
        if f.read(8) != b"\x89PNG\r\n\x1a\n":
            raise ValueError(f"{path}: not a PNG")
        chunks = {}
        for expected in (b"IHDR", b"IDAT", b"IEND"):
            n, kind = struct.unpack(">I4s", f.read(8))
            if kind != expected or n > 8 << 20:
                raise ValueError(f"{path}: expected xl PNG layout")
            data = f.read(n)
            if len(data) != n or f.read(4) != struct.pack(">I", zlib.crc32(kind + data)):
                raise ValueError(f"{path}: damaged PNG")
            chunks[kind] = data
    if chunks[b"IHDR"] != struct.pack(">IIBBBBB", 1080, 2340, 8, 2, 0, 0, 0):
        raise ValueError(f"{path}: expected a 1080x2340 RGB8 screenshot")
    row = 1 + 1080 * 3
    decoder = zlib.decompressobj()
    data = decoder.decompress(chunks[b"IDAT"], row * 2340 + 1)
    if not decoder.eof or len(data) != row * 2340 or any(data[::row]):
        raise ValueError(f"{path}: invalid size or unexpected row filter")
    return b"".join(data[i + 1:i + row] for i in range(0, len(data), row))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("live", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()
    live, after = xl_rgb(args.live), xl_rgb(args.after)
    # The loader uploads 1 MiB BGRX chunks at the DT stride of 4320.
    # The 32 rows above include the labels. The 64 below include the next
    # icons, so a solid black band cannot give an ambiguous alignment.
    boundary = 5 * (1 << 20) // 4 * 3
    row = 1080 * 3
    y, x = divmod(boundary // 3, 1080)
    print(f"fifth USB chunk ends before pixel x={x} y={y} (zero based)")
    for start, end in ((boundary - 32 * row, boundary), (boundary, boundary + 64 * row)):
        band = after[start:end]
        offsets = [dy for dy in range(-384, 385) if live[start + dy * row:end + dy * row] == band]
        print(f"after RGB bytes [{start},{end}): SHA-256 {hashlib.sha256(band).hexdigest()}, "
              f"matching live row offsets {offsets}")


if __name__ == "__main__":
    main()
