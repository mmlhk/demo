#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_kernel.py — 不刷机静态验收新内核（K10 / MT6765 / Linux 4.19.127 aarch64）

验收项（全部机器可检查）：
  1. kernel 段是合法 gzip 单流（无尾部垃圾）或裸 arm64 Image
  2. arm64 Image header：magic=ARM\\x64、text_offset=0x80000（与原厂一致）
  3. 版本串：Linux version 4.19.127 且 UTS 精确等于 4.19.127
     （带 -g<hash> 后缀会改 vermagic → vendor 模块全部拒绝加载）
  4. 内嵌 config（CONFIG_IKCONFIG=y 时可用）：
       CONFIG_SECURITY_SELINUX=y
       CONFIG_SECURITY_SELINUX_DEVELOP=y      ← setenforce 0 能用的唯一前提
       CONFIG_SECURITY_SELINUX_BOOTPARAM=y    ← selinux=0 / enforcing=0 命令行生效
       CONFIG_ALWAYS_ENFORCE 不得为 y（符号不存在则视为通过）
       CONFIG_LOCALVERSION_AUTO 不得为 y、CONFIG_LOCALVERSION=""
       CONFIG_IKCONFIG=y
     并与原厂 config（--stock-config）逐项对比 vermagic 相关符号
  5. 可选 --vmlinux：符号表里必须有 sel_write_enforce（4.19 里它被
     #ifdef CONFIG_SECURITY_SELINUX_DEVELOP 包住；原厂内核里没有这个符号）

退出码：0 = 全部必需项通过；1 = 有必需项失败。
"""
import argparse
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import zlib

REQUIRED_CONFIG = {
    'CONFIG_SECURITY_SELINUX': 'y',
    'CONFIG_SECURITY_SELINUX_DEVELOP': 'y',
    'CONFIG_SECURITY_SELINUX_BOOTPARAM': 'y',
    'CONFIG_IKCONFIG': 'y',
}
VERMAGIC_RELEVANT = [
    'CONFIG_MODVERSIONS', 'CONFIG_SMP', 'CONFIG_PREEMPT', 'CONFIG_PREEMPT_COUNT',
    'CONFIG_HZ', 'CONFIG_ARM64_PAGE_SHIFT', 'CONFIG_ARM64_4K_PAGES',
    'CONFIG_ARM64_64K_PAGES', 'CONFIG_ARM64_16K_PAGES', 'CONFIG_LOCALVERSION',
    'CONFIG_LOCALVERSION_AUTO', 'CONFIG_MODULES', 'CONFIG_MODULE_SIG',
    'CONFIG_MODULE_SIG_FORCE', 'CONFIG_MODULE_SIG_ALL', 'CONFIG_MODVERSIONS',
    'CONFIG_ARM64_VA_BITS', 'CONFIG_ARM64_PA_BITS', 'CONFIG_RELOCATABLE',
    'CONFIG_RANDOMIZE_BASE', 'CONFIG_KALLSYMS', 'CONFIG_DEBUG_INFO',
]
SYMS_REQUIRED = ['sel_write_enforce', 'sel_read_enforce']
SYMS_OPTIONAL = ['selinux_enforcing_boot', 'selinux_init', 'enforcing_set',
                 'security_setenforce', 'selinux_setenforce']


class Result:
    def __init__(self):
        self.items = []
        self.failed = 0

    def add(self, ok, name, detail, required=True):
        tag = 'PASS' if ok else ('FAIL' if required else 'WARN')
        if not ok and required:
            self.failed += 1
        self.items.append({'status': tag, 'name': name, 'detail': detail,
                           'required': required})
        print('[%s] %-34s %s' % (tag, name, detail))


def shas(b):
    return hashlib.sha256(b).hexdigest()[:16]


def parse_config(text):
    cfg = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith('# CONFIG_'):
            m = re.match(r'# (CONFIG_\w+) is not set', line)
            if m:
                cfg[m.group(1)] = 'n'
            continue
        if line.startswith('#') or line.startswith('//'):
            continue
        if '=' in line:
            k, v = line.split('=', 1)
            cfg[k.strip()] = v.strip().strip('"')
    return cfg


def extract_ikcfg(raw):
    s = raw.find(b'IKCFG_ST')
    e = raw.find(b'IKCFG_ED')
    if s < 0 or e < 0 or e <= s:
        return None
    try:
        return zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(raw[s + 8:e])
    except zlib.error:
        return None


def elf_symbols(path):
    """优先用 nm / readelf；都没有就退回字节搜索（.strtab 里找符号名）。"""
    for cmd in (['nm', '--defined-only', path],
                ['readelf', '-sW', path]):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            if r.returncode == 0 and r.stdout:
                names = set()
                for line in r.stdout.splitlines():
                    parts = line.split()
                    if parts:
                        names.add(parts[-1].split('.')[0])
                        names.add(parts[-1])
                return names, ' '.join(cmd[:1])
        except (OSError, subprocess.SubprocessError):
            continue
    data = open(path, 'rb').read()
    names = set()
    for n in SYMS_REQUIRED + SYMS_OPTIONAL:
        if n.encode() + b'\x00' in data:
            names.add(n)
    return names, 'byte-scan'


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--image', required=True, help='Image 或已 gzip 的 kernel.bin')
    ap.add_argument('--config', help='构建产出的 .config（可选，与内嵌 config 交叉核对）')
    ap.add_argument('--vmlinux', help='vmlinux（可选，用于符号表验收）')
    ap.add_argument('--stock-config', help='原厂 config（用于对比）')
    ap.add_argument('--expect-version', default='4.19.127')
    ap.add_argument('--expect-text-offset', default='0x80000')
    ap.add_argument('--dump-config', help='把内嵌 config 写到文件')
    ap.add_argument('--json', help='把结果写成 JSON')
    a = ap.parse_args()

    R = Result()
    blob = open(a.image, 'rb').read()
    R.add(True, 'input', '%s  %d B  sha256=%s' % (a.image, len(blob), shas(blob)),
          required=False)

    raw = blob
    if blob[:2] == b'\x1f\x8b':
        do = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = do.decompress(blob)
        trailing = len(do.unused_data)
        R.add(do.eof and trailing == 0, 'gzip 单流无尾部垃圾',
              'stream=%d trailing=%d raw=%d' % (len(blob) - trailing, trailing, len(raw)))
    else:
        R.add(True, '裸 Image（未压缩）', '前 8 B=%s' % blob[:8].hex(), required=False)

    magic = raw[0x38:0x3c]
    R.add(magic == b'ARM\x64', 'arm64 Image magic @0x38', repr(magic))
    if magic == b'ARM\x64':
        text_offset = struct.unpack_from('<Q', raw, 8)[0]
        image_size = struct.unpack_from('<Q', raw, 16)[0]
        flags = struct.unpack_from('<Q', raw, 24)[0]
        exp = int(a.expect_text_offset, 16)
        R.add(text_offset == exp, 'text_offset == %s（原厂值）' % a.expect_text_offset,
              'text_offset=%s image_size=%s flags=%s' %
              (hex(text_offset), hex(image_size), hex(flags)))
        R.add(flags == 0xa, 'Image flags == 0xa（原厂值）', hex(flags), required=False)

    # ---- 版本串 ----
    m = re.search(rb'Linux version ([0-9][^\s(]*)[^\x00]{0,200}', raw)
    if not m:
        R.add(False, '版本串', '镜像里找不到 "Linux version"')
    else:
        full = m.group(0)[:160].decode('utf-8', 'replace')
        uts = m.group(1).decode()
        R.add(uts == a.expect_version, 'UTS == %s' % a.expect_version,
              'uts=%r' % uts)
        R.add(a.expect_version in uts and '-' not in uts,
              'UTS 无 -g<hash> 后缀（vermagic）',
              'uts=%r  full=%r' % (uts, full[:90]), required=False)

    # ---- 内嵌 config ----
    cfg_text = None
    cfg = None
    ik = extract_ikcfg(raw)
    if ik:
        cfg_text = ik.decode('utf-8', 'replace')
        cfg = parse_config(cfg_text)
        R.add(True, '内嵌 config（IKCFG）', '%d 行 / %d 符号' %
              (len(cfg_text.splitlines()), len(cfg)))
        if a.dump_config:
            open(a.dump_config, 'w').write(cfg_text)
            print('       内嵌 config 已写入 %s' % a.dump_config)
    else:
        R.add(False, '内嵌 config（IKCFG）',
              '没有 IKCFG_ST/IKCFG_ED —— 无法静态验收；请确认 CONFIG_IKCONFIG=y',
              required=False)

    if a.config:
        file_cfg = parse_config(open(a.config).read())
        R.add(True, '构建 .config', '%s（%d 符号）' % (a.config, len(file_cfg)),
              required=False)
        if cfg is not None:
            same = all(cfg.get(k) == v for k, v in file_cfg.items()
                       if k in cfg) and all(
                file_cfg.get(k) == v for k, v in cfg.items() if k in file_cfg)
            R.add(same, '.config 与内嵌 config 一致',
                  '不一致项: %s' % [k for k in set(cfg) | set(file_cfg)
                                    if cfg.get(k) != file_cfg.get(k)][:10],
                  required=False)
        cfg = file_cfg if cfg is None else cfg

    if cfg is not None:
        for k, v in REQUIRED_CONFIG.items():
            R.add(cfg.get(k) == v, '%s=%s' % (k, v), '实际=%r' % cfg.get(k))
        ae = cfg.get('CONFIG_ALWAYS_ENFORCE')
        if ae is None:
            R.add(True, 'CONFIG_ALWAYS_ENFORCE', '该源码树里没有这个符号（无需关闭）',
                  required=False)
        else:
            R.add(ae != 'y', 'CONFIG_ALWAYS_ENFORCE != y', '实际=%r' % ae)
        R.add(cfg.get('CONFIG_LOCALVERSION_AUTO') != 'y',
              'CONFIG_LOCALVERSION_AUTO != y',
              '实际=%r（=y 会给版本加 -g<hash>，vendor 模块全挂）' %
              cfg.get('CONFIG_LOCALVERSION_AUTO'))
        R.add(cfg.get('CONFIG_LOCALVERSION', '') == '',
              'CONFIG_LOCALVERSION == ""', '实际=%r' % cfg.get('CONFIG_LOCALVERSION'))
        R.add(cfg.get('CONFIG_SECURITY_SELINUX_BOOTPARAM_VALUE') == '1',
              'BOOTPARAM_VALUE == 1（默认仍启用 SELinux）',
              '实际=%r' % cfg.get('CONFIG_SECURITY_SELINUX_BOOTPARAM_VALUE'),
              required=False)

    # ---- 与原厂 config 对比 ----
    if a.stock_config and cfg is not None:
        stock = parse_config(open(a.stock_config).read())
        diff = sorted(k for k in set(stock) | set(cfg)
                      if stock.get(k) != cfg.get(k))
        print('       与原厂 config 差异：%d 个符号' % len(diff))
        interesting = [k for k in diff
                       if k in VERMAGIC_RELEVANT or 'SELINUX' in k
                       or 'ENFORCE' in k or 'SECURITY' in k]
        R.add(not [k for k in interesting if k in VERMAGIC_RELEVANT],
              'vermagic 相关符号与原厂一致',
              '差异: %s' % [k for k in interesting if k in VERMAGIC_RELEVANT][:20],
              required=False)
        if interesting:
            for k in interesting[:40]:
                print('         %-46s 原厂=%-12s 新=%s' %
                      (k, stock.get(k), cfg.get(k)))
        if a.json:
            pass

    # ---- 符号表 ----
    if a.vmlinux:
        names, how = elf_symbols(a.vmlinux)
        for s in SYMS_REQUIRED:
            R.add(s in names, '符号 %s' % s, '查找方式=%s' % how)
        for s in SYMS_OPTIONAL:
            R.add(s in names, '符号 %s（参考）' % s,
                  '存在' if s in names else '不存在（可能被内联/未编译）', required=False)
    else:
        R.add(False, '符号表验收', '没给 --vmlinux，跳过（建议构建 vmlinux 以便查 '
                                  'sel_write_enforce）', required=False)

    print('RESULT: %s（失败 %d 项）' % ('PASS' if R.failed == 0 else 'FAIL', R.failed))
    if a.json:
        json.dump({'image': a.image, 'failed': R.failed, 'items': R.items},
                  open(a.json, 'w'), indent=1, ensure_ascii=False)
    sys.exit(0 if R.failed == 0 else 1)


if __name__ == '__main__':
    main()
