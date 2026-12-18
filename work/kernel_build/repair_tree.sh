#!/usr/bin/env bash
# repair_tree.sh —— 给"被厂商裁剪过"的 MTK 内核源码树补桩，让 kconfig / kbuild 能走通。
#
# 背景：oppo-source/android_kernel_oppo_mt6765 等公开树删掉了部分私有目录，但保留了
# block/Kconfig 里的 `source "block/foreground_io_opt/Kconfig"` 之类引用，
# 导致 `make olddefconfig` 直接报 `can't open file` 退出。
#
# 做法（全部只增不改，新增的都是**空文件**，并逐条记到 repair.txt）：
#   1) 扫描所有 Kconfig* 里的 `source "路径"`，路径不存在 → 建空文件（kconfig 允许空文件）。
#   2) 扫描所有 Makefile/Kbuild 里的 `obj-xxx += dir/` 与 `+= dir/file.o`，
#      目录里既没有 Makefile 也没有 Kbuild → 建空 Makefile（kbuild 允许空 Makefile）。
#   3) 跳过含 $ 变量的路径（无法静态解析），只记录不动手。
#
# 用法： SRC_DIR=/path/to/tree OUT_DIR=/path/to/out bash repair_tree.sh
set -uo pipefail

SRC_DIR="${SRC_DIR:?必须给 SRC_DIR}"
OUT_DIR="${OUT_DIR:-$SRC_DIR}"
REPORT="${OUT_DIR}/repair.txt"
mkdir -p "$OUT_DIR"
: > "$REPORT"

note() { echo "[repair] $*" | tee -a "$REPORT"; }

cd "$SRC_DIR" || { note "SRC_DIR 不存在: $SRC_DIR"; exit 2; }
note "tree=$SRC_DIR"

created_kconfig=0
created_makefile=0
skipped=0

# ---------- 1) Kconfig source 引用 ----------
while IFS= read -r line; do
  # line 形如: path/to/Kconfig:251:source "block/foreground_io_opt/Kconfig"
  target="${line#*source }"
  target="${target%\"}"; target="${target#\"}"
  target="$(printf "%s" "$target" | tr -d '[:space:]')"
  [ -n "$target" ] || continue
  case "$target" in
    *'$'*) skipped=$((skipped+1)); echo "SKIP(含变量) $target" >> "$REPORT"; continue ;;
  esac
  if [ ! -e "$target" ]; then
    mkdir -p "$(dirname "$target")"
    : > "$target"
    created_kconfig=$((created_kconfig+1))
    echo "STUB-KCONFIG $target" >> "$REPORT"
  fi
done < <(grep -rnoE '^[[:space:]]*(menu)?source[[:space:]]+"[^"]+"' \
           --include='Kconfig*' . 2>/dev/null \
         | sed -E 's|^\./||' )

# ---------- 2) Kbuild 目录引用 ----------
while IFS= read -r ent; do
  ent="${ent%/}"                       # 去掉结尾的 /
  case "$ent" in
    *.o) dir="$(dirname "$ent")" ;;
    *)   dir="$ent" ;;
  esac
  [ -n "$dir" ] && [ "$dir" != "." ] || continue
  case "$dir" in
    *'$'*) skipped=$((skipped+1)); echo "SKIP(含变量) $dir" >> "$REPORT"; continue ;;
  esac
  if [ ! -e "$dir/Makefile" ] && [ ! -e "$dir/Kbuild" ]; then
    if [ -d "$dir" ] || [ ! -e "$dir" ]; then
      mkdir -p "$dir"
      : > "$dir/Makefile"
      created_makefile=$((created_makefile+1))
      echo "STUB-MAKEFILE $dir/Makefile" >> "$REPORT"
    fi
  fi
done < <(grep -rhoE '^[[:space:]]*(obj|lib|hostprogs|hostprogs-y|hostprogs-m|clean-files|targets|dtb-y|dtbo-y)[[:space:]]*[-+:]?=.*' \
           --include='Makefile' --include='Kbuild' . 2>/dev/null \
         | grep -oE '[A-Za-z0-9_./+-]+(/[A-Za-z0-9_./+-]*)?/?' \
         | grep -E '(/$|\.o$)' | sort -u)

note "stub kconfig=$created_kconfig  stub makefile=$created_makefile  skipped=$skipped"
exit 0
