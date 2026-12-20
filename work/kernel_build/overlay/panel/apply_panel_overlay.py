#!/usr/bin/env python3
"""apply_panel_overlay.py —— 把逆向重建的面板驱动装进源码树（幂等）。

用法： python3 apply_panel_overlay.py <SRC_DIR>

做三件事：
  1) 把 overlay/panel/jty_nt36523_hs_panda_jty_fhd_45pin_1036/ 整个目录拷到
     <SRC_DIR>/drivers/misc/mediatek/lcm/ 下（该目录本来就由
     drivers/misc/mediatek/lcm/Makefile 依据 CONFIG_CUSTOM_KERNEL_LCM 自动进入，
     所以不需要改 Kconfig / 父 Makefile）。
  2) 在 mt65xx_lcm_list.h 里声明 LCM_DRIVER 符号，在 mt65xx_lcm_list.c 的
     lcm_driver_list[] 里加条目（宏 JTY_NT36523_HS_PANDA_JTY_FHD_45PIN_1036 由
     lcm/Makefile 的 `DEFINES += $(shell echo $(CONFIG_CUSTOM_KERNEL_LCM)|tr a-z A-Z)`
     自动 -D 出来）。
  3) 把 apply_patches.py 为了"列表为空"而注释掉的编译期断言**恢复**——现在列表非空，
     这条断言正好成为"面板驱动确实进了 lcm_driver_list"的编译期证据。

必须在 apply_patches.py 之后、build_kernel.sh 之前执行。
"""
import os
import shutil
import sys

PANEL = 'jty_nt36523_hs_panda_jty_fhd_45pin_1036'
MACRO = 'JTY_NT36523_HS_PANDA_JTY_FHD_45PIN_1036'
SYMBOL = PANEL + '_lcm_drv'
HERE = os.path.dirname(os.path.abspath(__file__))
LCM_REL = 'drivers/misc/mediatek/lcm'

SRC = sys.argv[1] if len(sys.argv) > 1 else '.'
LCM_DIR = os.path.join(SRC, LCM_REL)

ok = fail = 0


def note(msg):
    print('[panel] ' + msg)


def read(path):
    with open(path, encoding='utf-8', errors='surrogateescape') as f:
        return f.read()


def write(path, text):
    with open(path, 'w', encoding='utf-8', errors='surrogateescape') as f:
        f.write(text)


# ---------- 1) 驱动目录 ----------
src_dir = os.path.join(HERE, PANEL)
dst_dir = os.path.join(LCM_DIR, PANEL)
if not os.path.isdir(src_dir):
    note('MISSING overlay source %s' % src_dir)
    sys.exit(2)
os.makedirs(dst_dir, exist_ok=True)
for fn in sorted(os.listdir(src_dir)):
    s = os.path.join(src_dir, fn)
    d = os.path.join(dst_dir, fn)
    if os.path.isfile(s):
        shutil.copyfile(s, d)
        note('copied %s (%d B)' % (fn, os.path.getsize(d)))
ok += 1

# ---------- 2a) mt65xx_lcm_list.h：extern 声明 ----------
hdr = os.path.join(LCM_DIR, 'mt65xx_lcm_list.h')
if not os.path.isfile(hdr):
    note('MISSING %s' % hdr)
    fail += 1
else:
    txt = read(hdr)
    decl = 'extern struct LCM_DRIVER %s;\n' % SYMBOL
    if decl in txt:
        note('already %s (extern)' % os.path.basename(hdr))
    else:
        anchor = '#ifdef BUILD_LK\nextern void mdelay(unsigned long msec);\n#endif\n'
        if anchor not in txt:
            note('ANCHOR-NOT-FOUND %s' % hdr)
            fail += 1
        else:
            txt = txt.replace(anchor, decl + '\n' + anchor, 1)
            write(hdr, txt)
            note('added extern struct LCM_DRIVER %s' % SYMBOL)
            ok += 1

# ---------- 2b) mt65xx_lcm_list.c：列表条目 + 恢复断言 ----------
lst = os.path.join(LCM_DIR, 'mt65xx_lcm_list.c')
if not os.path.isfile(lst):
    note('MISSING %s' % lst)
    fail += 1
else:
    txt = read(lst)
    entry = ('\n/* PANEL-OVERLAY: reconstructed stock panel driver (%s) */\n'
             '#if defined(%s)\n'
             '\t&%s,\n'
             '#endif\n' % (PANEL, MACRO, SYMBOL))
    if SYMBOL in txt:
        note('already %s (list entry)' % os.path.basename(lst))
    else:
        anchor = 'struct LCM_DRIVER *lcm_driver_list[] = {\n'
        if anchor not in txt:
            note('ANCHOR-NOT-FOUND %s (lcm_driver_list[])' % lst)
            fail += 1
        else:
            txt = txt.replace(anchor, anchor + entry, 1)
            write(lst, txt)
            note('added &%s to lcm_driver_list[]' % SYMBOL)
            ok += 1

    # 恢复被 apply_patches.py 注释掉的"列表不能为空"断言
    neutral = ('/* NEUTRALIZED: ODM panel driver missing from public tree '
               '-> empty lcm_driver_list */')
    assert_line = ('LCM_COMPILE_ASSERT(sizeof(lcm_driver_list) / '
                   'sizeof(struct LCM_DRIVER *) != 0);')
    if assert_line in txt:
        note('compile-time assert already present')
    elif neutral in txt:
        txt = txt.replace(neutral, assert_line, 1)
        write(lst, txt)
        note('restored non-empty lcm_driver_list compile-time assert')
        ok += 1
    else:
        note('WARN: neither assert nor its NEUTRALIZED marker found '
             '(apply_patches.py may not have run)')

note('done ok=%d fail=%d' % (ok, fail))
sys.exit(1 if fail else 0)
