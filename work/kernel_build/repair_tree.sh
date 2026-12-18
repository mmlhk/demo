#!/usr/bin/env bash
# repair_tree.sh —— 给"被厂商裁剪过"的 MTK 内核源码树补桩，让 kconfig / kbuild 能走通。
#
# 背景：oppo-source/android_kernel_oppo_mt6765 等公开树删掉了部分私有目录，但保留了
# block/Kconfig 里的 `source block/foreground_io_opt/Kconfig`（注意：**不带引号**）之类引用，
# 导致 `make olddefconfig` 直接报 `can't open file` 退出。
#
# 做法（只增不改，新增的都是**空文件**，逐条记到 repair.txt）：
#   1) Kconfig：扫描所有 Kconfig* 的 `source <路径>`（带引号 / 不带引号都支持）。
#      路径按 **srctree 相对**解析（kconfig 的 source 就是相对 srctree）；不存在 → 建空文件。
#   2) Kbuild：逐个 Makefile/Kbuild 解析 `obj-… += xxx/`、`+= xxx/yyy.o`，
#      **相对该 Makefile 所在目录**解析（不是 srctree！），目标目录既无 Makefile 也无 Kbuild → 建空 Makefile。
#   3) 含 $ 变量、含 .. 的路径无法静态解析，只记录不动手。
#
# 注意：本脚本只是"预补桩"；真正的兜底是 build_kernel.sh 里的
#       kconfig_with_repair / build_with_repair（按 make 的报错**精确**补桩后重试）。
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

# ---------- 1) Kconfig source 引用（相对 srctree） ----------
while IFS= read -r raw; do
  # raw = 一条 `source ...` 行（已去掉行首空白）
  rest="${raw#source}"
  rest="${rest#menu}"
  while [[ "$rest" == [[:space:]]* ]]; do rest="${rest:1}"; done
  [ -n "$rest" ] || continue
  if [[ "$rest" == \"* ]]; then
    target="${rest#\"}"; target="${target%%\"*}"
  else
    target="${rest%%[[:space:]]*}"; target="${target%%#*}"
  fi
  [ -n "$target" ] || continue
  case "$target" in
    *'$'*|*'{'*|*'}'*|*'..'*)
      skipped=$((skipped+1)); echo "SKIP $target" >> "$REPORT"; continue ;;
  esac
  if [ ! -e "$target" ]; then
    mkdir -p "$(dirname "$target")"
    : > "$target"
    created_kconfig=$((created_kconfig+1))
    echo "STUB-KCONFIG $target" >> "$REPORT"
  fi
done < <(grep -rhE '^[[:space:]]*(menu)?source[[:space:]]+' --include='Kconfig*' . 2>/dev/null | sed 's/^[[:space:]]*//' | sort -u)

# ---------- 2) Kbuild 目录引用（相对各 Makefile 自身目录） ----------
while IFS= read -r mf; do
  mdir="$(dirname "${mf#./}")"
  while IFS= read -r tok; do
    [ -n "$tok" ] || continue
    case "$tok" in
      *'$'*|*'..'*|/*) skipped=$((skipped+1)); echo "SKIP($mf) $tok" >> "$REPORT"; continue ;;
    esac
    case "$tok" in
      *.o) d="$(dirname "$tok")" ;;
      */)  d="${tok%/}" ;;
      *)   continue ;;
    esac
    [ -n "$d" ] && [ "$d" != "." ] || continue
    if [ "$mdir" = "." ]; then tgt="$d"; else tgt="$mdir/$d"; fi
    tgt="$(printf '%s' "$tgt" | sed 's|/\./|/|g; s|//|/|g; s|^\./||')"
    if [ ! -e "$tgt/Makefile" ] && [ ! -e "$tgt/Kbuild" ]; then
      mkdir -p "$tgt"
      : > "$tgt/Makefile"
      created_makefile=$((created_makefile+1))
      echo "STUB-MAKEFILE $tgt/Makefile   (from $mf)" >> "$REPORT"
    fi
  done < <(grep -hE '^[[:space:]]*(obj|lib|hostprogs|hostprogs-y|hostprogs-m|targets|dtb-y|dtbo-y)[^=]*[-+:]?=' "$mf" 2>/dev/null \
           | sed 's/#.*$//' | tr ' \t' '\n\n' | grep -E '(/$|\.o$)' | sort -u)
done < <(find . \( -name Makefile -o -name Kbuild \) -type f 2>/dev/null | sort)

note "stub kconfig=$created_kconfig  stub makefile=$created_makefile  skipped=$skipped"
exit 0
