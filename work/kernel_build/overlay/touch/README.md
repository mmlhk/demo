# K10 触摸驱动 overlay —— Novatek NT36523 SPI（host-download）

把已核验的 Novatek NT36xxx SPI 触摸驱动接进 oppo mt6765 内核构建。

## 目录

| 路径 | 说明 |
|---|---|
| `nt36xxxspi/` | 驱动本体（10 个文件）。装到源码树 `drivers/input/touchscreen/nt36xxxspi/` |
| `apply_overlay.sh` | 幂等挂载脚本：拷文件 + 追加 `Kconfig` source / `Makefile` obj- 行 |
| `CHANGES.diff` | `nt36xxxspi/` 相对**首选驱动原样**（JulianDroske / lenovo tbj606f）的全部差异 |

## 首选驱动来源（原样复用的基线）

`work/recon/sources_touch/JulianDroske/linux_kernel_lenovo_tbj606f__dev__drivers/input/touchscreen/nt36xxxspi/`
（10 个文件，与本机吻合点见 `work/recon/LEADS.md`：`.name = "NVT-ts"`、compatible `novatek,NVT-ts-spi`、
input name `NVTCapacitiveTouchScreen`、`phys=input/ts`、host-download 固件升级、`NT36523_memory_map`、1200x2000、手写笔）

## 为什么符号名是 `TOUCHSCREEN_NT36xxx_HOSTDL_SPI`

原厂 `.config`（`work/kernel_build/stock_config_from_image`）里是
`CONFIG_TOUCHSCREEN_NT36xxx_HOSTDL_SPI=y`；`build_kernel.sh` 的 config 收敛
**不允许比原厂多打开任何开关**，所以新符号会被关掉。符号名必须与原厂一致
（参考 MKNZ-OSS 的 `NT36xxx_HOSTDL_SPI/Kconfig`）。类型用 `bool` → 内建，不是模块。

## 相对首选驱动的改动（详见 CHANGES.diff）

1. `Kconfig` / `Makefile`：符号改名 `TOUCHSCREEN_NT36XXXSPI`(tristate) → `TOUCHSCREEN_NT36xxx_HOSTDL_SPI`(bool)，
   去掉 `depends on !TOUCHSCREEN_NT36XXX`，5 个 .o 直接 `obj-$(...)` 内建。
2. `nt36xxx.h`：固件名 `BOOT_UPDATE_FIRMWARE_NAME` → `NT36523_panda1036_0x01_20210728.bin`；
   新增 `NVT_MP_FW_UPDATE 0`（本机没有 MP 固件）；声明 `nvt_read_pid` / `nvt_set_glove_switch`。
3. `nt36xxx.c`：pen 支持同时认 `novatek,pen-support` 与 `novatek,wgp-stylus`；TP 硬件信息串改成 NT36523/panda1036；
   移植 `nvt_read_pid()`（MKNZ-OSS SPI 版）并在 `nvt_get_fw_info()` 末尾调用；新增 `nvt_set_glove_switch()` **空实现**（返回 -EOPNOTSUPP）。
4. `nt36xxx_mp_ctrlram.c`：MP criteria 门控从"只看 `novatek,mp-support-dt`"改成
   "`mp-support-dt` **或** 存在 `novatek-mp-criteria-*` 子节点"；`nvt_mp_parse_dt()` 在 compatible 找不到时
   按节点名前缀回退（本机子节点是 `novatek-mp-criteria-nvtpid@0`）；两处 "Download MP FW" 用 `NVT_MP_FW_UPDATE` 关掉。

## 已核对的环境事实

- oppo 树 `include/linux/platform_data/spi-mt65xx.h` 有 `struct mtk_chip_config`（`CONFIG_SPI_MT65XX=y`）；
  `CONFIG_MTK_SPI` 原厂**没有**，所以 `mt_spi.h` / `mt_chip_conf` 那条分支不参与编译。
- oppo 树有 `include/linux/hardware_info.h`（`HARDWARE_TP` / `HARDWARE_MAX_ITEM_LONGTH` / `hardwareinfo_set_prop`）。
- oppo 树 `include/drm/drm_panel.h` 有 `drm_panel_notifier_register/unregister`（`CONFIG_DRM_PANEL=y`）。
- oppo 树 `drivers/base/firmware_loader/main.c` 的 `fw_path[]` 含 `/vendor/firmware` → 裸文件名即可命中设备固件。
- `trim_id_table` 里有 `{.id = {0xFF,…,0x23,0x65,0x03}, .mask = {0,0,0,1,1,1}}` 的 NT36523 通配条目。

## CI

workflow `.github/workflows/kernel-build-push.yml`：触发分支加上 `kernel-touch-overlay`，
在 "Apply manual patches" 之后、"Build kernel" 之前执行 `apply_overlay.sh`；
构建成功后新增 "Touch overlay evidence" 步骤，把 `config` / `System.map` 里的 `nvt_*` 证据写进 `touch_syms.txt` 并随 Release 发布。

## 按逆向结果的二次校正（2026-12-20）

依据 `work/recon/re/REPORT.md`（原厂 vmlinux 逆向）校正了 3 处，使行为与原厂一致：

| 项 | 之前 | 现在 | 依据 |
|---|---|---|---|
| pen 设备 | `pen-support` **或** `wgp-stylus` 都算支持手写笔 | **只认** `novatek,pen-support`（本机没有 → 不建 pen、固定读 66 字节） | 原厂 DT 无 `pen-support`，上报固定 `0x42`=66 字节 |
| 坐标 | 直接上报原始坐标 | **180° 镜像**：`X = abs_x_max - raw_x`、`Y = abs_y_max - raw_y`（1200/2000） | 原厂硬编码镜像 |
| IRQ 名 | `NVT_SPI_NAME`（"NVT-ts"） | **`"NVT-int"`** | 原厂 `request_threaded_irq(..., "NVT-int", ts)` |

已核对无需改动的项：`INT_TRIGGER_TYPE=IRQ_TYPE_EDGE_RISING`（原厂 RISING）、
`TOUCH_FORCE_NUM=1000`（PRESSURE 0..1000）、`TOUCH_MAJOR 0..255`、`TOUCH_MAX_FINGER_NUM=10`、
`TOUCH_DEFAULT_MAX_WIDTH/HEIGHT=1200/2000`、`NVT_TOUCH_SUPPORT_HW_RST=0`（原厂不读 reset-gpio，避免与面板 pinctrl 复位冲突）、
`NVT_MP_FW_UPDATE=0`（本机无 MP 固件）、上报长度 `POINT_DATA_LEN(65)+1=66`。
