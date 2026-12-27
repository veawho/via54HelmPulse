"""
Pure Python stdlib ISO/IEC 18004 QR Code (Versions 1-6, Error Correction Level L, Byte Mode) SVG renderer.
Supports up to 134 UTF-8 bytes — ideal for short attribution URLs like http://host/r/abc123.
Zero external dependencies.
"""
from __future__ import annotations

from typing import List, Tuple

# (version, size, total_cw, data_cw, ec_cw_per_block, num_blocks, max_bytes, align_coords)
QR_VERSION_SPECS: List[Tuple[int, int, int, int, int, int, int, List[int]]] = [
    (1, 21, 26, 19, 7, 1, 17, []),
    (2, 25, 44, 34, 10, 1, 32, [6, 18]),
    (3, 29, 70, 55, 15, 1, 53, [6, 22]),
    (4, 33, 100, 80, 20, 1, 78, [6, 26]),
    (5, 37, 134, 108, 26, 1, 106, [6, 30]),
    (6, 41, 172, 136, 18, 2, 134, [6, 34]),
]


def _gf_mul(x: int, y: int) -> int:
    z = 0
    for i in range(7, -1, -1):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        if (y >> i) & 1:
            z ^= x
    return z


def _rs_generator(degree: int) -> List[int]:
    poly = [1]
    root = 1
    for _ in range(degree):
        nxt = [0] * (len(poly) + 1)
        for i, coeff in enumerate(poly):
            nxt[i] ^= coeff
            nxt[i + 1] ^= _gf_mul(coeff, root)
        poly = nxt
        root = _gf_mul(root, 2)
    return poly[1:]  # drop leading 1


def _rs_remainder(data: List[int], ec_len: int) -> List[int]:
    gen = _rs_generator(ec_len)
    rem = [0] * ec_len
    for b in data:
        factor = b ^ rem[0]
        rem = rem[1:] + [0]
        for i, g in enumerate(gen):
            rem[i] ^= _gf_mul(g, factor)
    return rem


def _encode_data_codewords(payload: bytes, data_cw: int) -> List[int]:
    bits: List[int] = []

    def push(val: int, length: int) -> None:
        for i in range(length - 1, -1, -1):
            bits.append((val >> i) & 1)

    push(0b0100, 4)  # Byte mode indicator
    push(len(payload), 8)  # 8-bit character count (versions 1..9)
    for b in payload:
        push(b, 8)

    cap_bits = data_cw * 8
    term = min(4, cap_bits - len(bits))
    push(0, term)
    while len(bits) % 8 != 0:
        bits.append(0)

    out: List[int] = []
    for i in range(0, len(bits), 8):
        v = 0
        for b in bits[i : i + 8]:
            v = (v << 1) | b
        out.append(v)

    pad_bytes = (0xEC, 0x11)
    idx = 0
    while len(out) < data_cw:
        out.append(pad_bytes[idx % 2])
        idx += 1
    return out


def _interleave_blocks(data: List[int], ec_cw: int, num_blocks: int) -> List[int]:
    block_size = len(data) // num_blocks
    data_blocks = [data[i * block_size : (i + 1) * block_size] for i in range(num_blocks)]
    ec_blocks = [_rs_remainder(blk, ec_cw) for blk in data_blocks]
    res: List[int] = []
    for i in range(block_size):
        for blk in data_blocks:
            res.append(blk[i])
    for i in range(ec_cw):
        for blk in ec_blocks:
            res.append(blk[i])
    return res


def _format_bits(mask: int) -> int:
    # EC Level L = 0b01
    data = (0b01 << 3) | (mask & 0b111)
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ (((rem >> 9) & 1) * 0x537)
    return ((data << 10) | rem) ^ 0x5412


def _mask_bit(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return (r // 2 + c // 3) % 2 == 0
    if mask == 5:
        return (r * c) % 2 + (r * c) % 3 == 0
    if mask == 6:
        return ((r * c) % 2 + (r * c) % 3) % 2 == 0
    return ((r + c) % 2 + (r * c) % 3) % 2 == 0


def _penalty(grid: List[List[int]]) -> int:
    n = len(grid)
    score = 0
    # Rule 1: adjacent modules in row/col of same color
    for r in range(n):
        run_c, run_l = grid[r][0], 1
        for c in range(1, n):
            if grid[r][c] == run_c:
                run_l += 1
            else:
                if run_l >= 5:
                    score += 3 + (run_l - 5)
                run_c, run_l = grid[r][c], 1
        if run_l >= 5:
            score += 3 + (run_l - 5)
    for c in range(n):
        run_c, run_l = grid[0][c], 1
        for r in range(1, n):
            if grid[r][c] == run_c:
                run_l += 1
            else:
                if run_l >= 5:
                    score += 3 + (run_l - 5)
                run_c, run_l = grid[r][c], 1
        if run_l >= 5:
            score += 3 + (run_l - 5)
    # Rule 2: 2x2 blocks
    for r in range(n - 1):
        for c in range(n - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3
    # Rule 4: dark ratio balance
    dark = sum(sum(row) for row in grid)
    pct = abs((dark * 100 // (n * n)) - 50) // 5
    score += pct * 10
    return score


def build_qr_matrix(text: str) -> List[List[int]]:
    payload = text.encode("utf-8")
    spec = None
    for s in QR_VERSION_SPECS:
        if len(payload) <= s[6]:
            spec = s
            break
    if spec is None:
        payload = payload[: QR_VERSION_SPECS[-1][6]]
        spec = QR_VERSION_SPECS[-1]

    _, size, _, data_cw, ec_cw, num_blocks, _, align = spec
    data_bytes = _encode_data_codewords(payload, data_cw)
    codewords = _interleave_blocks(data_bytes, ec_cw, num_blocks)

    modules = [[0] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def set_func(r: int, c: int, val: int) -> None:
        if 0 <= r < size and 0 <= c < size:
            modules[r][c] = val
            is_func[r][c] = True

    # Finder patterns + separators
    for fr, fc in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = fr + dr, fc + dc
                if 0 <= r < size and 0 <= c < size:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    dark = in_outer and (
                        dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
                    )
                    set_func(r, c, 1 if dark else 0)

    # Timing patterns
    for i in range(8, size - 8):
        set_func(6, i, 1 if i % 2 == 0 else 0)
        set_func(i, 6, 1 if i % 2 == 0 else 0)

    # Alignment patterns
    for ar in align:
        for ac in align:
            if (ar < 9 and ac < 9) or (ar < 9 and ac >= size - 8) or (ar >= size - 8 and ac < 9):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dark = max(abs(dr), abs(dc)) != 1
                    set_func(ar + dr, ac + dc, 1 if dark else 0)

    # Reserve format info cells + dark module
    for i in range(9):
        if i != 6:
            set_func(8, i, 0)
            set_func(i, 8, 0)
    for i in range(8):
        set_func(8, size - 1 - i, 0)
        set_func(size - 1 - i, 8, 0)
    set_func(size - 8, 8, 1)  # fixed dark module

    # Place codeword bits in zigzag order
    bit_stream: List[int] = []
    for cw in codewords:
        for i in range(7, -1, -1):
            bit_stream.append((cw >> i) & 1)

    bit_idx = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[r][c]:
                    modules[r][c] = bit_stream[bit_idx] if bit_idx < len(bit_stream) else 0
                    bit_idx += 1
        col -= 2
        upward = not upward

    # Evaluate all 8 masks and pick lowest penalty
    best_grid: List[List[int]] = []
    best_score = 10**9
    for mask in range(8):
        cand = [row[:] for row in modules]
        for r in range(size):
            for c in range(size):
                if not is_func[r][c] and _mask_bit(mask, r, c):
                    cand[r][c] ^= 1
        fb = _format_bits(mask)
        # Copy 1
        for i in range(6):
            cand[i][8] = (fb >> i) & 1
        cand[7][8] = (fb >> 6) & 1
        cand[8][8] = (fb >> 7) & 1
        cand[8][7] = (fb >> 8) & 1
        for i in range(9, 15):
            cand[8][14 - i] = (fb >> i) & 1
        # Copy 2
        for i in range(8):
            cand[8][size - 1 - i] = (fb >> i) & 1
        for i in range(8, 15):
            cand[size - 15 + i][8] = (fb >> i) & 1
        cand[size - 8][8] = 1

        sc = _penalty(cand)
        if sc < best_score:
            best_score = sc
            best_grid = cand

    return best_grid


def render_qr_svg(text: str, module_px: int = 6, border: int = 4) -> str:
    grid = build_qr_matrix(text)
    n = len(grid)
    total = (n + border * 2) * module_px
    rects: List[str] = []
    for r in range(n):
        for c in range(n):
            if grid[r][c]:
                x = (c + border) * module_px
                y = (r + border) * module_px
                rects.append(f'<rect x="{x}" y="{y}" width="{module_px}" height="{module_px}"/>')
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" width="{total}" height="{total}" shape-rendering="crispEdges">'
        f'<rect width="100%" height="100%" fill="#ffffff"/>'
        f'<g fill="#0f172a">{"".join(rects)}</g>'
        f"</svg>"
    )
