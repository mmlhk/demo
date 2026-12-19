#!/usr/bin/env python3
"""apply_patches.py —— 对源码树做**幂等**的小修补（自动补桩机制覆盖不到的情况）。

用法： python3 apply_patches.py <SRC_DIR>

补丁类型：
  edit        文件内 old → new（已打过则跳过）
  neutralize  把整个文件换成一行注释（用于"这个文件的作用本机不需要"的情况）
"""
import sys, os

SRC = sys.argv[1] if len(sys.argv) > 1 else '.'

NEUTRAL_MARK = '# NEUTRALIZED-FILE'

PATCHES = [
    # ---- 关键：oppo 树用 OplusKernelEnvConfig.mk 把 ~40 个 OPLUS_FEATURE_* 宏无条件 -D 进 KBUILD_CFLAGS。
    # 本机原厂内核里**一个 OPPO 特性都没有**（无 print_utc_time / ux_sched_cputopo / wakelock profiler 等），
    # 这些宏打开的代码路径既编不过（私有件被裁掉）也不属于本机 → 整文件中和掉，让 #ifdef OPLUS_FEATURE_* 全部失效。
    {'kind': 'neutralize', 'path': 'OplusKernelEnvConfig.mk',
     'note': 'no OPLUS_FEATURE_* injection: device stock kernel has none of them'},
    {'kind': 'neutralize', 'path': 'oplus_native_features.mk',
     'note': 'no oplus native feature injection'},

    # ---- oppo 树自身的不一致：<linux/proc_fs.h> 被嵌在 #ifdef CONFIG_MTK_FLASHLIGHT_DLPT 里，
    # 而 proc_create_data() 的使用点只被 OPLUS_FEATURE_CAMERA_COMMON 包着。
    {'kind': 'edit', 'path': 'drivers/misc/mediatek/flashlight/flashlight-core.c',
     'old': '#include <linux/string.h>\n',
     'new': '#include <linux/string.h>\n#include <linux/proc_fs.h>\n'},
]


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


def do_neutralize(patch, full):
    with open(full, encoding='utf-8', errors='surrogateescape') as f:
        s = f.read()
    if s.lstrip().startswith(NEUTRAL_MARK):
        print('[patch] already %s' % patch['path']); return 'skip'
    with open(full, 'w', encoding='utf-8', errors='surrogateescape') as f:
        f.write('%s: %s\n# original content removed by apply_patches.py\n' % (NEUTRAL_MARK, patch['note']))
    print('[patch] neutralized %s' % patch['path']); return 'ok'


def main():
    ok = skip = fail = 0
    for patch in PATCHES:
        full = os.path.join(SRC, patch['path'])
        if not os.path.isfile(full):
            print('[patch] MISSING %s' % patch['path'])
            if patch['kind'] == 'neutralize':
                skip += 1
            else:
                fail += 1
            continue
        r = do_neutralize(patch, full) if patch['kind'] == 'neutralize' else do_edit(patch, full)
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
