#!/usr/bin/env python3
"""apply_patches.py —— 对源码树做**幂等**的小修补（自动补桩机制覆盖不到的情况）。

用法： python3 apply_patches.py <SRC_DIR>
每条补丁：文件 + 旧文本 + 新文本；已打过（能找到新文本）就跳过，打不上就报告但继续。
"""
import sys, os

SRC = sys.argv[1] if len(sys.argv) > 1 else '.'

PATCHES = [
    # oppo 树把 <linux/proc_fs.h> 嵌在 #ifdef CONFIG_MTK_FLASHLIGHT_DLPT 里，
    # 但下面的 proc_create_data() 只被 OPLUS_FEATURE_CAMERA_COMMON 包着；
    # DLPT 关闭时就会"用了但没包含" → implicit declaration of function 'proc_create_data'
    # （proc_create_data 在原厂内核里存在，所以自动插桩机制不会碰它）
    ('drivers/misc/mediatek/flashlight/flashlight-core.c',
     '#include <linux/string.h>\n',
     '#include <linux/string.h>\n#include <linux/proc_fs.h>\n'),
]


def main():
    ok = skip = fail = 0
    for rel, old, new in PATCHES:
        p = os.path.join(SRC, rel)
        if not os.path.isfile(p):
            print('[patch] MISSING %s' % rel); fail += 1; continue
        with open(p, encoding='utf-8', errors='surrogateescape') as f:
            s = f.read()
        if new in s:
            print('[patch] already %s' % rel); skip += 1; continue
        if old not in s:
            print('[patch] ANCHOR-NOT-FOUND %s' % rel); fail += 1; continue
        with open(p, 'w', encoding='utf-8', errors='surrogateescape') as f:
            f.write(s.replace(old, new, 1))
        print('[patch] applied %s' % rel); ok += 1
    print('[patch] applied=%d skipped=%d failed=%d' % (ok, skip, fail))
    return 0


if __name__ == '__main__':
    sys.exit(main())
