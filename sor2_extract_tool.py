# -*- coding: utf-8 -*-
"""
sor2_extract_tool - 怒之铁拳2 / Bare Knuckle 2 (Mega Drive) ROM 素材批量提取器

用法:
    sor2_extract_tool.exe rom.smd [rom2.bin ...] [选项]

常用选项:
    -o DIR          输出目录 (默认 ./sor2_out)
    --guide NAME    指南: auto | sor2_us | bk2_je | syndicate_wars | sw_zan_roo | 自定义.txt
    --no-frames     不导出单帧 PNG（只出精灵表，速度更快）
    --no-sheets     不导出精灵表
    --no-misc       不导出头像/道具
    --nested-sprites 单帧按 角色/动作 分文件夹存放（默认全部平铺在 sprites/）
    --scan          额外扫描并解压 ROM 内的压缩背景素材（较慢）
    --tiles         额外导出 ROM 中未压缩图块区域的拼图
    --gifs N        每个角色前 N 组动作导出 GIF 预览（默认 0）
    --palette ADDR  强制调色板地址（十六进制）
    --list          列出内置指南并退出
"""
from __future__ import annotations

import os
import re
import sys
import json
import time
import argparse

from PIL import Image, ImageDraw

import sor2kit
from guides_builtin import GUIDES, ANIM_NAMES, US_ITEMS, US_LIFEBAR


# ------------------------------------------------------------------ helpers
def safe(s):
    return re.sub(r'[^\w\-.() ]+', '_', s).strip().replace(' ', '_') or 'unnamed'


def log(msg):
    print(msg, flush=True)


def anim_names(anim_file, count):
    key = (anim_file or '').replace('animations/', '').strip()
    names = ANIM_NAMES.get(key, [])
    out = []
    for i in range(count):
        # Pancake's animation name files contain blank separator lines; a
        # blank name would produce an ugly filename in the flat sprite folder.
        n = names[i].strip() if i < len(names) else ''
        out.append(n if n else 'anim_%02d' % i)
    return out


def make_gif(frames, path, scale=3, fps=10, canvas=(200, 190)):
    imgs = []
    cw, ch = canvas[0] * scale, canvas[1] * scale
    for im in frames:
        w, h = im.width * scale, im.height * scale
        bg = Image.new('RGBA', (cw, ch), (250, 250, 250, 255))
        bg.paste(im.resize((w, h), Image.NEAREST),
                 ((cw - w) // 2, max(0, ch - h - 10 * scale)))
        imgs.append(bg.convert('P', palette=Image.ADAPTIVE))
    if not imgs:
        return None
    imgs[0].save(path, save_all=True, append_images=imgs[1:],
                 duration=int(1000 / fps), loop=0, disposal=2)
    return path


# ------------------------------------------------------------------ extractor
def render_character(data, e, anims, pal):
    """Returns list of (anim_index, anim_name, [PIL frames]) with deduped frames."""
    names = anim_names(e.anim_file, len(anims))
    art_blob = None
    if e.type == 1 and e.art:
        try:
            art_blob = sor2kit.decompress(data, e.art)
        except Exception:
            art_blob = None
    cache = {}
    out = []
    for ai, frames in enumerate(anims):
        row = []
        for fi, f in enumerate(frames):
            key = f['map']
            img = cache.get(key)
            if img is None:
                art = art_blob if (f['type'] == 1 and art_blob) else data
                off = 0 if (f['type'] == 1 and art_blob) else f['art']
                try:
                    img = sor2kit.render_sprite(data, f['map'], art[off:] if off < len(art) else art, pal)
                except Exception:
                    img = None
                cache[key] = img
            row.append((fi, img))
        out.append((ai, names[ai] if ai < len(names) else 'anim_%02d' % ai, row))
    unique = len([k for k, v in cache.items() if v is not None])
    return out, unique


def score_guide(data, g, sample_chars=24):
    """Count parseable character animation tables and valid palette addresses."""
    ok = 0
    checked = 0
    pal_ok = 0
    for e in g['chars'][:sample_chars]:
        checked += 1
        try:
            anims = sor2kit.read_character(data, g['anims_list'], e.real_id,
                                           e.anims_count, e.type, e.art)
        except Exception:
            anims = None
        if anims and any(len(f) for f in anims):
            ok += 1
        try:
            pa = e.palette
            pa = int(str(pa), 16) if isinstance(pa, str) else int(pa)
        except (TypeError, ValueError):
            pa = 0
        if sor2kit.is_palette(data, pa):
            pal_ok += 1
    return ok, checked, pal_ok


def pick_guide(data, forced=None):
    from guides_builtin import GUIDES as _G
    if forced and forced != 'auto':
        if forced in _G:
            return forced, sor2kit.parse_guide(_G[forced], data)
        if os.path.exists(forced):
            with open(forced, encoding='utf-8', errors='replace') as f:
                return os.path.basename(forced), sor2kit.parse_guide(f.read(), data)
        raise SystemExit('未知指南: %s（可用 --list 查看）' % forced)

    best = None
    for name, text in _G.items():
        try:
            g = sor2kit.parse_guide(text, data)
        except Exception:
            continue
        if not g.get('anims_list'):
            continue
        ok, checked, pal_ok = score_guide(data, g)
        log('  候选指南 %-16s 可解析角色 %d/%d　有效调色板 %d/%d'
            % (name, ok, checked, pal_ok, checked))
        if best is None or (ok, pal_ok) > best[0]:
            best = ((ok, pal_ok), name, g)
    if best is None or best[0][0] == 0:
        raise SystemExit('没有指南能匹配该 ROM，请用 --guide 指定或提供自定义指南文件')
    return best[1], best[2]


def extract_rom(rom_path, out_root, args):
    t0 = time.time()
    data, info = sor2kit.load_rom(rom_path)
    jp, us, ser, date = sor2kit.rom_title(data)
    stem = safe(os.path.splitext(os.path.basename(rom_path))[0])
    out = os.path.join(out_root, stem)
    os.makedirs(out, exist_ok=True)

    log('=' * 68)
    log('ROM : %s' % rom_path)
    log('大小: %d 字节 (%s)%s' % (
        len(data), hex(len(data)),
        '  [已反交错 SMD 格式]' if info['interleaved'] else ''))
    log('标题: %s / %s / %s / %s' % (jp, us, ser, date))

    gname, g = pick_guide(data, args.guide)
    log('指南: %s   动画表 @ %06X   头像表 @ %06X   角色数 %d'
        % (gname, g['anims_list'], g.get('icons_list', 0), len(g['chars'])))

    dir_frames = os.path.join(out, 'sprites')
    dir_sheets = os.path.join(out, 'sheets')
    dir_misc = os.path.join(out, 'misc')
    for d in (dir_frames, dir_sheets, dir_misc):
        os.makedirs(d, exist_ok=True)

    report = []
    manifest = []
    for e in g['chars']:
        pal_addr = args.palette if args.palette else e.palette
        try:
            pal_addr = int(str(pal_addr), 16) if isinstance(pal_addr, str) else int(pal_addr)
        except (TypeError, ValueError):
            pal_addr = e.palette
        if not sor2kit.is_palette(data, pal_addr):
            found = sor2kit.find_palette(data)
            if found:
                log('  [提示] %-16s 调色板 %06X 不是颜色表，改用自动定位的 %06X'
                    % (e.name, pal_addr, found))
                pal_addr = found
            else:
                log('  [警告] %-16s 调色板 %06X 数据异常，颜色可能不准'
                    % (e.name, pal_addr))
        pal = sor2kit.read_palette(data, pal_addr)
        try:
            anims = sor2kit.read_character(data, g['anims_list'], e.real_id,
                                           e.anims_count, e.type, e.art)
        except Exception as ex:
            anims = None
        if not anims:
            log('  [跳过] %-16s 动画表无法解析' % e.name)
            continue
        try:
            rows, total_unique = render_character(data, e, anims, pal)
        except Exception as ex:
            log('  [跳过] %-16s 渲染失败: %s' % (e.name, ex))
            continue

        if total_unique == 0:
            log('  [跳过] %-16s 无有效帧' % e.name)
            continue

        sheet_rows = []
        for ai, aname, row in rows:
            fr = [(fi, im) for fi, im in row if im]
            sheet_rows.append((ai, aname, fr))
            if args.no_frames:
                continue
            if args.nested_sprites:
                adir = os.path.join(dir_frames,
                                    '%02d_%s' % (e.real_id, safe(e.name)),
                                    '%02d_%s' % (ai, safe(aname)))
                os.makedirs(adir, exist_ok=True)
            for fi, im in fr:
                if args.nested_sprites:
                    p = os.path.join(adir, 'frame_%02d.png' % fi)
                else:
                    # one flat folder: everything stays in sprites/
                    p = os.path.join(dir_frames,
                                     '%02d_%s__%02d_%s__frame_%02d.png'
                                     % (e.real_id, safe(e.name), ai, safe(aname), fi))
                sor2kit.crop_content(im).save(p)
                manifest.append((os.path.basename(p), e.name, e.real_id,
                                 aname, ai, fi))

        # sprites sheet
        sheet_path = None
        if not args.no_sheets and sheet_rows:
            cell = 192
            lw = 190
            maxcols = max((len(r[2]) for r in sheet_rows), default=0)
            sh = Image.new('RGBA', (lw + maxcols * cell, len(sheet_rows) * cell),
                           (250, 250, 250, 255))
            dr = ImageDraw.Draw(sh)
            for ri, (ai, aname, fr) in enumerate(sheet_rows):
                y = ri * cell
                dr.text((4, y + cell // 2 - 6), '%02d %s' % (ai, aname), fill=(0, 0, 0, 255))
                dr.line([(0, y), (sh.width, y)], fill=(212, 212, 212, 255))
                for fi, im in fr:
                    t = im.resize((cell, cell), Image.LANCZOS)
                    bg = Image.new('RGBA', (cell, cell), (238, 238, 238, 255))
                    bg.paste(t, (0, 0), t)
                    sh.paste(bg, (lw + fi * cell, y))
            sheet_path = os.path.join(dir_sheets, '%02d_%s.png' % (e.real_id, safe(e.name)))
            sh.convert('RGB').save(sheet_path)

        # gifs
        made_gifs = []
        if args.gifs:
            gdir = os.path.join(out, 'gifs', '%02d_%s' % (e.real_id, safe(e.name)))
            os.makedirs(gdir, exist_ok=True)
            done = 0
            for ai, aname, fr in sheet_rows:
                if done >= args.gifs or len(fr) < 2:
                    continue
                p = os.path.join(gdir, '%02d_%s.gif' % (ai, safe(aname)))
                try:
                    if make_gif([im for _, im in fr], p):
                        made_gifs.append(p)
                        done += 1
                except Exception:
                    pass

        report.append(dict(id=e.real_id, name=e.name, type=e.type, anims=len(anims),
                           unique_frames=total_unique,
                           sheet=os.path.relpath(sheet_path, out) if sheet_path else '',
                           gifs=[os.path.relpath(p, out) for p in made_gifs]))
        log('  [OK] %-16s 动作 %-3d 独立帧 %-4d' % (e.name, len(anims), total_unique))

    # ---------------- flat single-frame manifest
    if manifest and not args.nested_sprites:
        import csv
        mp = os.path.join(dir_frames, '_manifest.csv')
        with open(mp, 'w', newline='', encoding='utf-8-sig') as f:
            w = csv.writer(f)
            w.writerow(['文件名', '角色', '角色ID', '动作', '动作ID', '帧号'])
            w.writerows(manifest)

    # ---------------- misc: portraits / items
    misc_files = []
    if not args.no_misc and g.get('icons_list'):
        try:
            portraits = []
            for e in g['chars']:
                ptr_a = g['icons_list'] + e.real_id * 4
                if ptr_a + 4 > len(data):
                    continue
                ptr = sor2kit.be32(data, ptr_a)
                if ptr < 0x200 or ptr + 0x80 > len(data):
                    continue
                pal = sor2kit.read_palette(data, e.palette)
                img = sor2kit.tile_sheet(data, ptr, 4, pal, cols=2, bg=(0, 0, 0, 0))
                img = img.resize((48, 48), Image.NEAREST)
                p = os.path.join(dir_misc, 'portrait_%02d_%s.png' % (e.real_id, safe(e.name)))
                img.save(p)
                portraits.append((e.name, img))
            if portraits:
                cols = 10
                rows = (len(portraits) + cols - 1) // cols
                sheet = Image.new('RGB', (cols * 52, rows * 72), (250, 250, 250))
                d = ImageDraw.Draw(sheet)
                for i, (nm, im) in enumerate(portraits):
                    r, c = divmod(i, cols)
                    sheet.paste(im, (c * 52 + 2, r * 72 + 2))
                    d.text((c * 52 + 2, r * 72 + 52), nm[:9], fill=(0, 0, 0))
                pp = os.path.join(dir_misc, '_portraits_all.png')
                sheet.save(pp)
                misc_files.append(pp)
        except Exception as ex:
            log('  头像提取失败: %s' % ex)

        if gname == 'sor2_us' or args.items:
            try:
                pal = sor2kit.read_palette(data, 0xA5E0)
                a, b = US_LIFEBAR
                life = []
                for i in range((b - a) // 0x80):
                    img = sor2kit.tile_sheet(data, a + i * 0x80, 4, pal, cols=2, bg=(0, 0, 0, 0))
                    img = img.resize((48, 48), Image.NEAREST)
                    img.save(os.path.join(dir_misc, 'lifebar_%02d.png' % i))
                    life.append(img)
                sheet = Image.new('RGB', (12 * 52, ((len(life) + 11) // 12) * 52), (250, 250, 250))
                for i, im in enumerate(life):
                    sheet.paste(im, ((i % 12) * 52 + 2, (i // 12) * 52 + 2))
                pp = os.path.join(dir_misc, '_lifebar_all.png')
                sheet.save(pp)
                misc_files.append(pp)
                for nm, a1, b1 in US_ITEMS:
                    tiles = (b1 - a1) // 32
                    img = sor2kit.tile_sheet(data, a1, tiles, pal, cols=max(2, tiles // 2))
                    img = img.resize((img.width * 3, img.height * 3), Image.NEAREST)
                    pp = os.path.join(dir_misc, 'item_%s.png' % nm)
                    img.save(pp)
                    misc_files.append(pp)
                log('  [OK] 头像/血条头像/道具图标 %d 项' % len(misc_files))
            except Exception as ex:
                log('  道具提取失败: %s' % ex)

    # ---------------- optional: compressed scan / raw tiles
    scan_files = []
    if args.scan:
        scan_dir = os.path.join(out, 'compressed_scan')
        os.makedirs(scan_dir, exist_ok=True)
        scan_files = scan_compressed(data, scan_dir)
        log('  [OK] 解压背景素材 %d 段' % len(scan_files))

    tile_files = []
    if args.tiles:
        tile_dir = os.path.join(out, 'tiles')
        os.makedirs(tile_dir, exist_ok=True)
        tile_files = dump_tiles(data, tile_dir)

    # ---------------- index.html
    write_index(out, rom_path, info, jp, us, ser, gname, g, report, misc_files,
                scan_files, tile_files)

    nframes = sum(r['unique_frames'] for r in report)
    log('完成: %s （%.1f 秒）' % (out, time.time() - t0))
    log('角色 %d 个 / 独立帧 %d 张%s%s，输出目录: %s' % (
        len(report), nframes,
        ' / GIF %d 个' % sum(len(r.get('gifs', [])) for r in report) if args.gifs else '',
        '' if args.no_frames else
        ('，单帧文件见 sprites/（分文件夹）' if args.nested_sprites
         else '，单帧全部平铺在 sprites/ + _manifest.csv'), out))
    return out


# ------------------------------------------------------------ optional scans
def scan_compressed(data, out_dir, regions=None):
    if regions is None:
        n = len(data)
        regions = [(0x200, min(n, 0x24000)), (0x24000, min(n, 0x60000)),
                   (0x100000, min(n, 0x140000))]
    hits = []
    for a, b in regions:
        addr = a
        while addr < b:
            r = try_decompress(data, addr)
            if r is not None:
                hits.append((addr, r))
                addr += (data[addr] | (data[addr + 1] << 8)) + 2
            else:
                addr += 2
    gray = [(0, 0, 0)] + [(255 - (i - 1) * 17,) * 3 for i in range(1, 16)]
    files = []
    for addr, blob in hits:
        tiles = len(blob) // 32
        cols = 32
        rows = (tiles + cols - 1) // cols
        img = Image.new('RGB', (cols * 8, rows * 8), (24, 24, 32))
        px = img.load()
        for i in range(tiles):
            o = i * 32
            for y in range(8):
                for x in range(8):
                    bb = blob[o + y * 4 + x // 2]
                    v = (bb >> 4) if (x & 1) == 0 else (bb & 0xF)
                    if v:
                        px[(i % cols) * 8 + x, (i // cols) * 8 + y] = gray[v]
        p = os.path.join(out_dir, 'art_%06X_%dtiles.png' % (addr, tiles))
        img.save(p)
        files.append(p)
    return files


def try_decompress(data, addr):
    import sor2kit
    n = len(data)
    if addr + 4 > n:
        return None
    size = data[addr] | (data[addr + 1] << 8)
    if size < 0x80 or size > 0x8000 or addr + 2 + size > n:
        return None
    out = bytearray()
    pos = addr + 2
    prev = 0
    try:
        for _ in range(size):
            if pos - addr > size:
                break
            cb = data[pos]; pos += 1
            if cb & 0x80:
                d0 = ((cb & 0x60) >> 5) + 4
                d1 = ((cb & 0x1F) << 8) | data[pos]; pos += 1
                for _j in range(d0):
                    src = len(out) - d1
                    if src < 0:
                        return None
                    prev = src
                    out.append(out[src])
            elif (cb & 0x60) == 0x60:
                d0 = cb & 0x1F
                for _j in range(d0):
                    prev += 1
                    if prev >= len(out):
                        return None
                    out.append(out[prev])
            elif cb & 0x40:
                if cb & 0x10:
                    d0 = (((cb ^ 0x50) << 8) ^ data[pos]) + 4; pos += 1
                    k = data[pos]; pos += 1
                else:
                    d0 = (cb ^ 0x40) + 4
                    k = data[pos]; pos += 1
                out.extend([k] * d0)
            elif cb & 0x20:
                d0 = ((cb ^ 0x20) << 8) ^ data[pos]; pos += 1
                out.extend(data[pos:pos + d0]); pos += d0
            else:
                d0 = cb
                out.extend(data[pos:pos + d0]); pos += d0
            if len(out) > 0x60000:
                return None
    except IndexError:
        return None
    if abs((pos - addr - 2) - size) > 2:
        return None
    if len(out) < 0x400 or len(out) % 32:
        return None
    z = out.count(0) / len(out)
    if z < 0.02 or z > 0.92:
        return None
    return bytes(out)


def dump_tiles(data, out_dir):
    import math
    from collections import Counter
    gray = [(0, 0, 0)] + [(255 - (i - 1) * 17,) * 3 for i in range(1, 16)]
    files = []
    step = 0x4000
    for off in range(0, len(data) - step, step):
        buf = data[off:off + step]
        c = Counter(buf)
        ent = -sum((v / len(buf)) * math.log2(v / len(buf)) for v in c.values() if v)
        z = buf.count(0) / len(buf)
        if not (0.02 < z < 0.80 and ent < 6.6):
            continue
        img = sor2kit.tile_sheet(data, off, step // 32, gray, cols=32)
        p = os.path.join(out_dir, 'tiles_%06X.png' % off)
        img.convert('RGB').save(p)
        files.append(p)
    return files


# ------------------------------------------------------------------ index
def write_index(out, rom_path, info, jp, us, ser, gname, g, report, misc_files,
                scan_files, tile_files):
    rel = lambda p: os.path.relpath(p, out).replace('\\', '/')
    h = ['''<!DOCTYPE html><html lang="zh"><head><meta charset="utf-8">
<title>素材提取结果 - %s</title><style>
body{font-family:"Microsoft YaHei",sans-serif;background:#f5f5f5;margin:24px;color:#222}
h1{font-size:20px}h2{font-size:15px;margin-top:26px}
table{border-collapse:collapse;background:#fff;font-size:13px}
td,th{border:1px solid #ddd;padding:3px 10px}
.card{display:inline-block;background:#fff;border:1px solid #ddd;border-radius:6px;margin:5px;padding:8px;text-align:center}
.card img{max-width:220px;image-rendering:pixelated}
.info{background:#fff;border:1px solid #ddd;padding:10px 14px;border-radius:6px;font-size:13px}
a{color:#06c}
</style></head><body><h1>ROM 素材提取结果</h1>
<div class="info"><b>文件：</b>%s<br><b>大小：</b>%d 字节（%s）%s<br>
<b>标题：</b>%s / %s / %s<br><b>使用指南：</b>%s　<b>动画表：</b>%06X　<b>角色数：</b>%d<br>
<b>输出：</b>sprites/ 单帧（全部平铺，文件名含角色与动作）
　sheets/ 精灵表　misc/ 头像道具　gifs/ 动图<br>
<b>单帧对照：</b><a href="sprites/_manifest.csv">sprites/_manifest.csv</a>（文件名 ↔ 角色 / 动作 / 帧号）</div>
<h2>角色一览</h2><table><tr><th>ID</th><th>角色</th><th>动作</th><th>独立帧</th><th>精灵表</th><th>GIF</th></tr>''' % (
        os.path.basename(rom_path), os.path.basename(rom_path), info['size'], hex(info['size']),
        '　（已反交错 SMD）' if info['interleaved'] else '',
        jp, us, ser, gname, g['anims_list'], len(g['chars']))]
    for r in report:
        h.append('<tr><td>%02d</td><td>%s</td><td>%d</td><td>%d</td><td><a href="%s">%s</a></td><td>%s</td></tr>' % (
            r['id'], r['name'], r['anims'], r['unique_frames'],
            r['sheet'], os.path.basename(r['sheet']) if r['sheet'] else '-',
            ' '.join('<a href="%s">%s</a>' % (x, os.path.basename(x)) for x in r.get('gifs', []))))
    h.append('</table>')
    if misc_files:
        h.append('<h2>头像 / 道具</h2>')
        for p in sorted(set(misc_files)):
            h.append('<div class="card"><img src="%s" style="max-width:520px"><div>%s</div></div>' % (rel(p), os.path.basename(p)))
    if scan_files:
        h.append('<h2>解压背景素材（灰度）</h2>')
        for p in scan_files:
            h.append('<div class="card"><img src="%s" style="max-width:280px"><div>%s</div></div>' % (rel(p), os.path.basename(p)))
    if tile_files:
        h.append('<h2>未压缩图块区域</h2>')
        for p in tile_files:
            h.append('<div class="card"><img src="%s" style="max-width:280px"><div>%s</div></div>' % (rel(p), os.path.basename(p)))
    h.append('</body></html>')
    with open(os.path.join(out, 'index.html'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(h))


# ------------------------------------------------------------------ main
def _fix_console():
    """Make Chinese output readable in a Windows console or when piped."""
    if getattr(sys, 'frozen', False):
        try:
            import subprocess
            subprocess.run('chcp 65001', shell=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass


def main(argv=None):
    _fix_console()
    frozen = getattr(sys, 'frozen', False)
    default_out = os.path.join(os.path.dirname(sys.executable), 'sor2_out') if frozen else 'sor2_out'
    ap = argparse.ArgumentParser(description='SoR2/BK2 ROM 素材提取器', add_help=True)
    ap.add_argument('roms', nargs='*', help='ROM 文件（可多个）')
    ap.add_argument('-o', '--out', default=default_out, help='输出目录 (默认 %s)' % default_out)
    ap.add_argument('--guide', default='auto', help='指南名或自定义指南文件')
    ap.add_argument('--no-frames', action='store_true')
    ap.add_argument('--no-sheets', action='store_true')
    ap.add_argument('--no-misc', action='store_true')
    ap.add_argument('--nested-sprites', action='store_true',
                    help='单帧按 角色/动作 建子文件夹（默认平铺到 sprites/）')
    ap.add_argument('--scan', action='store_true')
    ap.add_argument('--tiles', action='store_true')
    ap.add_argument('--gifs', type=int, default=0, help='每角色导出 N 组动图')
    ap.add_argument('--palette', default=None, help='强制调色板地址（十六进制）')
    ap.add_argument('--items', action='store_true', help='强制提取道具图标')
    ap.add_argument('--list', action='store_true', help='列出内置指南')
    args = ap.parse_args(argv)

    if args.list:
        print(__doc__)
        print('内置指南:')
        for k, v in GUIDES.items():
            first = [l for l in v.strip().splitlines() if l][:2]
            print('  %-16s %s' % (k, ' / '.join(first)))
        return 0

    if not args.roms:
        print(__doc__)
        print('内置指南: ' + ', '.join(GUIDES.keys()))
        print('用法示例:')
        print('  %s rom.smd' % (os.path.basename(sys.executable) if getattr(sys, 'frozen', False)
                                else 'python sor2_extract_tool.py'))
        print('  %s rom1.bin rom2.bin -o D:\\out --gifs 2 --scan' % (
            os.path.basename(sys.executable) if getattr(sys, 'frozen', False)
            else 'python sor2_extract_tool.py'))
        print('  （也可以直接把 ROM 文件拖到本程序图标上运行）\n')
        paths = []
        while True:
            try:
                s = input('请输入 ROM 路径（多个用空格分隔，直接回车退出）: ').strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not s:
                break
            paths += [p.strip('"\'') for p in s.split() if p.strip()]
            if paths:
                break
        if not paths:
            if getattr(sys, 'frozen', False):
                input('按回车键退出...')
            return 0
        args.roms = paths

    os.makedirs(args.out, exist_ok=True)
    outs = []
    for rom in args.roms:
        if not os.path.exists(rom):
            log('!! 找不到文件: %s' % rom)
            continue
        try:
            outs.append(extract_rom(rom, args.out, args))
        except SystemExit as e:
            log('!! %s: %s' % (rom, e))
        except Exception as e:
            import traceback
            traceback.print_exc()
            log('!! %s 处理失败: %s' % (rom, e))
    log('=' * 68)
    log('全部完成，共 %d 个 ROM -> %s' % (len(outs), os.path.abspath(args.out)))
    if getattr(sys, 'frozen', False):
        try:
            input('按回车键退出...')
        except Exception:
            pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
