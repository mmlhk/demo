# panel overlay —— 逆向重建的本机面板（MTK LCM）驱动

`jty_nt36523_hs_panda_jty_fhd_45pin_1036/` 是**从原厂 vmlinux 逆向重建**的面板驱动
（唯一权威依据：`work/recon/re/REPORT.md` §1 + `work/recon/re/disasm/panel_lcm_driver.txt`
+ `work/recon/re/extracted/`）。

## 目录

| 文件 | 作用 |
|---|---|
| `jty_..._1036/jty_..._1036.c` | 9 个回调 + 本地 `push_table` + pinctrl probe + `LCM_DRIVER` 对象 |
| `jty_..._1036/jty_..._1036.h` | 面板常量、0x48 步长的命令表条目结构、18 个 pinctrl state 名、gpio id |
| `jty_..._1036/Makefile` | `obj-$(CONFIG_MTK_LCM) += jty_..._1036.o` |
| `apply_panel_overlay.py` | 幂等安装脚本：拷驱动目录 + 改 `mt65xx_lcm_list.[ch]` + 恢复"列表非空"断言 |

## 为什么不需要改 Kconfig / 父 Makefile

`drivers/misc/mediatek/lcm/Makefile` 里已经有：

```make
LCM_LISTS := $(subst ",,$(CONFIG_CUSTOM_KERNEL_LCM))
obj-$(CONFIG_MTK_LCM) += $(foreach LCM,$(LCM_LISTS),$(LCM)/)
LCM_DEFINES := $(shell echo $(CONFIG_CUSTOM_KERNEL_LCM) | tr a-z A-Z)
DEFINES += $(foreach LCM,$(LCM_DEFINES),$(LCM))
ccflags-$(CONFIG_MTK_LCM) += $(addprefix -D, $(DEFINES))
```

原厂 `.config` 里 `CONFIG_CUSTOM_KERNEL_LCM="jty_nt36523_hs_panda_jty_fhd_45pin_1036"`，
所以：
* 目录 `drivers/misc/mediatek/lcm/jty_nt36523_hs_panda_jty_fhd_45pin_1036/` 会被自动进入；
* 宏 `-DJTY_NT36523_HS_PANDA_JTY_FHD_45PIN_1036` 会被自动定义，
  `mt65xx_lcm_list.c` 里新增的条目就是靠它门控的。

## 流水线里的位置

`Fetch+repair` → `fetch_donor` → `apply_patches.py` → **本 overlay** → `build_kernel.sh`。

必须在这个位置：`apply_patches.py` 会把 `LCM_COMPILE_ASSERT(... != 0)` 注释掉（因为公开树里
没有这个 ODM 面板驱动，列表是空的），overlay 把它恢复——现在列表非空，这条断言正好是
"面板驱动确实进了 `lcm_driver_list`"的编译期证据；而 `build_kernel.sh` 的自动补桩如果先跑，
会给我们这个还不存在的目录造一个空 `Makefile`。
