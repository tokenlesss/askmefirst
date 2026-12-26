"""A small QR code maker, so setting up a phone needs no other package.

Byte mode, error correction level L, versions 1 to 6 (up to 134 characters), which is plenty for a
link. Follows ISO/IEC 18004.
"""

from __future__ import annotations

# For versions 1-6 at level L: (data bytes per block, blocks, check bytes per block)
SIZES = [(19, 1, 7), (34, 1, 10), (55, 1, 15), (80, 1, 20), (108, 1, 26), (68, 2, 18)]

EXP = [1] * 512
for _i in range(1, 512):
    _v = EXP[_i - 1] << 1
    EXP[_i] = _v ^ 0x11D if _v & 0x100 else _v
LOG = {EXP[i]: i for i in range(255)}


def multiply(a: int, b: int) -> int:
    return EXP[LOG[a] + LOG[b]] if a and b else 0


def check_bytes(data: list[int], n: int) -> list[int]:
    generator = [1]
    for i in range(n):
        generator = [multiply(g, EXP[i]) ^ h for g, h in zip([0, *generator], [*generator, 0], strict=True)]
    # generator is now lowest power last
    rest = data + [0] * n
    for i in range(len(data)):
        factor = rest[i]
        for j, g in enumerate(generator):
            rest[i + j] ^= multiply(g, factor)
    return rest[-n:]


def codewords(text: bytes, version: int) -> list[int]:
    per_block, blocks, checks = SIZES[version - 1]
    room = per_block * blocks
    bits = f"0100{len(text):08b}" + "".join(f"{b:08b}" for b in text)
    bits += "0" * min(4, room * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    data = [int(bits[i : i + 8], 2) for i in range(0, len(bits), 8)]
    data += [(0xEC, 0x11)[i % 2] for i in range(room - len(data))]
    split = [data[i * per_block : (i + 1) * per_block] for i in range(blocks)]
    extra = [check_bytes(b, checks) for b in split]
    return [b[i] for i in range(per_block) for b in split] + [b[i] for i in range(checks) for b in extra]


def matrix(text: str) -> list[list[bool]]:
    raw = text.encode()
    version = next((v for v, s in enumerate(SIZES, 1) if len(raw) + 2 <= s[0] * s[1]), 0)
    if not version:
        raise ValueError("the link is too long for a QR code")
    n = 17 + 4 * version
    dark = [[False] * n for _ in range(n)]
    fixed = [[False] * n for _ in range(n)]

    def put(row: int, col: int, on: bool) -> None:
        if 0 <= row < n and 0 <= col < n:
            dark[row][col], fixed[row][col] = on, True

    for i in range(n):  # timing lines
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for r0, c0 in ((3, 3), (3, n - 4), (n - 4, 3)):  # the three big corner squares
        for r in range(-4, 5):
            for c in range(-4, 5):
                put(r0 + r, c0 + c, max(abs(r), abs(c)) not in (2, 4))
    if version > 1:  # the small square
        for r in range(-2, 3):
            for c in range(-2, 3):
                put(n - 7 + r, n - 7 + c, max(abs(r), abs(c)) != 1)
    draw_format(put, n, 0)

    bits = "".join(f"{w:08b}" for w in codewords(raw, version))
    i, up = 0, True
    for right in range(n - 1, 0, -2):
        right -= right <= 6
        for step in range(n):
            row = n - 1 - step if up else step
            for col in (right, right - 1):
                if not fixed[row][col]:
                    dark[row][col] = i < len(bits) and bits[i] == "1"
                    i += 1
        up = not up

    best = None
    for mask, rule in enumerate(MASKS):
        tried = [[dark[r][c] ^ (not fixed[r][c] and rule(r, c)) for c in range(n)] for r in range(n)]

        def put_tried(row: int, col: int, on: bool, grid: list[list[bool]] = tried) -> None:
            grid[row][col] = on

        draw_format(put_tried, n, mask)
        score = penalty(tried)
        if best is None or score < best[0]:
            best = (score, tried)
    assert best
    return best[1]


MASKS = [
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: r * c % 2 + r * c % 3 == 0,
    lambda r, c: (r * c % 2 + r * c % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + r * c % 3) % 2 == 0,
]


def draw_format(put, n: int, mask: int) -> None:  # type: ignore[no-untyped-def]
    data = 0b01 << 3 | mask  # level L
    rest = data
    for _ in range(10):
        rest = rest << 1 ^ (rest >> 9) * 0x537
    bits = (data << 10 | rest) ^ 0x5412
    for i in range(15):
        on = bool(bits >> i & 1)
        # around the top left corner
        if i < 6:
            put(i, 8, on)
        elif i < 8:
            put(i + 1, 8, on)
        elif i == 8:
            put(8, 7, on)
        else:
            put(8, 14 - i, on)
        # and again, split over the other two
        if i < 8:
            put(8, n - 1 - i, on)
        else:
            put(n - 15 + i, 8, on)
    put(n - 8, 8, True)


def penalty(grid: list[list[bool]]) -> int:
    n = len(grid)
    score = 0
    for lines in (grid, [list(col) for col in zip(*grid, strict=True)]):
        for line in lines:
            text = "".join("1" if x else "0" for x in line)
            run = 1
            for a, b in zip(text, text[1:] + "x", strict=True):
                if a == b:
                    run += 1
                else:
                    score += run - 2 if run >= 5 else 0
                    run = 1
            for pattern in ("10111010000", "00001011101"):
                score += 40 * sum(text.startswith(pattern, i) for i in range(n))
    for r in range(n - 1):
        for c in range(n - 1):
            if grid[r][c] == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3
    share = sum(map(sum, grid)) * 100 / n**2
    return score + 10 * int(abs(share - 50) / 5)


def draw(text: str) -> str:
    """The code as text, two rows to a line, light on dark so it works in a dark terminal."""
    grid = matrix(text)
    n = len(grid)

    def light(r: int, c: int) -> bool:
        return not (0 <= r < n and 0 <= c < n and grid[r][c])

    lines = []
    for r in range(-2, n + 2, 2):
        line = "".join(
            {(True, True): "█", (True, False): "▀", (False, True): "▄", (False, False): " "}[
                light(r, c), light(r + 1, c)
            ]
            for c in range(-2, n + 2)
        )
        # Black on white, whatever the colours of the terminal are.
        lines.append(f"     \033[97;40m{line}\033[0m")
    return "\n".join(lines) + "\n"
