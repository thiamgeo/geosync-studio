"""Pure-Python zero-dependency ISO/IEC 18004 QR Code SVG generator."""

from __future__ import annotations

import base64
from html import escape as xml_escape

# GF(256) lookup tables for QR Reed-Solomon (primitive polynomial 0x11D)
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]

# ISO 18004 Version 1..10 table for ECC Level L & M:
# (total_data_codewords, ecc_per_block, [(num_blocks, data_per_block), ...])
_VERSION_SPECS: dict[tuple[int, str], tuple[int, int, list[tuple[int, int]]]] = {
    (1, "L"): (19, 7, [(1, 19)]),
    (1, "M"): (16, 10, [(1, 16)]),
    (2, "L"): (34, 10, [(1, 34)]),
    (2, "M"): (28, 16, [(1, 28)]),
    (3, "L"): (55, 15, [(1, 55)]),
    (3, "M"): (44, 26, [(1, 44)]),
    (4, "L"): (80, 20, [(1, 80)]),
    (4, "M"): (64, 18, [(2, 32)]),
    (5, "L"): (108, 26, [(1, 108)]),
    (5, "M"): (86, 24, [(2, 43)]),
    (6, "L"): (136, 18, [(2, 68)]),
    (6, "M"): (108, 16, [(4, 27)]),
    (7, "L"): (156, 20, [(2, 78)]),
    (7, "M"): (124, 18, [(4, 31)]),
    (8, "L"): (194, 24, [(2, 97)]),
    (8, "M"): (154, 22, [(2, 38), (2, 39)]),
    (9, "L"): (232, 30, [(2, 116)]),
    (9, "M"): (182, 22, [(3, 36), (2, 37)]),
    (10, "L"): (274, 18, [(2, 68), (2, 69)]),
    (10, "M"): (216, 26, [(4, 43), (1, 44)]),
}

_ALIGNMENT_POSITIONS: dict[int, list[int]] = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
    6: [6, 34],
    7: [6, 22, 38],
    8: [6, 24, 42],
    9: [6, 26, 46],
    10: [6, 28, 50],
}

_ECC_FORMAT_BITS = {"L": 0b01, "M": 0b00, "Q": 0b11, "H": 0b10}


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        factor = [1, _GF_EXP[i]]
        nxt = [0] * (len(poly) + 1)
        for j, p_coeff in enumerate(poly):
            nxt[j] ^= _gf_mul(p_coeff, factor[0])
            nxt[j + 1] ^= _gf_mul(p_coeff, factor[1])
        poly = nxt
    return poly


def _rs_encode(data: list[int], ecc_count: int) -> list[int]:
    gen = _rs_generator_poly(ecc_count)
    buf = list(data) + [0] * ecc_count
    for i in range(len(data)):
        coef = buf[i]
        if coef != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], coef)
    return buf[len(data) :]


def _select_version_and_ecc(payload_len: int, prefer_ecc: str = "M") -> tuple[int, str]:
    ecc_order = ("M", "L") if prefer_ecc.upper() == "M" else ("L", "M")
    for ecc in ecc_order:
        for version in range(1, 11):
            total_data, _, _ = _VERSION_SPECS[(version, ecc)]
            header_bits = 4 + (8 if version <= 9 else 16)
            capacity_bytes = (total_data * 8 - header_bits) // 8
            if payload_len <= capacity_bytes:
                return version, ecc
    raise ValueError(
        f"Texte trop long pour le générateur QR autonome ({payload_len} octets, max 271)."
    )


def _build_codewords(payload: bytes, version: int, ecc: str) -> list[int]:
    total_data, ecc_per_block, groups = _VERSION_SPECS[(version, ecc)]

    bits: list[int] = []

    def _append_bits(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    # Byte mode indicator (0100) + character count
    _append_bits(0b0100, 4)
    _append_bits(len(payload), 8 if version <= 9 else 16)
    for byte in payload:
        _append_bits(byte, 8)

    capacity_bits = total_data * 8
    terminator = min(4, capacity_bits - len(bits))
    bits.extend([0] * terminator)
    while len(bits) % 8 != 0:
        bits.append(0)

    data_bytes = [
        int("".join(str(b) for b in bits[i : i + 8]), 2)
        for i in range(0, len(bits), 8)
    ]

    pad_cycle = (0xEC, 0x11)
    idx = 0
    while len(data_bytes) < total_data:
        data_bytes.append(pad_cycle[idx % 2])
        idx += 1

    # Split into RS blocks and interleave
    data_blocks: list[list[int]] = []
    ecc_blocks: list[list[int]] = []
    offset = 0
    for num_blocks, block_len in groups:
        for _ in range(num_blocks):
            blk = data_bytes[offset : offset + block_len]
            offset += block_len
            data_blocks.append(blk)
            ecc_blocks.append(_rs_encode(blk, ecc_per_block))

    interleaved: list[int] = []
    max_data_len = max(len(b) for b in data_blocks)
    for col in range(max_data_len):
        for blk in data_blocks:
            if col < len(blk):
                interleaved.append(blk[col])
    for col in range(ecc_per_block):
        for blk in ecc_blocks:
            interleaved.append(blk[col])

    return interleaved


def _format_bits(ecc: str, mask_id: int) -> int:
    data = (_ECC_FORMAT_BITS[ecc] << 3) | mask_id
    rem = data << 10
    for shift in range(4, -1, -1):
        if rem & (1 << (shift + 10)):
            rem ^= 0x537 << shift
    return ((data << 10) | rem) ^ 0x5412


def _version_bits(version: int) -> int:
    rem = version << 12
    for shift in range(5, -1, -1):
        if rem & (1 << (shift + 12)):
            rem ^= 0x1F25 << shift
    return (version << 12) | rem


def _create_function_grid(version: int) -> tuple[list[list[bool]], list[list[bool]]]:
    size = version * 4 + 17
    grid = [[False] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def _set_func(r: int, c: int, val: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            grid[r][c] = val
            is_func[r][c] = True

    def _draw_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                if dr in (-1, 7) or dc in (-1, 7):
                    _set_func(r, c, False)
                elif dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4):
                    _set_func(r, c, True)
                else:
                    _set_func(r, c, False)

    _draw_finder(0, 0)
    _draw_finder(0, size - 7)
    _draw_finder(size - 7, 0)

    # Alignment patterns
    centers = _ALIGNMENT_POSITIONS.get(version, [])
    for r_c in centers:
        for c_c in centers:
            if is_func[r_c][c_c]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    val = abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0)
                    _set_func(r_c + dr, c_c + dc, val)

    # Timing patterns
    for i in range(8, size - 8):
        val = i % 2 == 0
        if not is_func[6][i]:
            _set_func(6, i, val)
        if not is_func[i][6]:
            _set_func(i, 6, val)

    # Dark module
    _set_func(4 * version + 9, 8, True)

    # Reserve format info strips
    for i in range(9):
        if not is_func[8][i]:
            _set_func(8, i, False)
        if not is_func[i][8]:
            _set_func(i, 8, False)
    for i in range(8):
        _set_func(8, size - 1 - i, False)
        if i < 7:
            _set_func(size - 1 - i, 8, False)

    # Version information blocks for version >= 7
    if version >= 7:
        vbits = _version_bits(version)
        for bit_idx in range(18):
            bit_val = bool((vbits >> bit_idx) & 1)
            row_a = size - 11 + (bit_idx % 3)
            col_a = bit_idx // 3
            _set_func(row_a, col_a, bit_val)
            _set_func(col_a, row_a, bit_val)

    return grid, is_func


def _place_codewords(
    grid: list[list[bool]],
    is_func: list[list[bool]],
    codewords: list[int],
) -> None:
    size = len(grid)
    bit_stream: list[bool] = []
    for byte in codewords:
        for shift in range(7, -1, -1):
            bit_stream.append(bool((byte >> shift) & 1))

    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for c in (col, col - 1):
                if not is_func[r][c]:
                    val = bit_stream[bit_idx] if bit_idx < len(bit_stream) else False
                    grid[r][c] = val
                    bit_idx += 1
        upward = not upward
        col -= 2


def _mask_condition(mask_id: int, r: int, c: int) -> bool:
    if mask_id == 0:
        return (r + c) % 2 == 0
    if mask_id == 1:
        return r % 2 == 0
    if mask_id == 2:
        return c % 3 == 0
    if mask_id == 3:
        return (r + c) % 3 == 0
    if mask_id == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask_id == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask_id == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _apply_format_bits(grid: list[list[bool]], ecc: str, mask_id: int) -> None:
    size = len(grid)
    fmt = _format_bits(ecc, mask_id)
    for i in range(15):
        bit = bool((fmt >> i) & 1)
        # Copy 1: around top-left finder
        if i < 6:
            grid[8][i] = bit
        elif i < 8:
            grid[8][i + 1] = bit
        elif i == 8:
            grid[7][8] = bit
        else:
            grid[14 - i][8] = bit

        # Copy 2: top-right & bottom-left
        if i < 8:
            grid[8][size - 1 - i] = bit
        else:
            grid[size - 15 + i][8] = bit


def _penalty_score(grid: list[list[bool]]) -> int:
    size = len(grid)
    score = 0

    # Rule 1: 5+ consecutive modules in a row or column
    for is_row in (True, False):
        for i in range(size):
            run_color = None
            run_len = 0
            for j in range(size):
                val = grid[i][j] if is_row else grid[j][i]
                if val == run_color:
                    run_len += 1
                else:
                    if run_len >= 5:
                        score += 3 + (run_len - 5)
                    run_color = val
                    run_len = 1
            if run_len >= 5:
                score += 3 + (run_len - 5)

    # Rule 2: 2x2 same-color blocks
    for r in range(size - 1):
        for c in range(size - 1):
            v = grid[r][c]
            if grid[r][c + 1] == v and grid[r + 1][c] == v and grid[r + 1][c + 1] == v:
                score += 3

    # Rule 3: 1:1:3:1:1 finder-like patterns
    p1 = (True, False, True, True, True, False, True, False, False, False, False)
    p2 = (False, False, False, False, True, False, True, True, True, False, True)
    for r in range(size):
        row = grid[r]
        for c in range(size - 10):
            seg = tuple(row[c : c + 11])
            if seg == p1 or seg == p2:
                score += 40
    for c in range(size):
        col = [grid[r][c] for r in range(size)]
        for r in range(size - 10):
            seg = tuple(col[r : r + 11])
            if seg == p1 or seg == p2:
                score += 40

    # Rule 4: balance of dark modules
    dark = sum(1 for row in grid for val in row if val)
    pct = (dark * 100) / (size * size)
    prev5 = abs(int(pct // 5) * 5 - 50) // 5
    next5 = abs(int(pct // 5 + 1) * 5 - 50) // 5
    score += min(prev5, next5) * 10
    return score


def encode_qr_matrix(data: str, prefer_ecc: str = "M") -> list[list[bool]]:
    """Encode a string into an ISO 18004 QR boolean matrix (True = dark module)."""
    text = str(data or "")
    if not text:
        raise ValueError("Impossible de générer un QR Code vide.")
    payload = text.encode("utf-8")
    version, ecc = _select_version_and_ecc(len(payload), prefer_ecc=prefer_ecc)
    codewords = _build_codewords(payload, version, ecc)
    base_grid, is_func = _create_function_grid(version)
    _place_codewords(base_grid, is_func, codewords)

    size = len(base_grid)
    best_grid: list[list[bool]] | None = None
    best_score = 10**9

    for mask_id in range(8):
        cand = [
            [
                (not base_grid[r][c])
                if (not is_func[r][c] and _mask_condition(mask_id, r, c))
                else base_grid[r][c]
                for c in range(size)
            ]
            for r in range(size)
        ]
        _apply_format_bits(cand, ecc, mask_id)
        sc = _penalty_score(cand)
        if sc < best_score:
            best_score = sc
            best_grid = cand

    if best_grid is None:
        raise RuntimeError("QR matrix generation failed")
    return best_grid


def qr_to_svg(
    data: str,
    module_size: int = 6,
    quiet_zone: int = 4,
    dark_color: str = "#0F172A",
    light_color: str = "#FFFFFF",
) -> str:
    """Render an ISO 18004 QR Code as a crisp standalone SVG document."""
    matrix = encode_qr_matrix(data)
    n = len(matrix)
    ms = max(1, int(module_size))
    qz = max(0, int(quiet_zone))
    total = (n + 2 * qz) * ms

    rects = []
    for r, row in enumerate(matrix):
        y = (r + qz) * ms
        c = 0
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                x = (start + qz) * ms
                w = (c - start) * ms
                rects.append(f'<rect x="{x}" y="{y}" width="{w}" height="{ms}"/>')
            else:
                c += 1

    safe_dark = xml_escape(dark_color, quote=True)
    safe_light = xml_escape(light_color, quote=True)
    body = "".join(rects)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'width="{total}" height="{total}" shape-rendering="crispEdges">'
        f'<rect width="{total}" height="{total}" fill="{safe_light}"/>'
        f'<g fill="{safe_dark}">{body}</g>'
        f"</svg>"
    )


def qr_to_svg_bytes(
    data: str,
    module_size: int = 6,
    quiet_zone: int = 4,
    dark_color: str = "#0F172A",
    light_color: str = "#FFFFFF",
) -> bytes:
    """Render a QR Code SVG encoded as UTF-8 bytes."""
    return qr_to_svg(
        data,
        module_size=module_size,
        quiet_zone=quiet_zone,
        dark_color=dark_color,
        light_color=light_color,
    ).encode("utf-8")


def qr_to_data_uri(
    data: str,
    module_size: int = 6,
    quiet_zone: int = 4,
    dark_color: str = "#0F172A",
    light_color: str = "#FFFFFF",
) -> str:
    """Render a QR Code as a base64 SVG data URI for inline HTML/CSS embedding."""
    raw = qr_to_svg_bytes(
        data,
        module_size=module_size,
        quiet_zone=quiet_zone,
        dark_color=dark_color,
        light_color=light_color,
    )
    return "data:image/svg+xml;base64," + base64.b64encode(raw).decode("ascii")
