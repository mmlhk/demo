#!/usr/bin/env bash
# apply_overlay.sh —— 把 NT36523 SPI 触摸驱动 overlay 挂进 oppo 内核源码树。
#
# 用法： SRC_DIR=<内核源码树> bash apply_overlay.sh
#
# 做的事（幂等）：
#   1) drivers/input/touchscreen/nt36xxxspi/  ← 拷入 overlay 里的 10 个文件
#      （oppo 树没有 drivers/input/touchscreen/mediatek/，所以直接放在 touchscreen/ 下）
#   2) drivers/input/touchscreen/Kconfig  末尾追加 source "…/nt36xxxspi/Kconfig"
#   3) drivers/input/touchscreen/Makefile 末尾追加 obj-$(CONFIG_TOUCHSCREEN_NT36xxx_HOSTDL_SPI) += nt36xxxspi/
#
# Kconfig 符号名必须与原厂 .config 一致（CONFIG_TOUCHSCREEN_NT36xxx_HOSTDL_SPI=y），
# 否则 build_kernel.sh 的 config 收敛（不允许比原厂多开开关）会把它关掉。
set -euo pipefail

SRC_DIR="${SRC_DIR:?必须给 SRC_DIR（内核源码树根）}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TS_DIR="$SRC_DIR/drivers/input/touchscreen"
DST="$TS_DIR/nt36xxxspi"

[ -f "$TS_DIR/Kconfig" ] || { echo "[overlay] 找不到 $TS_DIR/Kconfig，源码树不对？" >&2; exit 2; }
[ -f "$TS_DIR/Makefile" ] || { echo "[overlay] 找不到 $TS_DIR/Makefile" >&2; exit 2; }

mkdir -p "$DST"
cp -f "$HERE"/nt36xxxspi/* "$DST"/
echo "[overlay] copied $(ls -1 "$DST" | wc -l) files -> $DST"

if grep -q 'drivers/input/touchscreen/nt36xxxspi/Kconfig' "$TS_DIR/Kconfig"; then
  echo "[overlay] Kconfig 已挂载，跳过"
else
  {
    echo ""
    echo "# K10 overlay: Novatek NT36523 SPI touch driver (host-download)"
    echo "source \"drivers/input/touchscreen/nt36xxxspi/Kconfig\""
  } >> "$TS_DIR/Kconfig"
  echo "[overlay] Kconfig 挂载完成"
fi

if grep -q 'nt36xxxspi/' "$TS_DIR/Makefile"; then
  echo "[overlay] Makefile 已挂载，跳过"
else
  {
    echo ""
    echo "# K10 overlay: Novatek NT36523 SPI touch driver (host-download)"
    echo "obj-\$(CONFIG_TOUCHSCREEN_NT36xxx_HOSTDL_SPI) += nt36xxxspi/"
  } >> "$TS_DIR/Makefile"
  echo "[overlay] Makefile 挂载完成"
fi

echo "[overlay] done"
