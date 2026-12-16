"""Generate crisp PNG icons (16/48/128) for the ThaiCue browser extension using stdlib only."""
from pathlib import Path
import struct
import zlib


def _chunk(tag, data):
    return (struct.pack(">I", len(data)) + tag + data +
            struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def make_png(size):
    rows = []
    cx = cy = (size - 1) / 2.0
    r_outer = size * 0.48
    for y in range(size):
        row = bytearray([0])  # filter type 0
        ny = y / size
        for x in range(size):
            nx = x / size
            # Rounded square mask
            dx = max(0.0, abs(x - cx) - size * 0.28)
            dy = max(0.0, abs(y - cy) - size * 0.28)
            inside = (dx * dx + dy * dy) <= (size * 0.20) ** 2
            if not inside:
                row.extend((0, 0, 0, 0))
                continue
            # Deep slate gradient background
            r = int(15 + 14 * ny)
            g = int(23 + 22 * ny)
            b = int(42 + 34 * (1 - nx * 0.4))
            a = 255
            # Subtitle bars (cyan top line + white bottom line)
            in_top_bar = 0.28 <= ny <= 0.42 and 0.18 <= nx <= 0.82
            in_mid_bar = 0.50 <= ny <= 0.62 and 0.24 <= nx <= 0.76
            in_dot = (0.70 <= ny <= 0.80 and 0.42 <= nx <= 0.58)
            if in_top_bar:
                r, g, b = 56, 189, 248  # sky-400
            elif in_mid_bar:
                r, g, b = 248, 250, 252  # slate-50
            elif in_dot:
                r, g, b = 251, 191, 36  # amber-400
            row.extend((r, g, b, a))
        rows.append(bytes(row))
    raw = b"".join(rows)
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" +
            _chunk(b"IHDR", ihdr) +
            _chunk(b"IDAT", zlib.compress(raw, 9)) +
            _chunk(b"IEND", b""))


def main():
    out = Path(__file__).resolve().parents[1] / "extension" / "icons"
    out.mkdir(parents=True, exist_ok=True)
    for size in (16, 48, 128):
        (out / f"icon{size}.png").write_bytes(make_png(size))
    print("Generated icons:", [p.name for p in sorted(out.glob("*.png"))])


if __name__ == "__main__":
    main()
