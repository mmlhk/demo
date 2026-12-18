#!/usr/bin/env bash
# fetch_donor.sh —— 用"捐赠树"里**真实存在**的文件，替换本树里因厂商裁剪而产生的空桩。
#
# 背景：oppo 公开树（4.19.127）把 kernel 放在仓库根并裁掉了 vendor/oplus、mm/multi_kswapd、
#   include/linux/uifirst 等私有目录；repair_tree.sh 只能建**空桩**，空头文件会让编译退化成
#   "implicit declaration of function 'xxx'"（符号级缺口）。
#   兄弟树 realme-mediatek-dev/android_kernel_realme_mt6765 @ android-11.0 保留了这些真实文件。
#
# 做法：
#   1) 从 repair.txt 收集所有被补桩的路径 + 悬空符号链接的**链接路径**（捐赠树通常在链接路径上有真目录）
#      + 一份人工补充的常见 oplus/MTK 私有路径清单；
#   2) 对捐赠树做 --filter=blob:none --sparse 浅克隆，只 checkout 这些路径（不拉全量 blob）；
#   3) 逐文件回填，**只覆盖本树里的桩**：本树路径是符号链接 / 不存在 / 空文件（size 0）时才覆盖；
#      本树已有的非空真实文件一律不动。
#
# 用法： SRC_DIR=... OUT_DIR=... [DONOR_URL=...] [DONOR_REF=...] bash fetch_donor.sh
set -uo pipefail

SRC_DIR="${SRC_DIR:?必须给 SRC_DIR}"
OUT_DIR="${OUT_DIR:-$SRC_DIR}"
DONOR_URL="${DONOR_URL:-https://github.com/realme-mediatek-dev/android_kernel_realme_mt6765.git}"
DONOR_REF="${DONOR_REF:-android-11.0}"
DONOR_DIR="${DONOR_DIR:-$OUT_DIR/donor}"
REPORT="${OUT_DIR}/donor.txt"

mkdir -p "$OUT_DIR"
note() { echo "[donor] $*" | tee -a "$REPORT"; }
[ -f "$REPORT" ] || : > "$REPORT"
note "src=$SRC_DIR donor=$DONOR_URL@$DONOR_REF"

[ -d "$SRC_DIR" ] || { note "SRC_DIR 不存在"; exit 2; }

# ---------- 1) 候选路径清单 ----------
CANDS="$OUT_DIR/donor_paths.txt"
{
  # repair.txt 里的桩路径与悬空链接路径
  if [ -f "$OUT_DIR/repair.txt" ]; then
    grep -oE '(STUB-KCONFIG|STUB-MAKEFILE|STUB-DIR|STUB-FILE|REPOINT) [^ ]+' "$OUT_DIR/repair.txt" | awk '{print $2}'
    grep -oE 'for dangling symlink [^ ]+' "$OUT_DIR/repair.txt" | awk '{print $4}'
    grep -oE 'REPOINT [^ ]+' "$OUT_DIR/repair.txt" | awk '{print $2}'
  fi
  # 人工补充：常见 oplus / MTK 私有路径（捐赠树里存在才会被 checkout）
  cat <<'EOS'
include/linux/uifirst
include/linux/list_sort.h
include/linux/multi_kswapd.h
include/linux/oppo_healthinfo
include/linux/oplus_kevent.h
mm/multi_freearea.c
mm/multi_freearea.h
mm/multi_kswapd
mm/task_mem
mm/malloc_track
mm/oppo_healthinfo
fs/proc/task_cpustats
fs/proc/resmap_account.h
mm/vm_anti_fragment1.c
drivers/soc/oplus
drivers/soc/oplus/system/oppo_phoenix
drivers/power/oplus
drivers/base/power/owakelock
drivers/input/oppo_fp_drivers
drivers/input/oppo_secure_common
drivers/input/touchscreen/oppo_touchscreen
drivers/misc/mediatek/sensors-1.0/oppo_virtual_sensor
drivers/misc/mediatek/sensors-1.0/oppo_sensor_devinfo
drivers/misc/sim_detect.c
drivers/scsi/oufs
drivers/target/iscsi/cxgbit
arch/arm64/kernel/rootguard
block/foreground_io_opt
sound/soc/codecs/audio
EOS
} | sed 's|^\./||; s|/$||' | grep -vE '^\s*$|^\.$|^\.\.' | sort -u > "$CANDS"
note "候选路径 $(wc -l < "$CANDS") 条"

# ---------- 2) 稀疏克隆捐赠树 ----------
if [ ! -d "$DONOR_DIR/.git" ]; then
  note "稀疏浅克隆捐赠树（只取树对象，不取 blob）"
  if ! git clone --depth=1 --filter=blob:none --sparse -b "$DONOR_REF" "$DONOR_URL" "$DONOR_DIR" >>"$REPORT" 2>&1; then
    note "!! 捐赠树克隆失败"; exit 3
  fi
fi

# 只保留捐赠树里真实存在的路径（ls-tree 不需要 blob）
git -C "$DONOR_DIR" ls-tree -r --name-only HEAD > "$OUT_DIR/donor_all_files.txt" 2>>"$REPORT" || {
  note "!! ls-tree 失败"; exit 3; }

# 生成 sparse 模式（--no-cone，逐路径精确匹配）
: > "$OUT_DIR/donor_sparse.txt"
while IFS= read -r p; do
  [ -n "$p" ] || continue
  if grep -qxF "$p" "$OUT_DIR/donor_all_files.txt" \
     || grep -qF "$p/" "$OUT_DIR/donor_all_files.txt"; then
    printf '/%s\n' "$p" >> "$OUT_DIR/donor_sparse.txt"
  fi
done < "$CANDS"
note "捐赠树中命中 $(wc -l < "$OUT_DIR/donor_sparse.txt") 条路径"

if [ ! -s "$OUT_DIR/donor_sparse.txt" ]; then
  note "没有可回填的路径，跳过"; exit 0
fi

if ! git -C "$DONOR_DIR" sparse-checkout set --no-cone --stdin < "$OUT_DIR/donor_sparse.txt" >>"$REPORT" 2>&1; then
  note "!! sparse-checkout 失败"; exit 3
fi
if ! git -C "$DONOR_DIR" checkout -f HEAD >>"$REPORT" 2>&1; then
  note "!! checkout 失败（blob 拉取）"; exit 3
fi

# ---------- 3) 回填：只覆盖本树里的桩 ----------
copied=0; skipped=0
while IFS= read -r f; do
  rel="${f#./}"
  [ -n "$rel" ] || continue
  ours="$SRC_DIR/$rel"
  if [ -L "$ours" ] || [ ! -e "$ours" ] || { [ -f "$ours" ] && [ ! -s "$ours" ]; }; then
    if mkdir -p "$(dirname "$ours")" 2>>"$REPORT"; then
      rm -rf "$ours" 2>>"$REPORT"
      if cp -a "$DONOR_DIR/$rel" "$ours" 2>>"$REPORT"; then
        copied=$((copied+1))
        echo "DONOR-COPY $rel" >> "$REPORT"
      else
        echo "COPY-FAIL $rel" >> "$REPORT"
      fi
    fi
  else
    skipped=$((skipped+1))
  fi
done < <(cd "$DONOR_DIR" && find . -type f -not -path './.git/*' | sort)

note "回填 $copied 个文件；本树已有真实文件未动 $skipped 个"
exit 0
