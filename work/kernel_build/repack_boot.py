#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""repack_boot.py — K10 / MT6765 (k62v1_64_bsp) boot.img 重打包工具

设计原则（沿用前序会话 tools/twrp/repack.py 的思路，但补齐 AVB 与自检）：
  * 只替换 kernel 段；header 页 / ramdisk / dtb / AVB vbmeta 一律逐字节沿用原厂；
  * 所有 header 字段（page_size、addr、cmdline、os_version、id、dtb_addr…）不改；
  * 输出严格等于分区大小（33,554,432 B），尾部重建 AVB footer；
  * 自检模式：用原厂 kernel 重新打包，必须与原厂 boot_a.img 逐字节一致。

子命令
  info            解析并打印 boot.img 的全部格式细节（header / 段 / gzip / dtb / AVB）
  build           用新 kernel + 原厂 ramdisk/dtb 重打包
  selftest        用原厂 kernel 重打包并与原厂镜像逐字节比对（验证打包逻辑）
  gzip            确定性 gzip（mtime=0 / XFL=2 / OS=3，与原厂 kernel.bin 帧一致）
  extract-vbmeta  从 boot.img 里抠出内嵌 vbmeta blob（keep 模式需要）

AVB 三种模式（--avb）
  keep     复用原厂 vbmeta blob（OEM 签名，key 与 vbmeta_a 体系一致），只重算 footer 位置。
           默认。依据：原厂 boot 的 hash descriptor 覆盖 18,941,952 B，而现网镜像是
           19,165,184 B（Magisk 扩了 ramdisk）仍能启动 → lk 并不校验该 hash。
  avbtool  用 AOSP avbtool + test key 重新签（标准 272 B header）。需要配合
           `fastboot erase vbmeta_a/b`，否则 lk 因 key 不匹配拒载。
  none     不加 footer（仅诊断用；MTK lk 会拒绝没有 AVB footer 的 boot.img）。
"""
import argparse
import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import zlib

PAGE_DEFAULT = 2048
PARTITION_SIZE_DEFAULT = 33554432          # boot_a / boot_b = 32 MiB
AVB_FOOTER_MAGIC = b'AVBf'
AVB_FOOTER_SIZE = 64
AVB_VBMETA_MAGIC = b'AVB0'

# 旧版（MTK / pre-1.0）vbmeta header：256 B，没有 auth 块偏移字段
VBMETA_HDR_LEGACY = 256
# 标准（AOSP avbtool 1.x / libavb 1.0）vbmeta header：272 B
VBMETA_HDR_STANDARD = 272


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #
def u32(d, o):
    return struct.unpack_from('<I', d, o)[0]


def u64(d, o):
    return struct.unpack_from('<Q', d, o)[0]


def be32(d, o):
    return struct.unpack_from('>I', d, o)[0]


def be64(d, o):
    return struct.unpack_from('>Q', d, o)[0]


def paged(n, page):
    return (n + page - 1) // page * page


def sha(b):
    return hashlib.sha256(b).hexdigest()


def shas(b):
    return sha(b)[:16]


def read(path):
    with open(path, 'rb') as f:
        return f.read()


def write(path, data):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    mode = 'wb' if isinstance(data, (bytes, bytearray)) else 'w'
    with open(path, mode) as f:
        f.write(data)


def cstr(b):
    return b.split(b'\x00')[0].decode('utf-8', 'replace')


def die(msg):
    print('[FATAL] ' + msg, file=sys.stderr)
    sys.exit(2)


# --------------------------------------------------------------------------- #
# 确定性 gzip（与原厂 kernel.bin / ramdisk.bin 的帧头完全一致）
# --------------------------------------------------------------------------- #
def gzip_bytes(data, level=9):
    """1f8b 08 00 | mtime=0 | XFL=2(最大压缩) | OS=3(Unix) + raw deflate + crc32 + isize"""
    co = zlib.compressobj(level, zlib.DEFLATED, -zlib.MAX_WBITS)
    body = co.compress(data) + co.flush()
    xfl = 2 if level >= 9 else (4 if level == 1 else 0)
    hdr = b'\x1f\x8b\x08\x00' + struct.pack('<I', 0) + bytes([xfl, 3])
    return hdr + body + struct.pack('<II', zlib.crc32(data) & 0xffffffff,
                                    len(data) & 0xffffffff)


def gzip_info(b):
    """返回 (是否gzip, 帧头字段, 流长度, 未用尾部字节数, 解压长度)"""
    if b[:2] != b'\x1f\x8b':
        return None
    flags = b[3]
    mtime = struct.unpack_from('<I', b, 4)[0]
    xfl, os_byte = b[8], b[9]
    do = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = do.decompress(b)
    consumed = len(b) - len(do.unused_data)
    return {
        'flags': flags, 'mtime': mtime, 'xfl': xfl, 'os': os_byte,
        'stream_len': consumed, 'trailing_bytes': len(do.unused_data),
        'eof': do.eof, 'raw_len': len(out), 'raw_sha256': shas(out),
    }


def decompress(b):
    return zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(b)


# --------------------------------------------------------------------------- #
# boot header / 段
# --------------------------------------------------------------------------- #
def parse_header(blob):
    if blob[:8] != b'ANDROID!':
        die('不是 AOSP boot image（magic=%r）' % blob[:8])
    if len(blob) < 1660:
        die('镜像太短，读不到 v2 header（%d B）' % len(blob))
    h = {
        'kernel_size': u32(blob, 8), 'kernel_addr': u32(blob, 12),
        'ramdisk_size': u32(blob, 16), 'ramdisk_addr': u32(blob, 20),
        'second_size': u32(blob, 24), 'second_addr': u32(blob, 28),
        'tags_addr': u32(blob, 32), 'page_size': u32(blob, 36),
        'header_version': u32(blob, 40), 'os_version': u32(blob, 44),
        'name': blob[48:64], 'cmdline': blob[64:576], 'id': blob[576:608],
        'extra_cmdline': blob[608:1632],
        'recovery_dtbo_size': 0, 'recovery_dtbo_offset': 0, 'header_size': 0,
        'dtb_size': 0, 'dtb_addr': 0,
    }
    if h['header_version'] >= 1:
        h['recovery_dtbo_size'] = u32(blob, 1632)
        h['recovery_dtbo_offset'] = u64(blob, 1636)
        h['header_size'] = u32(blob, 1644)
    if h['header_version'] >= 2:
        h['dtb_size'] = u32(blob, 1648)
        h['dtb_addr'] = u64(blob, 1652)
    return h


def segment_layout(h):
    """返回 [(name, offset, size)]，顺序与 mkbootimg 一致。"""
    p = h['page_size'] or PAGE_DEFAULT
    off = p
    out = []
    for name, size in (('kernel', h['kernel_size']), ('ramdisk', h['ramdisk_size']),
                       ('second', h['second_size']),
                       ('recovery_dtbo', h['recovery_dtbo_size']),
                       ('dtb', h['dtb_size'])):
        if size:
            out.append((name, off, size))
            off += paged(size, p)
    return out, off


def segments(blob, h):
    lay, end = segment_layout(h)
    return {n: blob[o:o + s] for n, o, s in lay}, end


def decode_os_version(v):
    a = (v >> 25) & 0x7f
    b = (v >> 18) & 0x7f
    c = (v >> 11) & 0x7f
    year = ((v >> 4) & 0x7f) + 2000
    month = v & 0xf
    return '%d.%d.%d  patch=%04d-%02d' % (a, b, c, year, month)


# --------------------------------------------------------------------------- #
# AVB
# --------------------------------------------------------------------------- #
def parse_footer(blob):
    if len(blob) < AVB_FOOTER_SIZE:
        return None
    f = blob[-AVB_FOOTER_SIZE:]
    if f[:4] != AVB_FOOTER_MAGIC:
        return None
    return {
        'version_major': be32(f, 4), 'version_minor': be32(f, 8),
        'original_image_size': be64(f, 12), 'vbmeta_offset': be64(f, 20),
        'vbmeta_size': be64(f, 28),
        'reserved_nonzero': any(f[36:]),
    }


def parse_vbmeta(v):
    """同时兼容 legacy(256B) 与 standard(272B) 两种 header 布局。"""
    if v[:4] != AVB_VBMETA_MAGIC:
        return None
    info = {'magic': v[:4].decode(), 'size': len(v), 'sha256': shas(v)}
    # --- standard ---
    try:
        s = {}
        s['auth_off'], s['auth_size'], s['aux_off'], s['aux_size'] = \
            struct.unpack_from('>QQQQ', v, 12)
        s['alg'] = be32(v, 44)
        (s['hash_off'], s['hash_size'], s['sig_off'], s['sig_size'],
         s['pk_off'], s['pk_size'], s['pkm_off'], s['pkm_size'],
         s['desc_off'], s['desc_size']) = struct.unpack_from('>QQQQQQQQQQ', v, 48)
        s['rollback_index'] = be64(v, 128)
        s['flags'] = be32(v, 136)
        s['ril'] = be32(v, 140)
        s['release'] = cstr(v[144:192])
        sane = (0 < s['auth_size'] <= len(v) and 0 <= s['aux_size'] <= len(v)
                and s['auth_off'] + s['auth_size'] + s['aux_size'] + VBMETA_HDR_STANDARD
                <= len(v) + 4096 and s['aux_off'] < (1 << 32))
        if sane:
            info.update(layout='standard(272B)', header_size=VBMETA_HDR_STANDARD, **s)
            base = VBMETA_HDR_STANDARD + s['auth_off']
            aux = v[VBMETA_HDR_STANDARD + s['aux_off']:
                    VBMETA_HDR_STANDARD + s['aux_off'] + s['aux_size']]
            info['descriptors'] = parse_descriptors(aux, s['desc_off'], s['desc_size'])
            pk = aux[s['pk_off']:s['pk_off'] + s['pk_size']]
            if len(pk) >= 8:
                info['pubkey_bitlen'] = be32(pk, 0)
                info['pubkey_n0inv'] = hex(be32(pk, 4))
            return info
    except struct.error:
        pass
    # --- legacy：aux_off 相对 header 末尾，auth 块紧跟 header ---
    try:
        s = {}
        s['aux_off'], s['aux_size'] = struct.unpack_from('>QQ', v, 12)
        s['alg'] = be32(v, 28)
        (s['hash_off'], s['hash_size'], s['sig_off'], s['sig_size'],
         s['pk_off'], s['pk_size'], s['pkm_off'], s['pkm_size'],
         s['desc_off'], s['desc_size']) = struct.unpack_from('>QQQQQQQQQQ', v, 32)
        s['rollback_index'] = be64(v, 112)
        s['flags'] = be32(v, 120)
        s['ril'] = be32(v, 124)
        s['release'] = cstr(v[128:176])
        info.update(layout='legacy(256B, 无 auth 偏移字段)',
                    header_size=VBMETA_HDR_LEGACY, **s)
        aux = v[VBMETA_HDR_LEGACY + s['aux_off']:
                VBMETA_HDR_LEGACY + s['aux_off'] + s['aux_size']]
        info['descriptors'] = parse_descriptors(aux, s['desc_off'], s['desc_size'])
        pk = aux[s['pk_off']:s['pk_off'] + s['pk_size']]
        if len(pk) >= 8:
            info['pubkey_bitlen'] = be32(pk, 0)
            info['pubkey_n0inv'] = hex(be32(pk, 4))
        return info
    except struct.error:
        return info


def parse_descriptors(aux, off, size):
    out = []
    o = off
    end = min(len(aux), off + size)
    names = {0: 'property', 1: 'hashtree', 2: 'hash', 3: 'kernel_cmdline',
             4: 'chain_partition'}
    while o + 16 <= end:
        tag, nbytes = struct.unpack_from('>QQ', aux, o)
        body = aux[o + 16:o + 16 + nbytes]
        d = {'tag': tag, 'kind': names.get(tag, '?'), 'nbytes': nbytes}
        ascii_preview = ''.join(chr(c) if 32 <= c < 127 else '.'
                                for c in body[:80])
        d['preview'] = ascii_preview
        if tag == 2 and nbytes >= 8:
            d['image_size'] = be64(body, 0)
        out.append(d)
        o += 16 + nbytes
        if nbytes == 0:
            break
    return out


def build_footer(original_image_size, vbmeta_offset, vbmeta_size):
    return (AVB_FOOTER_MAGIC + struct.pack('>II', 1, 0)
            + struct.pack('>QQQ', original_image_size, vbmeta_offset, vbmeta_size)
            + b'\x00' * 28)


# --------------------------------------------------------------------------- #
# dtb（MTK 64 B 头 + FDT）
# --------------------------------------------------------------------------- #
def dtb_info(b):
    info = {'size': len(b), 'sha256': shas(b)}
    fdt = b.find(b'\xd0\x0d\xfe\xed')
    info['fdt_offset'] = fdt if fdt >= 0 else None
    if fdt >= 0 and len(b) >= fdt + 40:
        info['fdt_totalsize'] = be32(b, fdt + 4)
        info['fdt_version'] = be32(b, fdt + 20)
    if fdt == 64:
        info['mtk_header'] = {
            'magic': hex(be32(b, 0)), 'total_size': be32(b, 4),
            'u32@8': be32(b, 8), 'u32@12': be32(b, 12), 'u32@16': be32(b, 16),
            'u32@20': be32(b, 20), 'u32@24': be32(b, 24), 'u32@28': be32(b, 28),
            'fdt_size': be32(b, 32), 'fdt_offset': be32(b, 36),
        }
    return info


# --------------------------------------------------------------------------- #
# info
# --------------------------------------------------------------------------- #
def cmd_info(a):
    blob = read(a.image)
    h = parse_header(blob)
    p = h['page_size'] or PAGE_DEFAULT
    lay, image_end = segment_layout(h)
    print('== %s  (%d B = %.2f MiB)' % (a.image, len(blob), len(blob) / 1048576))
    print('-- mkbootimg header --')
    print('  header_version   : %d' % h['header_version'])
    print('  page_size        : %d' % p)
    print('  header_size      : %d (字段值)' % h['header_size'])
    print('  kernel           : %d B @ %s' % (h['kernel_size'], hex(h['kernel_addr'])))
    print('  ramdisk          : %d B @ %s' % (h['ramdisk_size'], hex(h['ramdisk_addr'])))
    print('  second           : %d B @ %s' % (h['second_size'], hex(h['second_addr'])))
    print('  recovery_dtbo    : %d B (offset %s)' % (h['recovery_dtbo_size'],
                                                    hex(h['recovery_dtbo_offset'])))
    print('  dtb              : %d B @ %s' % (h['dtb_size'], hex(h['dtb_addr'])))
    print('  tags_addr        : %s' % hex(h['tags_addr']))
    print('  os_version       : 0x%08x -> %s' % (h['os_version'], decode_os_version(h['os_version'])))
    print('  name             : %r' % cstr(h['name']))
    print('  cmdline          : %r' % cstr(h['cmdline']))
    print('  extra_cmdline    : %r' % cstr(h['extra_cmdline']))
    print('  id[32]           : %s' % h['id'].hex())
    print('-- segments --')
    segs, _ = segments(blob, h)
    for name, off, size in lay:
        b = segs[name]
        line = '  %-14s off=%#-10x size=%-10d sha256=%s magic=%s' % (
            name, off, size, shas(b), b[:8].hex())
        print(line)
        if name in ('kernel', 'ramdisk'):
            gi = gzip_info(b)
            if gi:
                print('     gzip: mtime=%d xfl=%d os=%d stream=%d trailing=%d '
                      'raw=%d raw_sha256=%s' % (gi['mtime'], gi['xfl'], gi['os'],
                                                gi['stream_len'], gi['trailing_bytes'],
                                                gi['raw_len'], gi['raw_sha256']))
                if name == 'kernel':
                    raw = decompress(b)
                    if raw[0x38:0x3c] == b'ARM\x64':
                        print('     Image: text_offset=%s image_size=%s flags=%s '
                              'magic=ARM\\x64' % (hex(u64(raw, 8)), hex(u64(raw, 16)),
                                                  hex(u64(raw, 24))))
                    else:
                        print('     Image: 0x38 处不是 ARM\\x64 magic（%s）' %
                              raw[0x38:0x3c].hex())
                    if b'IKCFG_ST' in raw:
                        print('     内嵌 config: 有（IKCFG_ST/IKCFG_ED，可用于静态验收）')
            else:
                print('     非 gzip（前 8 B: %s）' % b[:8].hex())
        if name == 'dtb':
            di = dtb_info(b)
            print('     dtb: %s' % json.dumps(di, ensure_ascii=False))
        if name == 'ramdisk':
            gi = gzip_info(b)
            if gi:
                raw = decompress(b)
                print('     cpio magic=%r  含 magiskinit=%s' %
                      (raw[:6], b'magiskinit' in raw))
    print('  image_end(padded) : %d (%#x)' % (image_end, image_end))
    print('  slack             : %d B' % (len(blob) - image_end))
    # slack 里除 vbmeta / footer 外应为全 0
    f = parse_footer(blob)
    print('-- AVB --')
    if not f:
        print('  没有 AVB footer（MTK lk 会拒绝这种镜像）')
    else:
        print('  footer: ver=%d.%d original_image_size=%d vbmeta_offset=%#x '
              'vbmeta_size=%d reserved_nonzero=%s' %
              (f['version_major'], f['version_minor'], f['original_image_size'],
               f['vbmeta_offset'], f['vbmeta_size'], f['reserved_nonzero']))
        v = blob[f['vbmeta_offset']:f['vbmeta_offset'] + f['vbmeta_size']]
        vi = parse_vbmeta(v)
        if vi:
            print('  vbmeta: layout=%s size=%d sha256=%s' %
                  (vi.get('layout'), vi['size'], vi['sha256']))
            print('          alg=%s rollback_index=%s flags=%s rollback_index_location=%s '
                  'release=%r' % (vi.get('alg'), vi.get('rollback_index'),
                                  vi.get('flags'), vi.get('ril'), vi.get('release')))
            print('          pubkey: bitlen=%s n0inv=%s' %
                  (vi.get('pubkey_bitlen'), vi.get('pubkey_n0inv')))
            print('          auth: hash@%s/%s sig@%s/%s  aux@%s/%s desc@%s/%s pk@%s/%s' %
                  (vi.get('hash_off'), vi.get('hash_size'), vi.get('sig_off'),
                   vi.get('sig_size'), vi.get('aux_off'), vi.get('aux_size'),
                   vi.get('desc_off'), vi.get('desc_size'), vi.get('pk_off'),
                   vi.get('pk_size')))
            for d in vi.get('descriptors', []):
                extra = ''
                if 'image_size' in d:
                    extra = ' image_size=%d' % d['image_size']
                print('          desc tag=%-2d %-16s nbytes=%-5d%s  %s' %
                      (d['tag'], d['kind'], d['nbytes'], extra, d['preview'][:60]))
            # slack 校验
            tail = bytearray(blob[image_end:])
            vb0 = f['vbmeta_offset'] - image_end
            tail[vb0:vb0 + f['vbmeta_size']] = b'\x00' * f['vbmeta_size']
            tail[-AVB_FOOTER_SIZE:] = b'\x00' * AVB_FOOTER_SIZE
            print('  slack 除 vbmeta/footer 外是否全 0: %s' % (not any(tail)))
    if a.json:
        out = {'header': {k: (v.hex() if isinstance(v, bytes) else v)
                          for k, v in h.items()},
               'layout': [{'name': n, 'offset': o, 'size': s} for n, o, s in lay],
               'image_end': image_end, 'footer': f}
        print(json.dumps(out, indent=1, ensure_ascii=False))


# --------------------------------------------------------------------------- #
# build
# --------------------------------------------------------------------------- #
def load_kernel(path, mode):
    b = read(path)
    if mode == 'gzip':
        return b
    if mode == 'raw':
        return gzip_bytes(b)
    # auto
    if b[:2] == b'\x1f\x8b':
        return b
    return gzip_bytes(b)


def cmd_build(a):
    tpl = read(a.template)
    h = parse_header(tpl)
    p = h['page_size'] or PAGE_DEFAULT
    hdr_page = bytearray(tpl[:p])
    tpl_segs, tpl_end = segments(tpl, h) if len(tpl) > p else ({}, p)

    if not a.kernel:
        die('必须给 --kernel')
    kernel = load_kernel(a.kernel, a.kernel_mode)
    ramdisk = read(a.ramdisk) if a.ramdisk else tpl_segs.get('ramdisk', b'')
    dtb = read(a.dtb) if a.dtb else tpl_segs.get('dtb', b'')
    second = tpl_segs.get('second', b'')
    rdtbo = tpl_segs.get('recovery_dtbo', b'')
    if not ramdisk:
        die('没有 ramdisk：模板只有 header 页时必须显式给 --ramdisk')
    if a.dtb is None and 'dtb' not in tpl_segs and h['dtb_size']:
        die('没有 dtb：模板只有 header 页时必须显式给 --dtb')

    partition_size = a.partition_size or (len(tpl) if len(tpl) > p else PARTITION_SIZE_DEFAULT)

    # ---- header：只改 size 字段 ----
    struct.pack_into('<I', hdr_page, 8, len(kernel))
    struct.pack_into('<I', hdr_page, 16, len(ramdisk))
    struct.pack_into('<I', hdr_page, 24, len(second))
    if h['header_version'] >= 1:
        struct.pack_into('<I', hdr_page, 1632, len(rdtbo))
    if h['header_version'] >= 2:
        struct.pack_into('<I', hdr_page, 1648, len(dtb))
    if a.cmdline is not None:
        cb = a.cmdline.encode()
        if len(cb) > 511:
            die('cmdline 超过 511 字节')
        hdr_page[64:576] = cb + b'\x00' * (512 - len(cb))

    body = bytearray()
    body += bytes(hdr_page)
    for seg in (kernel, ramdisk, second, rdtbo, dtb):
        if seg:
            body += seg + b'\x00' * (paged(len(seg), p) - len(seg))
    image_end = len(body)

    # ---- header diff ----
    new_h = parse_header(bytes(hdr_page))
    print('== header 字段对比（模板 vs 新镜像）==')
    fields = ['header_version', 'page_size', 'kernel_addr', 'ramdisk_addr',
              'second_addr', 'tags_addr', 'os_version', 'name', 'cmdline',
              'extra_cmdline', 'id', 'recovery_dtbo_offset', 'header_size',
              'dtb_addr', 'kernel_size', 'ramdisk_size', 'second_size',
              'recovery_dtbo_size', 'dtb_size']
    for k in fields:
        ov, nv = h.get(k), new_h.get(k)
        same = ov == nv
        def fmt(x):
            if isinstance(x, bytes):
                return repr(cstr(x)) if k in ('name', 'cmdline', 'extra_cmdline') \
                    else x.hex()
            if k in ('kernel_addr', 'ramdisk_addr', 'second_addr', 'tags_addr',
                     'dtb_addr', 'recovery_dtbo_offset') and isinstance(x, int):
                return hex(x)
            if k == 'os_version' and isinstance(x, int):
                return '0x%08x' % x
            return str(x)
        print('  %-4s %-22s %-34s -> %s' % ('OK' if same else 'DIFF', k,
                                            fmt(ov), fmt(nv)))

    print('== 段 ==')
    print('  kernel  %10d B  sha256=%s  (模板 %d B)' %
          (len(kernel), shas(kernel), h['kernel_size']))
    print('  ramdisk %10d B  sha256=%s  (模板 %d B)' %
          (len(ramdisk), shas(ramdisk), h['ramdisk_size']))
    print('  dtb     %10d B  sha256=%s  (模板 %d B)' %
          (len(dtb), shas(dtb), h['dtb_size']))
    print('  image_end(padded) = %d (%#x)，模板 = %d' %
          (image_end, image_end, tpl_end if len(tpl) > p else -1))

    # ---- AVB ----
    if a.avb == 'none':
        out = bytearray(partition_size)
        out[:image_end] = body
        print('== AVB ==\n  none（无 footer；lk 会拒绝，仅诊断用）')
    elif a.avb == 'keep':
        if a.vbmeta:
            vbmeta = read(a.vbmeta)
        else:
            f = parse_footer(tpl)
            if not f:
                die('模板没有 AVB footer，keep 模式必须显式给 --vbmeta')
            vbmeta = tpl[f['vbmeta_offset']:f['vbmeta_offset'] + f['vbmeta_size']]
        vbmeta_offset = image_end
        if vbmeta_offset + len(vbmeta) + AVB_FOOTER_SIZE > partition_size:
            die('镜像放不下：image_end(%d)+vbmeta(%d)+footer(%d) > %d' %
                (image_end, len(vbmeta), AVB_FOOTER_SIZE, partition_size))
        out = bytearray(partition_size)
        out[:image_end] = body
        out[vbmeta_offset:vbmeta_offset + len(vbmeta)] = vbmeta
        out[partition_size - AVB_FOOTER_SIZE:] = build_footer(
            vbmeta_offset, vbmeta_offset, len(vbmeta))
        print('== AVB (keep) ==')
        print('  复用 vbmeta blob: %d B sha256=%s' % (len(vbmeta), shas(vbmeta)))
        print('  vbmeta_offset=%#x vbmeta_size=%d original_image_size=%d' %
              (vbmeta_offset, len(vbmeta), vbmeta_offset))
        vi = parse_vbmeta(vbmeta)
        if vi:
            print('  vbmeta: layout=%s alg=%s rollback_index=%s flags=%s pubkey_bitlen=%s' %
                  (vi.get('layout'), vi.get('alg'), vi.get('rollback_index'),
                   vi.get('flags'), vi.get('pubkey_bitlen')))
            for d in vi.get('descriptors', []):
                if 'image_size' in d:
                    print('  注意：原厂 hash descriptor image_size=%d，与新镜像 %d 不一致'
                          '（原厂现网镜像本身也不一致，lk 不校验）' % (d['image_size'], image_end))
    else:  # avbtool
        if not a.avbtool:
            die('avbtool 模式必须给 --avbtool')
        if not a.key:
            die('avbtool 模式必须给 --key')
        with tempfile.TemporaryDirectory() as td:
            tmp = os.path.join(td, 'body.img')
            write(tmp, bytes(body))
            cmd = [sys.executable, a.avbtool, 'add_hash_footer',
                   '--image', tmp,
                   '--partition_size', str(partition_size),
                   '--partition_name', a.partition_name,
                   '--hash_algorithm', 'sha256',
                   '--algorithm', a.algorithm,
                   '--key', a.key,
                   '--rollback_index', str(a.rollback_index),
                   '--salt', a.salt]
            print('== AVB (avbtool) ==\n  $ ' + ' '.join(cmd))
            r = subprocess.run(cmd, capture_output=True, text=True)
            sys.stdout.write(r.stdout)
            sys.stderr.write(r.stderr)
            if r.returncode != 0:
                die('avbtool 失败 rc=%d' % r.returncode)
            out = bytearray(read(tmp))
        if len(out) != partition_size:
            die('avbtool 输出大小 %d != 分区大小 %d' % (len(out), partition_size))

    if len(out) != partition_size:
        die('输出大小 %d != 分区大小 %d' % (len(out), partition_size))

    # ---- 自校验 ----
    f = parse_footer(bytes(out))
    if a.avb != 'none':
        if not f:
            die('自校验失败：输出没有 AVB footer')
        v = bytes(out[f['vbmeta_offset']:f['vbmeta_offset'] + f['vbmeta_size']])
        if parse_vbmeta(v) is None:
            die('自校验失败：footer 指向的 vbmeta 不是 AVB0')
        print('  自校验: footer OK（vbmeta_offset=%#x vbmeta_size=%d）'
              % (f['vbmeta_offset'], f['vbmeta_size']))
    nh = parse_header(bytes(out))
    if nh['kernel_size'] != len(kernel) or nh['ramdisk_size'] != len(ramdisk):
        die('自校验失败：header size 字段与实际段不符')

    write(a.out, bytes(out))
    print('== 输出 ==')
    print('  %s  %d B  sha256=%s' % (a.out, len(out), sha(bytes(out))))
    if a.manifest:
        man = {
            'out': a.out, 'out_size': len(out), 'out_sha256': sha(bytes(out)),
            'kernel': {'size': len(kernel), 'sha256': sha(kernel)},
            'ramdisk': {'size': len(ramdisk), 'sha256': sha(ramdisk)},
            'dtb': {'size': len(dtb), 'sha256': sha(dtb)},
            'image_end': image_end, 'avb_mode': a.avb, 'footer': f,
            'template': a.template,
        }
        write(a.manifest, json.dumps(man, indent=1, ensure_ascii=False) + '\n')
        print('  manifest -> %s' % a.manifest)


def cmd_selftest(a):
    """用原厂 kernel 重打包，必须与模板逐字节一致。"""
    tpl = read(a.template)
    f = parse_footer(tpl)
    if not f:
        die('模板没有 AVB footer，无法自检')
    h = parse_header(tpl)
    segs, _ = segments(tpl, h)
    with tempfile.TemporaryDirectory() as td:
        for name in ('kernel', 'ramdisk', 'dtb'):
            if name in segs:
                write(os.path.join(td, name + '.bin'), segs[name])
        vbmeta_path = os.path.join(td, 'vbmeta.bin')
        write(vbmeta_path, tpl[f['vbmeta_offset']:f['vbmeta_offset'] + f['vbmeta_size']])
        out_path = os.path.join(td, 'out.img')
        ns = argparse.Namespace(
            template=a.template, kernel=os.path.join(td, 'kernel.bin'),
            kernel_mode='gzip', ramdisk=os.path.join(td, 'ramdisk.bin'),
            dtb=os.path.join(td, 'dtb.bin') if 'dtb' in segs else None,
            partition_size=len(tpl), avb='keep', vbmeta=vbmeta_path,
            avbtool=None, key=None, algorithm='SHA256_RSA2048', salt='00' * 32,
            rollback_index=0, partition_name='boot', cmdline=None,
            out=out_path, manifest=None)
        cmd_build(ns)
        got = read(out_path)
    ok = got == tpl
    print('== selftest ==')
    print('  模板 sha256 = %s' % sha(tpl))
    print('  重打包 sha256 = %s' % sha(got))
    if not ok:
        n = min(len(got), len(tpl))
        diff = [i for i in range(n) if got[i] != tpl[i]]
        print('  首个差异偏移: %s（共 %d 字节不同）' %
              (hex(diff[0]) if diff else 'N/A', len(diff)))
        sys.exit(1)
    print('  逐字节一致 OK')


def cmd_check(a):
    """验收重打包产物：段内容 / 大小 / AVB footer 是否符合预期。"""
    blob = read(a.image)
    fails = []

    def req(ok, msg):
        print('[%s] %s' % ('PASS' if ok else 'FAIL', msg))
        if not ok:
            fails.append(msg)

    req(len(blob) == a.expect_size, '镜像大小 %d == %d' % (len(blob), a.expect_size))
    h = parse_header(blob)
    p = h['page_size'] or PAGE_DEFAULT
    req(h['header_version'] == 2, 'header_version == 2（实际 %d）' % h['header_version'])
    req(p == 2048, 'page_size == 2048（实际 %d）' % p)
    segs, image_end = segments(blob, h)

    def same_seg(name, path):
        if not path:
            return
        want = read(path)
        got = segs.get(name, b'')
        if want[:2] == b'\x1f\x8b' or got[:2] != b'\x1f\x8b':
            ok = got == want
            req(ok, '%s 段与 %s 逐字节一致（%d B）' % (name, path, len(want)))
        else:
            ok = decompress(got) == decompress(want)
            req(ok, '%s 段解压后与 %s 一致' % (name, path))
        req(len(got) == h['%s_size' % name],
            'header %s_size == 实际段长（%d）' % (name, len(got)))

    same_seg('kernel', a.kernel)
    same_seg('ramdisk', a.ramdisk)
    same_seg('dtb', a.dtb)
    req(h['second_size'] == 0 and h['recovery_dtbo_size'] == 0,
        'second / recovery_dtbo 为空（与原厂一致）')
    if a.template:
        tpl = read(a.template)
        th = parse_header(tpl)
        for k in ('kernel_addr', 'ramdisk_addr', 'second_addr', 'tags_addr',
                  'page_size', 'os_version', 'name', 'cmdline', 'extra_cmdline',
                  'id', 'dtb_addr', 'header_size', 'recovery_dtbo_offset'):
            req(th.get(k) == h.get(k), 'header 字段 %s 与模板一致' % k)

    f = parse_footer(blob)
    if a.avb == 'none':
        req(f is None, '无 AVB footer（--avb none）')
    else:
        req(f is not None, '有 AVB footer')
        if f:
            req(f['vbmeta_offset'] == image_end,
                'vbmeta_offset(%#x) == image_end(%#x)' % (f['vbmeta_offset'], image_end))
            req(f['original_image_size'] == image_end,
                'footer original_image_size == image_end')
            v = blob[f['vbmeta_offset']:f['vbmeta_offset'] + f['vbmeta_size']]
            vi = parse_vbmeta(v)
            req(vi is not None, 'footer 指向的 vbmeta 可解析（AVB0）')
            if vi:
                print('       vbmeta: layout=%s alg=%s rollback_index=%s flags=%s '
                      'pubkey_bitlen=%s' % (vi.get('layout'), vi.get('alg'),
                                           vi.get('rollback_index'), vi.get('flags'),
                                           vi.get('pubkey_bitlen')))
            if a.vbmeta:
                req(v == read(a.vbmeta), 'vbmeta blob 与 %s 逐字节一致' % a.vbmeta)
            tail = bytearray(blob[image_end:])
            vb0 = f['vbmeta_offset'] - image_end
            tail[vb0:vb0 + f['vbmeta_size']] = b'\x00' * f['vbmeta_size']
            tail[-AVB_FOOTER_SIZE:] = b'\x00' * AVB_FOOTER_SIZE
            req(not any(tail), 'vbmeta/footer 之外的 slack 全 0')
    req(image_end + 1600 + AVB_FOOTER_SIZE <= len(blob),
        'image_end + vbmeta + footer 放得下（image_end=%d）' % image_end)
    print('RESULT: %s（失败 %d 项）' % ('PASS' if not fails else 'FAIL', len(fails)))
    sys.exit(0 if not fails else 1)


def cmd_gzip(a):
    b = read(a.src)
    write(a.dst, gzip_bytes(b, a.level))
    gi = gzip_info(read(a.dst))
    print('%s -> %s  raw=%d gz=%d (mtime=%d xfl=%d os=%d)' %
          (a.src, a.dst, len(b), gi['stream_len'], gi['mtime'], gi['xfl'], gi['os']))


def cmd_extract_vbmeta(a):
    blob = read(a.image)
    f = parse_footer(blob)
    if not f:
        die('镜像没有 AVB footer')
    v = blob[f['vbmeta_offset']:f['vbmeta_offset'] + f['vbmeta_size']]
    write(a.out, v)
    print('%s: vbmeta %d B @ %#x sha256=%s -> %s' %
          (a.image, len(v), f['vbmeta_offset'], shas(v), a.out))


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)

    s = sub.add_parser('info')
    s.add_argument('image')
    s.add_argument('--json', action='store_true')
    s.set_defaults(func=cmd_info)

    s = sub.add_parser('build')
    s.add_argument('--template', required=True, help='原厂 boot.img 或 2048B header 页')
    s.add_argument('--kernel', required=True, help='新内核：Image 或已 gzip 的 kernel.bin')
    s.add_argument('--kernel-mode', choices=['auto', 'gzip', 'raw'], default='auto')
    s.add_argument('--ramdisk')
    s.add_argument('--dtb')
    s.add_argument('--out', required=True)
    s.add_argument('--partition-size', type=int, default=0)
    s.add_argument('--avb', choices=['keep', 'avbtool', 'none'], default='keep')
    s.add_argument('--vbmeta', help='keep 模式用的 vbmeta blob（默认从模板提取）')
    s.add_argument('--avbtool', help='avbtool.py 路径（avbtool 模式）')
    s.add_argument('--key', help='签名私钥 PEM（avbtool 模式）')
    s.add_argument('--algorithm', default='SHA256_RSA2048')
    s.add_argument('--salt', default='00' * 32, help='十六进制 salt（默认全 0，保证可复现）')
    s.add_argument('--rollback-index', type=int, default=0)
    s.add_argument('--partition-name', default='boot')
    s.add_argument('--cmdline', help='覆盖 cmdline（默认原样保留）')
    s.add_argument('--manifest')
    s.set_defaults(func=cmd_build)

    s = sub.add_parser('selftest')
    s.add_argument('template')
    s.set_defaults(func=cmd_selftest)

    s = sub.add_parser('check')
    s.add_argument('image')
    s.add_argument('--kernel')
    s.add_argument('--ramdisk')
    s.add_argument('--dtb')
    s.add_argument('--vbmeta')
    s.add_argument('--template', help='原厂 header 页或整镜像，用于比对不变字段')
    s.add_argument('--expect-size', type=int, default=PARTITION_SIZE_DEFAULT)
    s.add_argument('--avb', choices=['keep', 'avbtool', 'none'], default='keep')
    s.set_defaults(func=cmd_check)

    s = sub.add_parser('gzip')
    s.add_argument('src')
    s.add_argument('dst')
    s.add_argument('--level', type=int, default=9)
    s.set_defaults(func=cmd_gzip)

    s = sub.add_parser('extract-vbmeta')
    s.add_argument('image')
    s.add_argument('out')
    s.set_defaults(func=cmd_extract_vbmeta)

    a = ap.parse_args()
    a.func(a)


if __name__ == '__main__':
    main()
