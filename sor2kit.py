# -*- coding: utf-8 -*-
"""sor2kit - Streets of Rage 2 (Mega Drive) ROM asset extractor core.

Formats ported from gsaurus' Pancake 2 (github.com/gsaurus/sor_pancakes).
Supports: SoR2/BK2 hacks (US + JP/EU), Syndicate Wars style labeled guides,
SMD interleaved dumps, and the game's custom LZ/RLE art compression.
"""
from __future__ import annotations

from PIL import Image

# ------------------------------------------------------------------ ROM utils
def be16(d, o):
    return (d[o] << 8) | d[o + 1]


def be16s(d, o):
    v = be16(d, o)
    return v - 0x10000 if v & 0x8000 else v


def be32(d, o):
    return (d[o] << 24) | (d[o + 1] << 16) | (d[o + 2] << 8) | d[o + 3]


def _deinterleave_block(raw, mode):
    """Undo Super Magic Drive interleaving. mode 0: even bytes first, 1: odd first."""
    out = bytearray(len(raw))
    n = len(raw)
    for base in range(0, n, 0x4000):
        blk = raw[base:base + 0x4000]
        if len(blk) < 0x4000:                     # trailing partial block: keep as is
            out[base:base + len(blk)] = blk
            break
        for k in range(0x2000):
            if mode == 0:
                out[base + k * 2] = blk[k]
                out[base + k * 2 + 1] = blk[k + 0x2000]
            else:
                out[base + k * 2] = blk[k + 0x2000]
                out[base + k * 2 + 1] = blk[k]
    return bytes(out)


def load_rom(path):
    """Load a ROM, de-interleaving Super Magic Drive (.smd) images if needed.

    Returns (data, info_dict).
    """
    raw = open(path, 'rb').read()
    info = {'interleaved': False, 'header_offset': 0, 'mode': -1, 'size': len(raw)}

    if raw[0x100:0x104] == b'SEGA':               # plain linear image
        return raw, info

    for skip in (0, 512):                         # possible SMD header
        blk = raw[skip:]
        for mode in (0, 1):
            try:
                d = _deinterleave_block(blk, mode)
            except Exception:
                continue
            if d[0x100:0x104] == b'SEGA':
                info['interleaved'] = True
                info['header_offset'] = skip
                info['mode'] = mode
                return d, info
    return raw, info


def rom_title(data):
    try:
        jp = data[0x120:0x150].decode('ascii', 'ignore').strip()
        us = data[0x150:0x180].decode('ascii', 'ignore').strip()
        ser = data[0x180:0x190].decode('ascii', 'ignore').strip()
        date = data[0x110:0x120].decode('ascii', 'ignore').strip()
        return jp, us, ser, date
    except Exception:
        return '', '', '', ''


# -------------------------------------------------------------- decompression
def decompress(data, addr):
    """SoR2 custom LZ/RLE (port of pk2 lib.map.Decompressor)."""
    size = data[addr] ^ (data[addr + 1] << 8)
    out = bytearray()
    pos = addr + 2
    prev = 0
    n = len(data)
    for _ in range(size):
        if pos - addr > size or pos >= n:
            break
        cb = data[pos]; pos += 1
        if cb & 0x80:                                   # LZ back-ref, len 4..7
            d0 = ((cb & 0x60) >> 5) + 4
            d1 = ((cb & 0x1F) << 8) | data[pos]; pos += 1
            for _j in range(d0):
                src = len(out) - d1
                prev = src
                out.append(out[src] if 0 <= src < len(out) else 0)
        elif (cb & 0x60) == 0x60:                       # extend previous ref
            d0 = cb & 0x1F
            for _j in range(d0):
                prev += 1
                out.append(out[prev] if prev < len(out) else 0)
        elif cb & 0x40:                                 # RLE
            if cb & 0x10:
                d0 = (((cb ^ 0x50) << 8) ^ data[pos]) + 4; pos += 1
                k = data[pos]; pos += 1
            else:
                d0 = (cb ^ 0x40) + 4
                k = data[pos]; pos += 1
            out.extend([k] * d0)
        elif cb & 0x20:                                 # long literal run
            d0 = ((cb ^ 0x20) << 8) ^ data[pos]; pos += 1
            out.extend(data[pos:pos + d0]); pos += d0
        else:                                           # short literal run
            d0 = cb
            out.extend(data[pos:pos + d0]); pos += d0
    return bytes(out)


# ------------------------------------------------------------------- palette
DAC = [0, 32, 74, 106, 148, 189, 222, 255]


def read_palette(data, addr, lines=1):
    """Read MD CRAM palette line(s), 16 colours each.

    A Mega Drive colour word is ``---- BBBB GGGG RRRR`` (top nibble unused);
    each 4-bit channel is halved into the 8-level DAC table.  Colour index 0
    is the FIRST word and is transparent for sprites.

    IMPORTANT: do not prepend an extra black entry.  Doing so shifts every
    pixel index by one: skin (index 3) becomes dark grey, outlines turn
    bright, and the whole sprite looks like a photographic negative.  That
    was the bug in the first release of the extractor.
    """
    out = []
    for i in range(16 * max(1, lines)):
        o = addr + i * 2
        w = be16(data, o) if 0 <= o and o + 2 <= len(data) else 0
        out.append((DAC[(w & 0xF) >> 1],
                    DAC[((w >> 4) & 0xF) >> 1],
                    DAC[((w >> 8) & 0xF) >> 1]))
    return out


def is_palette(data, addr, lines=1):
    """A CRAM line never sets the top nibble of any word.  Used to sanity-check
    a guide's palette address before we trust its colours."""
    n = 16 * max(1, lines)
    if addr < 0 or addr < 0x200 or addr + 2 * n > len(data):
        return False
    for i in range(n):
        if be16(data, addr + i * 2) & 0xF000:
            return False
    return True


def find_palette(data, limit=0x40000):
    """Fallback for a ROM whose guide points at a bogus palette address.

    Looks for a 16-word line: word 0 == 0 (transparent), all top nibbles
    clear, and at least 8 distinct words (a flat / empty block is not a
    palette).  SoR2 stores its palette near the start of the ROM.
    """
    end = min(len(data) - 32, limit)
    for addr in range(0x200, end, 2):
        if data[addr] or data[addr + 1]:
            continue
        words = [be16(data, addr + i * 2) for i in range(16)]
        if any(w & 0xF000 for w in words):
            continue
        if len(set(words)) >= 8:
            return addr
    return 0


# ---------------------------------------------------------------------- tiles
def render_tile(dst, px, data, off, x0, y0, pal, hflip=False, vflip=False):
    for y in range(8):
        yy = 7 - y if vflip else y
        row = off + y * 4
        for x in range(8):
            xx = 7 - x if hflip else x
            b = data[row + (x >> 1)]
            v = (b >> 4) if (x & 1) == 0 else (b & 0xF)
            if v:
                px[x0 + xx, y0 + yy] = pal[v]


def tile_sheet(data, offset, count, pal, cols=16, bg=(32, 32, 40, 255)):
    rows = (count + cols - 1) // cols
    img = Image.new('RGBA', (cols * 8, rows * 8), bg)
    px = img.load()
    for i in range(count):
        o = offset + i * 32
        if o + 32 > len(data):
            break
        render_tile(img, px, data, o, (i % cols) * 8, (i // cols) * 8, pal)
    return img


# ----------------------------------------------------------------- sprite map
class Piece:
    __slots__ = ('xr', 'xl', 'y', 'w', 'h', 'pri', 'pal_line', 'vflip', 'hflip', 'tile')


def read_sprite_map(data, addr):
    if addr + 6 > len(data) or addr < 0:
        return None
    num = be16(data, addr) + 1
    if num > 128:
        return None
    pieces = []
    for i in range(num):
        o = addr + 6 + i * 6
        if o + 6 > len(data):
            return None
        p = Piece()
        p.xr = data[o] - 256 if data[o] >= 128 else data[o]
        p.xl = data[o + 1] - 256 if data[o + 1] >= 128 else data[o + 1]
        p.y = data[o + 2] - 256 if data[o + 2] >= 128 else data[o + 2]
        wh = data[o + 3]
        p.w = ((wh >> 2) & 3) + 1
        p.h = (wh & 3) + 1
        tail = be16(data, o + 4)
        p.pri = (tail >> 15) & 1
        p.pal_line = (tail >> 13) & 3
        p.vflip = (tail >> 12) & 1
        p.hflip = (tail >> 11) & 1
        p.tile = tail & 0x7FF
        pieces.append(p)
    return pieces


def render_sprite(data, map_addr, art, pal, canvas=256):
    """art: bytes starting at the tile data (slice or decompressed blob)."""
    pieces = read_sprite_map(data, map_addr)
    if pieces is None:
        return None
    img = Image.new('RGBA', (canvas, canvas), (0, 0, 0, 0))
    origin = canvas // 2
    for p in reversed(pieces):
        w8, h8 = p.w * 8, p.h * 8
        if w8 <= 0 or h8 <= 0:
            continue
        # A 64-colour argument is a 4-line CRAM bank; honour the piece's
        # palette-line bits.  A plain 16-colour palette is used as-is.
        lpal = pal[p.pal_line * 16:(p.pal_line + 1) * 16] if len(pal) >= 64 else pal
        tmp = Image.new('RGBA', (w8, h8), (0, 0, 0, 0))
        tpx = tmp.load()
        base = p.tile * 32
        if base + p.w * p.h * 32 > len(art) + 32:
            continue
        for i in range(p.w * p.h):
            cx, cy = i // p.h, i % p.h
            off = base + i * 32
            if off + 32 > len(art):
                break
            render_tile(tmp, tpx, art, off, cx * 8, cy * 8, lpal)
        if p.hflip:
            tmp = tmp.transpose(Image.FLIP_LEFT_RIGHT)
        if p.vflip:
            tmp = tmp.transpose(Image.FLIP_TOP_BOTTOM)
        img.paste(tmp, (origin + p.xl, origin + p.y), tmp)
    return img


def crop_content(img, pad=4):
    bbox = img.getbbox()
    if bbox is None:
        return img
    l, t, r, b = bbox
    l = max(0, l - pad); t = max(0, t - pad)
    r = min(img.width, r + pad); b = min(img.height, b + pad)
    return img.crop((l, t, r, b))


# -------------------------------------------------------------- anim / frames
def _art_from_marker(data, addr):
    a0 = data[addr + 7]
    a1 = data[addr + 9]
    a2 = data[addr + 11]
    return ((a0 & 0xFF) | ((a1 << 8) & 0xFF00) | ((a2 << 16) & 0xFF0000)) * 2


def read_anim_frame(data, addr, atype, provided_art=0):
    delay = be16(data, addr)
    m = be32(data, addr + 2)
    if addr + 6 >= len(data):
        return None
    check = data[addr + 6]
    if check == 0x95 and addr + 12 <= len(data):        # embedded art pointer
        return dict(delay=delay, map=m, art=_art_from_marker(data, addr), type=0, size=12)
    if atype == 2 and addr + 10 <= len(data):
        return dict(delay=delay, map=m, art=be32(data, addr + 6), type=2, size=10)
    return dict(delay=delay, map=m, art=provided_art, type=atype, size=6)


def read_animation(data, addr, atype, provided_art=0):
    if addr + 2 > len(data):
        return None
    num = be16(data, addr)
    if num == 0 or num > 64:
        return None
    frames = []
    accum = 2
    for _ in range(num):
        f = read_anim_frame(data, addr + accum, atype, provided_art)
        if f is None:
            return None
        frames.append(f)
        accum += f['size']
    return frames


def read_character(data, anims_list, char_id, count, atype, provided_art=0,
                   tolerant=True, max_fail=2):
    """Read a character's animation list.

    The guide's animation count is an upper bound: simple objects store fewer
    animations and their pointer table is immediately followed by the frames
    themselves. In tolerant mode, unparsable entries are dropped and reading
    stops after `max_fail` consecutive failures instead of failing the whole
    character.
    """
    if anims_list + char_id * 4 + 4 > len(data):
        return None
    table = be32(data, anims_list + char_id * 4)
    if table < 0x200 or table >= len(data):
        return None
    anims, seen = [], {}
    fails = 0
    for i in range(count):
        off_addr = table + i * 2
        if off_addr + 2 > len(data):
            break
        anim_addr = off_addr + be16s(data, off_addr)
        if anim_addr in seen:
            anims.append(seen[anim_addr])
            fails = 0
            continue
        fr = read_animation(data, anim_addr, atype, provided_art)
        if fr is None:
            fails += 1
            if not tolerant or fails >= max_fail:
                break
            anims.append(None)
            continue
        fails = 0
        seen[anim_addr] = fr
        anims.append(fr)
    return [a for a in anims if a] or None


# --------------------------------------------------------------------- guides
class CharEntry:
    def __init__(self):
        self.name = ''
        self.real_id = 0
        self.palette = 0
        self.palette_label = ''
        self.type = 0
        self.art = 0
        self.art_label = ''
        self.anims_count = 0
        self.anim_file = '-'


def find_label(data, label):
    """Pancake's labeled-address resolution: addr = match + len(label), even aligned."""
    matching = label.split('#')[0] if '#' in label else label
    idx = data.find(matching.encode('ascii'))
    if idx < 0:
        return 0
    idx += len(label)
    if idx % 2:
        idx += 1
    return idx


def parse_guide(text, data=None):
    """Parse a Pancake 2 guide. Each non-empty line after the header is either
    a skip marker (single char) or 'Name|palette|type|[art]|count|animfile'."""
    lines = [l.split('//')[0].strip() for l in text.strip().splitlines()]
    lines = [l for l in lines if l]
    it = iter(lines)
    g = {}
    g['labeled'] = int(next(it)) == 1
    if g['labeled']:
        g['anims_label'] = next(it)
        g['global_col'] = int(next(it))
        g['hits_label'] = next(it)
        g['global_weap'] = int(next(it))
        g['weapons_label'] = next(it)
        g['icons_label'] = next(it)
        g['name_letters'] = int(next(it))
        g['names_label'] = next(it)
        g['stats_label'] = next(it)
        g['speed_label'] = next(it)
    else:
        g['anims_list'] = int(next(it), 16)
        g['global_col'] = int(next(it))
        g['hits_list'] = int(next(it), 16)
        g['global_weap'] = int(next(it))
        g['weapons_list'] = int(next(it), 16)
        g['icons_list'] = int(next(it), 16)
        g['name_letters'] = int(next(it))
        g['names_index'] = int(next(it))
        g['stats_list'] = int(next(it), 16)
        g['speed_list'] = int(next(it), 16)
    g['playable'] = int(next(it))
    num_objs = int(next(it)) + 1

    rest = list(it)
    chars = []
    real_id = 0
    i = 0
    while i < len(rest) and real_id < num_objs:
        line = rest[i]
        if len(line) == 1:                      # skip marker ("x")
            real_id += 1
            i += 1
            continue
        e = CharEntry()
        e.real_id = real_id
        if '|' in line:                         # compact one-line form
            parts = [p.strip() for p in line.split('|')]
            e.name = parts[0]
            try:
                e.palette = int(parts[1], 16)
            except ValueError:
                e.palette_label = parts[1]
            e.type = int(parts[2])
            idx = 3
            if e.type in (1, 3):
                try:
                    e.art = int(parts[idx], 16)
                except ValueError:
                    e.art_label = parts[idx]
                idx += 1
            e.anims_count = int(parts[idx]); idx += 1
            e.anim_file = parts[idx] if idx < len(parts) else '-'
            i += 1
        else:                                   # original Pancake multi-line form
            e.name = line
            pal = rest[i + 1]
            try:
                e.palette = int(pal, 16)
            except ValueError:
                e.palette_label = pal
            e.type = int(rest[i + 2])
            i += 3
            if e.type in (1, 3):
                art = rest[i]
                try:
                    e.art = int(art, 16)
                except ValueError:
                    e.art_label = art
                i += 1
            e.anims_count = int(rest[i]); i += 1
            e.anim_file = rest[i] if i < len(rest) else '-'
            i += 1
        chars.append(e)
        real_id += 1
    g['chars'] = chars
    if data is not None:
        resolve_guide(g, data)
    return g


def resolve_guide(g, data):
    """Resolve labels into addresses (requires the ROM)."""
    if g['labeled']:
        g['anims_list'] = find_label(data, g['anims_label'])
        g['icons_list'] = find_label(data, g['icons_label'])
        for e in g['chars']:
            if e.palette_label:
                e.palette = find_label(data, e.palette_label)
            if e.art_label:
                e.art = find_label(data, e.art_label)
    return g
