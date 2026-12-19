#!/usr/bin/env python3
"""apply_patches.py —— 对源码树做**幂等**的小修补（自动补桩机制覆盖不到的情况）。

用法： python3 apply_patches.py <SRC_DIR>

环境变量：
  OPLUS_FEATURES=off|on   默认 off。
      off = 本机原厂内核没有任何 OPPO 特性 → 关掉 OplusKernelEnvConfig.mk 的宏注入，
            并把 uifirst 子系统（依赖 OPLUS_FEATURE_UIFIRST 往 task_struct/rq 里加的成员）整体停用；
      on  = 保留 OPPO 特性宏（需要 vendor/oplus 私有件齐全，否则会缺符号/缺类型）。

补丁类型：
  edit             文件内 old → new（已打过则跳过）
  neutralize       把整个文件换成一行注释（"这个文件的作用本机不需要"）
  glob_neutralize  对匹配到的每个文件做 neutralize
"""
import sys, os, glob

SRC = sys.argv[1] if len(sys.argv) > 1 else '.'
OPLUS_FEATURES = os.environ.get('OPLUS_FEATURES', 'off').strip().lower()
NEUTRAL_MARK = '# NEUTRALIZED-FILE'

PATCHES = []

if OPLUS_FEATURES == 'off':
    # ---- 关键：oppo 树用 OplusKernelEnvConfig.mk 把 ~40 个 OPLUS_FEATURE_* 宏无条件 -D 进 KBUILD_CFLAGS。
    # 本机原厂内核里一个 OPPO 特性都没有（无 print_utc_time / ux_sched_cputopo / uifirst / wakelock profiler）。
    PATCHES += [
        {'kind': 'neutralize', 'path': 'OplusKernelEnvConfig.mk',
         'note': 'no OPLUS_FEATURE_* injection: device stock kernel has none of them'},
        {'kind': 'neutralize', 'path': 'oplus_native_features.mk',
         'note': 'no oplus native feature injection'},
        # ---- uifirst 子系统：源码与头文件直接访问 task_struct.static_ux/dynamic_ux/ux_entry、
        #      rq.ux_thread_list 等"只有 OPLUS_FEATURE_UIFIRST 打开时才存在"的成员；
        #      特性关掉后必须整体停用（不编译 + 头文件置空），否则满屏 "no member named"。
        {'kind': 'neutralize', 'path': 'kernel/uifirst/Makefile',
         'note': 'uifirst subsystem disabled (needs OPLUS_FEATURE_UIFIRST struct extensions)'},
        {'kind': 'neutralize', 'path': 'include/linux/uifirst/Makefile',
         'note': 'uifirst subsystem disabled'},
        {'kind': 'glob_neutralize', 'glob': 'kernel/uifirst/*.h',
         'note': 'uifirst header emptied (feature off)'},
        {'kind': 'glob_neutralize', 'glob': 'include/linux/uifirst/*.h',
         'note': 'uifirst header emptied (feature off)'},
    ]

# ---- oppo 树自身的不一致：<linux/proc_fs.h> 被嵌在 #ifdef CONFIG_MTK_FLASHLIGHT_DLPT 里，
# 而 proc_create_data() 的使用点只被 OPLUS_FEATURE_CAMERA_COMMON 包着。
PATCHES.append({
    'kind': 'edit', 'path': 'drivers/misc/mediatek/flashlight/flashlight-core.c',
    'old': '#include <linux/string.h>\n',
    'new': '#include <linux/string.h>\n#include <linux/proc_fs.h>\n',
})


C_EXT = ('.h', '.c', '.S', '.s', '.hh', '.hpp')


def neutralize_file(path, note):
    """把文件内容换成一则注释。注释风格按扩展名选：C 源码/头文件必须用 /* */，
    写成 Makefile 风格的 # 会被 clang 判成 invalid preprocessing directive。"""
    with open(path, encoding='utf-8', errors='surrogateescape') as f:
        s = f.read()
    if NEUTRAL_MARK in s[:200]:
        print('[patch] already %s' % path); return 'skip'
    if path.endswith(C_EXT):
        body = '/* %s: %s */\n/* original content removed by apply_patches.py */\n' % (NEUTRAL_MARK, note)
    else:
        body = '# %s: %s\n# original content removed by apply_patches.py\n' % (NEUTRAL_MARK, note)
    with open(path, 'w', encoding='utf-8', errors='surrogateescape') as f:
        f.write(body)
    print('[patch] neutralized %s' % path); return 'ok'


def do_edit(patch, full):
    with open(full, encoding='utf-8', errors='surrogateescape') as f:
        s = f.read()
    old, new = patch['old'], patch['new']
    if new in s:
        print('[patch] already %s' % patch['path']); return 'skip'
    if old not in s:
        print('[patch] ANCHOR-NOT-FOUND %s' % patch['path']); return 'fail'
    with open(full, 'w', encoding='utf-8', errors='surrogateescape') as f:
        f.write(s.replace(old, new, 1))
    print('[patch] applied %s' % patch['path']); return 'ok'


def main():
    ok = skip = fail = 0
    print('[patch] OPLUS_FEATURES=%s' % OPLUS_FEATURES)
    for patch in PATCHES:
        kind = patch['kind']
        if kind == 'glob_neutralize':
            matches = sorted(glob.glob(os.path.join(SRC, patch['glob'])))
            if not matches:
                print('[patch] MISSING glob %s' % patch['glob']); skip += 1; continue
            for m in matches:
                r = neutralize_file(m, patch['note'])
                ok += (r == 'ok'); skip += (r == 'skip'); fail += (r != 'ok' and r != 'skip')
            continue
        full = os.path.join(SRC, patch['path'])
        if not os.path.isfile(full):
            print('[patch] MISSING %s' % patch['path'])
            if kind == 'neutralize':
                skip += 1
            else:
                fail += 1
            continue
        r = neutralize_file(full, patch['note']) if kind == 'neutralize' else do_edit(patch, full)
        if r == 'ok':
            ok += 1
        elif r == 'skip':
            skip += 1
        else:
            fail += 1
    print('[patch] applied=%d skipped=%d failed=%d' % (ok, skip, fail))
    return 0


if __name__ == '__main__':
    sys.exit(main())
