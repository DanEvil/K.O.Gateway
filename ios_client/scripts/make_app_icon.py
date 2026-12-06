import math
import struct
import zlib
from pathlib import Path

SIZE = 1024
CX = CY = SIZE / 2
RING_RADIUS = 296.0
RING_THICKNESS = 62.0
BAR_HALF_WIDTH = 32.0
BAR_TOP = 196.0
BAR_BOTTOM = 470.0
GAP_HALF_ANGLE = math.radians(34.0)

BG_CENTER = (13, 22, 40)
BG_EDGE = (9, 13, 22)
RING_COLOR = (79, 209, 255)
BAR_COLOR = (236, 249, 255)


def smoothstep(edge0: float, edge1: float, x: float) -> float:
    t = max(0.0, min(1.0, (x - edge0) / (edge1 - edge0)))
    return t * t * (3.0 - 2.0 * t)


def background(x: float, y: float) -> tuple[int, int, int]:
    distance = math.hypot(x - CX, y - CY) / (SIZE * 0.62)
    t = min(1.0, distance)
    return tuple(
        int(round(BG_CENTER[i] + (BG_EDGE[i] - BG_CENTER[i]) * t))
        for i in range(3)
    )


def ring_coverage(x: float, y: float) -> float:
    dx = x - CX
    dy = y - CY
    distance = math.hypot(dx, dy)
    edge = abs(distance - RING_RADIUS) - RING_THICKNESS / 2
    coverage = 1.0 - smoothstep(0.0, 1.6, edge)
    if coverage <= 0.0:
        return 0.0
    angle = math.degrees(math.atan2(dx, -dy))
    if abs(angle) < math.degrees(GAP_HALF_ANGLE):
        return 0.0
    return coverage


def bar_coverage(x: float, y: float) -> float:
    if y < BAR_TOP - 1.2 or y > BAR_BOTTOM + 1.2:
        return 0.0
    dx = abs(x - CX) - BAR_HALF_WIDTH
    dy_top = BAR_TOP - y
    dy_bottom = y - BAR_BOTTOM
    dy = max(dy_top, dy_bottom, 0.0)
    edge = math.hypot(max(dx, 0.0), dy)
    return 1.0 - smoothstep(0.0, 1.6, edge)


def blend(base: tuple[int, int, int], color: tuple[int, int, int], alpha: float) -> tuple[int, int, int]:
    return tuple(
        int(round(base[i] * (1.0 - alpha) + color[i] * alpha))
        for i in range(3)
    )


def build_pixels() -> bytearray:
    rows = bytearray()
    for py in range(SIZE):
        rows.append(0)  # PNG filter: none
        y = py + 0.5
        for px in range(SIZE):
            x = px + 0.5
            pixel = background(x, y)
            pixel = blend(pixel, RING_COLOR, ring_coverage(x, y) * 0.95)
            pixel = blend(pixel, BAR_COLOR, bar_coverage(x, y))
            rows.extend(pixel)
            rows.append(255)
    return rows


def chunk(tag: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + tag
        + payload
        + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
    )


def write_png(path: Path) -> None:
    header = struct.pack(">IIBBBBB", SIZE, SIZE, 8, 6, 0, 0, 0)
    body = zlib.compress(bytes(build_pixels()), 9)
    data = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", body)
        + chunk(b"IEND", b"")
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


if __name__ == "__main__":
    target = (
        Path(__file__).resolve().parent.parent
        / "Sources/App/Assets.xcassets/AppIcon.appiconset/AppIcon-1024.png"
    )
    write_png(target)
    print(f"wrote {target} ({target.stat().st_size} bytes)")
