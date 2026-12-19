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

OPLUS_MACROS = [
    'COLOROS_EDIT',
    'OPLUS_ARCH_EXTENDS',
    'OPLUS_ARCH_EXTEND',
    'OPLUS_ARCH_INJECT',
    'OPLUS_BUG_COMPATIBILITY',
    'OPLUS_BUG_DEBUG',
    'OPLUS_BUG_STABILITY',
    'OPLUS_FEATURE_AGINGTEST',
    'OPLUS_FEATURE_AOD',
    'OPLUS_FEATURE_APP_MONITOR',
    'OPLUS_FEATURE_BATTERY',
    'OPLUS_FEATURE_CAMERA_COMMON',
    'OPLUS_FEATURE_CHG_BASIC',
    'OPLUS_FEATURE_DATA_EVAL',
    'OPLUS_FEATURE_DC',
    'OPLUS_FEATURE_ENABLE_MODEM_DB',
    'OPLUS_FEATURE_ENGINEERTOOLS',
    'OPLUS_FEATURE_EXFAT_SUPPORT',
    'OPLUS_FEATURE_FACERECOGNITION',
    'OPLUS_FEATURE_FASTBOOT_UNLOCK_VERIFY',
    'OPLUS_FEATURE_FG_IO_OPT',
    'OPLUS_FEATURE_FINGERPRINT',
    'OPLUS_FEATURE_HANS_FREEZE',
    'OPLUS_FEATURE_HEALTHINFO',
    'OPLUS_FEATURE_IOMONITOR',
    'OPLUS_FEATURE_LOWMEM_DBG',
    'OPLUS_FEATURE_MEMLEAK_DETECT',
    'OPLUS_FEATURE_MIPICLKCHANGE',
    'OPLUS_FEATURE_MMC_DRIVER',
    'OPLUS_FEATURE_MM_FEEDBACK',
    'OPLUS_FEATURE_MTK_ION_SEPARATE_LOCK',
    'OPLUS_FEATURE_MULTI_FREEAREA',
    'OPLUS_FEATURE_MULTI_KSWAPD',
    'OPLUS_FEATURE_NFC_CONSOFT',
    'OPLUS_FEATURE_ONSCREENFINGERPRINT',
    'OPLUS_FEATURE_OSC',
    'OPLUS_FEATURE_PHOENIX',
    'OPLUS_FEATURE_POWERINFO_STANDBY',
    'OPLUS_FEATURE_PROCESS_RECLAIM',
    'OPLUS_FEATURE_RESET_ROLLBACK_INDEX',
    'OPLUS_FEATURE_SDCARD',
    'OPLUS_FEATURE_SDCARDFS_SUPPORT',
    'OPLUS_FEATURE_SELINUX_CONTROL_LOG',
    'OPLUS_FEATURE_SENSOR',
    'OPLUS_FEATURE_SENSOR_ALGORITHM',
    'OPLUS_FEATURE_SENSOR_SMEM',
    'OPLUS_FEATURE_SENSOR_WISELIGHT',
    'OPLUS_FEATURE_SPEAKER_MUTE',
    'OPLUS_FEATURE_STORAGE_TOOL',
    'OPLUS_FEATURE_TASK_CPUSTATS',
    'OPLUS_FEATURE_THEIA',
    'OPLUS_FEATURE_TP_BASIC',
    'OPLUS_FEATURE_TP_BSPFWUPDATE',
    'OPLUS_FEATURE_UFS_DRIVER',
    'OPLUS_FEATURE_UFS_SHOW_LATENCY',
    'OPLUS_FEATURE_UIFIRST',
    'OPLUS_FEATURE_VIRTUAL_RESERVE_MEMORY',
    'OPLUS_FEATURE_WIFI_LIMMITBGSPEED',
    'OPLUS_FEATURE_WIFI_MTUDETECT',
    'OPLUS_FEATURE_WIFI_RUSUPGRADE',
    'OPLUS_FEATURE_WIFI_SLA',
    'OPLUS_FEATURE_ZRAM_OPT',
    'VENDOR_EDIT',
]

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
# ---- v14：第十七次 run 剩下的 3 个文件 ----

# (a) drivers/misc/Makefile 里 `obj-y += oplus/` 上面那行是 `#ifdef OPLUS_ARCH_EXTEND` ——
#     **Kbuild Makefile 不认 #ifdef（那是注释）**，所以这行其实是无条件生效的；
#     于是 OPPO 显示私有件被编进来，而它要的 `struct LCM_PARAMS.PANEL_SERIAL_REG` 是被裁掉的私有扩展。
if OPLUS_FEATURES == 'off':
    PATCHES.append({'kind': 'neutralize', 'path': 'drivers/misc/oplus/Makefile',
                    'note': 'OPPO display private sources need stripped LCM extensions; parent Makefile adds this dir unconditionally'})

# (b) oppo 树自身的头文件/源文件不一致：OPLUS_FEATURE_CAMERA_COMMON 未定义时，
#     头文件声明的是 6 参（多一个 bool *pool），而 cmdq_helper_ext.c 定义/调用的是 5 参。
PATCHES.append({
    'kind': 'regex', 'path': 'drivers/misc/mediatek/cmdq/v3/cmdq_helper_ext.h',
    'pattern': (r'#ifndef OPLUS_FEATURE_CAMERA_COMMON\n(?:[^\n]*\n)?'
                r'void \*cmdq_core_alloc_hw_buffer_clt\(struct device \*dev, size_t size,\n'
                r'\tdma_addr_t \*dma_handle, const gfp_t flag, enum CMDQ_CLT_ENUM clt,\n'
                r'\tbool \*pool\);'),
    'repl': ('#ifndef OPLUS_FEATURE_CAMERA_COMMON\n'
             'void *cmdq_core_alloc_hw_buffer_clt(struct device *dev, size_t size,\n'
             '\tdma_addr_t *dma_handle, const gfp_t flag, enum CMDQ_CLT_ENUM clt);'),
    'probe': 'enum CMDQ_CLT_ENUM clt);\nvoid cmdq_core_free_hw_buffer_clt',
})

# (c) msdc_cust.c：`cd_ldo_gpio` 只在 CONFIG_OPLUS_FEATURE_SDCARD（原厂没有）下声明，
#     但使用点没有门控 → 未声明；自动宏桩又会把赋值变成 `0 = ...`（expression is not assignable）。
#     做法：给出真实变量（初值 -1，非法 GPIO），并把两处 GPIO 写操作去掉。
PATCHES.append({
    'kind': 'regex', 'path': 'drivers/mmc/host/mediatek/ComboA/mt6765/msdc_cust.c',
    'pattern': r'#ifdef CONFIG_OPLUS_FEATURE_SDCARD\nunsigned int cd_ldo_gpio;\n#endif',
    'repl': ('/* NEUTRALIZED: stock kernel has no CONFIG_OPLUS_FEATURE_SDCARD, but uses are unguarded */\n'
             'unsigned int cd_ldo_gpio = -1;'),
    'probe': 'unsigned int cd_ldo_gpio = -1;',
})
PATCHES.append({
    'kind': 'regex', 'path': 'drivers/mmc/host/mediatek/ComboA/mt6765/msdc_cust.c',
    'pattern': r'__gpio_set_value\(cd_ldo_gpio, [01]\);',
    'repl': '/* NEUTRALIZED: cd-ldo gpio write (no such gpio on this board) */',
    'count': 0,
    'probe': 'NEUTRALIZED: cd-ldo gpio write',
})
PATCHES.append({
    'kind': 'regex', 'path': 'drivers/mmc/host/mediatek/ComboA/mt6765/msdc_cust.c',
    'pattern': r'gpio_direction_output\(cd_ldo_gpio, 0\);',
    'repl': '/* NEUTRALIZED: cd-ldo gpio direction (no such gpio on this board) */',
    'probe': 'NEUTRALIZED: cd-ldo gpio direction',
})

# ---- v17：本机 ODM 面板驱动（jty_nt36523_hs_panda_jty_fhd_45pin_1036）在所有公开树里都没有源码，
#      于是 mt65xx_lcm_list.c 里的 lcm_driver_list[] 是**空的**，而它后面有一句编译期断言
#      `LCM_COMPILE_ASSERT(sizeof(lcm_driver_list)/sizeof(struct LCM_DRIVER *) != 0);`
#      → "declared as an array with a negative size"。本机本来就无屏可点亮，把这条断言去掉。
PATCHES.append({
    'kind': 'regex', 'path': 'drivers/misc/mediatek/lcm/mt65xx_lcm_list.c',
    'pattern': r'LCM_COMPILE_ASSERT\(sizeof\(lcm_driver_list\)[^;]*!= 0\);',
    'repl': '/* NEUTRALIZED: ODM panel driver missing from public tree -> empty lcm_driver_list */',
    'count': 0,
    'probe': 'NEUTRALIZED: ODM panel driver missing',
})

# ---- v18：把 OPPO 特性宏关掉后，大量"声明在 #ifdef 外面、只在 #ifdef 里面用"的变量/函数
#      会变成 unused，而树里开着 -Werror（例如 DW9718TAF.c 的 af_step）。
#      在顶层 Makefile 末尾追加 -Wno-error=...（警告仍然打印，只是不再致命）。
PATCHES.append({
    'kind': 'append', 'path': 'Makefile',
    'marker': '# NEUTRALIZED-FLAGS',
    'text': ('\n# NEUTRALIZED-FLAGS: stubbing/disabling vendor features leaves unused symbols behind\n'
             'KBUILD_CFLAGS += -Wno-error=unused-variable -Wno-error=unused-function \\\n'
             '                -Wno-error=unused-value -Wno-error=unused-const-variable \\\n'
             '                -Wno-error=unused-private-field\n'),
})

# ---- v21：disp_lcm.c 的三处"特性关闭后遗症" ----
# (a) struct LCM_DRIVER::shutdown_power 被 #ifdef OPLUS_BUG_STABILITY 包着（现已关闭），
#     但 disp_lcm.c 里对它的使用**没有被门控**（源码里对应的 #ifdef 被注释掉了）。
#     做法：把该成员在结构体里无条件声明（只是个函数指针；本机没有面板驱动会填它 → 恒为 NULL，
#     那些 if (lcm_drv->shutdown_power) 判断自然为假）。
PATCHES.append({
    'kind': 'regex', 'path': 'drivers/misc/mediatek/lcm/inc/lcm_drv.h',
    'pattern': r'\tvoid \(\*resume_power\)\(void\);',
    'repl': ('\tvoid (*resume_power)(void);\n'
             '\tvoid (*shutdown_power)(void); /* NEUTRALIZED: was gated by OPLUS_BUG_STABILITY, '
             'used unguarded in disp_lcm.c */'),
    'probe': 'NEUTRALIZED: was gated by OPLUS_BUG_STABILITY',
})

# (b) disp_lcm.c 里 <linux/delay.h>（msleep）和 disp_helper.h（disp_helper_get_option）
#     原本被特性宏门控或在别处按条件包含；这两个符号在原厂内核里都存在，
#     所以自动插桩机制按规则拒绝处理 —— 这里直接补上无条件包含。
PATCHES.append({
    'kind': 'regex', 'path': 'drivers/misc/mediatek/video/mt6765/videox/disp_lcm.c',
    'pattern': r'#include "disp_lcm\.h"\n',
    'repl': ('#include "disp_lcm.h"\n'
             '#include <linux/delay.h>   /* NEUTRALIZED-INCLUDES: was gated by OPLUS_BUG_STABILITY */\n'
             '#include "disp_helper.h"    /* NEUTRALIZED-INCLUDES: disp_helper_get_option */\n'),
    'probe': 'NEUTRALIZED-INCLUDES',
})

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


def do_scan_self_define(patch, src_root):
    """扫描全树：把"文件自己 #define 某个 OPLUS/OPPO 特性宏"的三行块注释掉。

    典型（drivers/misc/mediatek/lens/mtk/sub2/sub2_lens.c）:
        #ifndef OPLUS_FEATURE_CAMERA_COMMON
        #define OPLUS_FEATURE_CAMERA_COMMON
        #endif
    特性关闭时，这种自启用会让被裁掉的私有代码重新参与编译。
    """
    import re as _re
    names = patch['macros']
    pat = _re.compile(
        r'^[ \t]*#\s*ifndef[ \t]+(' + '|'.join(names) + r')[ \t]*\n'
        r'[ \t]*#\s*define[ \t]+\1[ \t]*\n'
        r'[ \t]*#\s*endif[ \t]*$', _re.M)
    n_files = n_hits = 0
    for dirpath, dirnames, filenames in os.walk(src_root):
        dirnames[:] = [d for d in dirnames if d not in ('.git',)]
        for fn in filenames:
            if not fn.endswith(('.c', '.h', '.S')):
                continue
            full = os.path.join(dirpath, fn)
            try:
                with open(full, encoding='utf-8', errors='surrogateescape') as f:
                    txt = f.read()
            except OSError:
                continue
            if 'NEUTRALIZED-SELF-DEFINE' in txt:
                continue
            new_txt, k = pat.subn(lambda m: '/* NEUTRALIZED-SELF-DEFINE %s (feature off) */' % m.group(1), txt)
            if k:
                with open(full, 'w', encoding='utf-8', errors='surrogateescape') as f:
                    f.write(new_txt)
                n_files += 1
                n_hits += k
                print('[patch] self-define x%d %s' % (k, os.path.relpath(full, src_root)))
    print('[patch] scan_self_define: %d files, %d blocks' % (n_files, n_hits))
    return 'ok' if n_hits else 'skip'


def do_create(patch, full):
    """新建文件（marker 已存在则跳过；绝不覆盖已有真实文件）。"""
    marker = patch['marker']
    if os.path.isfile(full):
        with open(full, encoding='utf-8', errors='surrogateescape') as f:
            if marker in f.read():
                print('[patch] already %s' % patch['path']); return 'skip'
        print('[patch] EXISTS-NOT-OVERWRITTEN %s' % patch['path']); return 'skip'
    os.makedirs(os.path.dirname(full) or '.', exist_ok=True)
    with open(full, 'w', encoding='utf-8', errors='surrogateescape') as f:
        f.write(patch['text'])
    print('[patch] created %s' % patch['path']); return 'ok'


def do_append(patch, full):
    """文件末尾追加（marker 已存在则跳过）。"""
    with open(full, encoding='utf-8', errors='surrogateescape') as f:
        src = f.read()
    if patch['marker'] in src:
        print('[patch] already %s' % patch['path']); return 'skip'
    if not src.endswith('\n'):
        src += '\n'
    with open(full, 'w', encoding='utf-8', errors='surrogateescape') as f:
        f.write(src + patch['text'])
    print('[patch] appended %s' % patch['path']); return 'ok'


def do_regex(patch, full):
    """正则替换（count=0 表示全部替换）。已不匹配且替换结果已在文件里 → already。"""
    import re as _re
    with open(full, encoding='utf-8', errors='surrogateescape') as f:
        src = f.read()
    probe = patch.get('probe')
    if probe and probe in src:          # 先看探针：有些补丁的模式在打完补丁后仍然匹配
        print('[patch] already %s' % patch['path']); return 'skip'
    pat = _re.compile(patch['pattern'], patch.get('flags', 0))
    if not pat.search(src):
        print('[patch] REGEX-NO-MATCH %s' % patch['path']); return 'fail'
    out, n = pat.subn(patch['repl'], src, count=patch.get('count', 1))
    with open(full, 'w', encoding='utf-8', errors='surrogateescape') as f:
        f.write(out)
    print('[patch] applied(regex x%d) %s' % (n, patch['path'])); return 'ok'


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
    if OPLUS_FEATURES == 'off':
        r = do_scan_self_define({'macros': OPLUS_MACROS}, SRC)
        if r == 'ok':
            ok += 1
        else:
            skip += 1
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
        if not os.path.isfile(full) and kind != 'create':
            print('[patch] MISSING %s' % patch['path'])
            if kind == 'neutralize':
                skip += 1
            else:
                fail += 1
            continue
        if kind == 'neutralize':
            r = neutralize_file(full, patch['note'])
        elif kind == 'append':
            r = do_append(patch, full)
        elif kind == 'create':
            r = do_create(patch, full)
        elif kind == 'regex':
            r = do_regex(patch, full)
        else:
            r = do_edit(patch, full)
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
