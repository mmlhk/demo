#!/usr/bin/env bash
# build_kernel.sh — K10 / MT6765 (k62v1_64_bsp, Linux 4.19.127 aarch64) 内核编译
#
# 参数化：源码仓库 / 分支 / defconfig / 交叉工具链 / config 基线 / 输出目录。
# 优先 Android clang 11（r383902，与原厂编译器完全一致）；GCC 路径自带
# GCC10+ / GCC13 兼容补丁（dtc yylloc -fcommon、裸 inline → static inline）。
#
# 硬性约定（前序会话教训）：
#   * 全程 set -euo pipefail；日志用 `cmd 2>&1 | tee -a` 且 pipefail 保证退出码不被 tee 吞掉
#   * 不 push 任何远端、不碰设备、不动工作区其它目录
#   * 产物：out/{Image,kernel.bin,config,build.log,summary.txt,verify.txt}
#
# 用法：
#   SRC_URL=https://github.com/<org>/<mt6765-kernel>.git SRC_REF=main \
#   DEFCONFIG=k62v1_64_bsp_defconfig TOOLCHAIN=clang11 ./build_kernel.sh
#
#   CONFIG_BASE=stock  → 以从原厂 Image 里抠出来的 stock_config_from_image 为基线
#                        （强烈推荐：只改 SELinux 几项，vendor 模块 CRC/vermagic 风险最小）
#   CONFIG_BASE=defconfig（默认）→ make $DEFCONFIG 之后再 merge fragment

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ------------------------------- 参数 ---------------------------------------
SRC_URL="${SRC_URL:-}"
SRC_REF="${SRC_REF:-master}"
SRC_DIR="${SRC_DIR:-$SCRIPT_DIR/src}"
DEFCONFIG="${DEFCONFIG:-}"
CONFIG_BASE="${CONFIG_BASE:-defconfig}"          # defconfig | stock
STOCK_CONFIG="${STOCK_CONFIG:-$SCRIPT_DIR/stock_config_from_image}"
FRAGMENT="${FRAGMENT:-$SCRIPT_DIR/selinux_permissive.fragment}"
TOOLCHAIN="${TOOLCHAIN:-clang11}"                # clang11 | gcc
CLANG_URL="${CLANG_URL:-https://android.googlesource.com/platform/prebuilts/clang/host/linux-x86}"
CLANG_REF="${CLANG_REF:-android-11.0.0_r1}"
CLANG_SUBDIR="${CLANG_SUBDIR:-clang-r383902}"
CLANG_DIR="${CLANG_DIR:-$SCRIPT_DIR/toolchain/clang}"
CLANG_ARCHIVE_URL="${CLANG_ARCHIVE_URL:-}"        # 默认按 CLANG_URL/REF/SUBDIR 拼 Gitiles 归档
CROSS_COMPILE="${CROSS_COMPILE:-aarch64-linux-gnu-}"
JOBS="${JOBS:-$(nproc 2>/dev/null || echo 2)}"
OUT_DIR="${OUT_DIR:-$SCRIPT_DIR/out}"
OBJ_DIR="${OBJ_DIR:-$OUT_DIR/obj}"
TARGETS="${TARGETS:-Image vmlinux}"
SKIP_FETCH="${SKIP_FETCH:-0}"
GCC_INLINE_FIX="${GCC_INLINE_FIX:-1}"            # 1 | dry | 0（仅 GCC 路径）
DTC_FCOMMON="${DTC_FCOMMON:-auto}"               # auto | 1 | 0
ALLOW_TOOLCHAIN_FALLBACK="${ALLOW_TOOLCHAIN_FALLBACK:-0}"
VERIFY_STRICT="${VERIFY_STRICT:-1}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
    --*)
      key="${1#--}"; key="$(echo "$key" | tr 'a-z-' 'A-Z_')"
      [[ $# -ge 2 ]] || { echo "missing value for $1" >&2; exit 2; }
      export "$key=$2"; shift 2 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

# 全部转成绝对路径（后面用 make -C $SRC_DIR O=$OBJ_DIR，相对路径会错位）
mkdir -p "$OUT_DIR"; OUT_DIR="$(cd "$OUT_DIR" && pwd)"
mkdir -p "$OBJ_DIR"; OBJ_DIR="$(cd "$OBJ_DIR" && pwd)"
mkdir -p "$(dirname "$SRC_DIR")"
SRC_DIR="$(cd "$(dirname "$SRC_DIR")" && pwd)/$(basename "$SRC_DIR")"
LOG="$OUT_DIR/build.log"
: > "$LOG"

# 硬约束：只允许写 work/kernel_build/（本脚本所在目录）及其子目录。
# 防止有人在本工作区根直接跑脚本，把 build.log 写进 TWRP 产物的 out/ 里。
guard_writable() {
  local p="$1" label="$2" bad b
  for bad in "$SCRIPT_DIR/../../out" "$SCRIPT_DIR/../../tools" \
             "$SCRIPT_DIR/../../dump" "$SCRIPT_DIR/../../base" \
             "$SCRIPT_DIR/../../report" "$SCRIPT_DIR/../stock" \
             "$SCRIPT_DIR/../ci_prebuilt" "$SCRIPT_DIR/../ref"; do
    b="$(cd "$bad" 2>/dev/null && pwd || echo "$bad")"
    if [[ "$p" == "$b" ]]; then
      echo "[FATAL] $label=$p 指向受保护目录（只允许写 $SCRIPT_DIR 下）" >&2
      exit 2
    fi
  done
}
guard_writable "$OUT_DIR" OUT_DIR
guard_writable "$SRC_DIR" SRC_DIR
guard_writable "$CLANG_DIR" CLANG_DIR

# run：日志 + 保留退出码（pipefail 已开，tee 不会吞失败）
run() {
  echo "+ $*" | tee -a "$LOG"
  "$@" 2>&1 | tee -a "$LOG"
}
note() { echo "[note] $*" | tee -a "$LOG"; }

note "=== build_kernel.sh start $(date -u +%FT%TZ) ==="
note "host: $(uname -srm)  jobs=$JOBS  toolchain=$TOOLCHAIN  config_base=$CONFIG_BASE"
note "src=$SRC_URL@$SRC_REF dir=$SRC_DIR"
note "out=$OUT_DIR obj=$OBJ_DIR targets=$TARGETS"
df -h . | tail -1 | tee -a "$LOG" || true
free -m | head -2 | tee -a "$LOG" || true

# ------------------------------ 1. 源码 --------------------------------------
if [[ "$SKIP_FETCH" != "1" ]]; then
  [[ -n "$SRC_URL" ]] || { echo "SRC_URL 未设置（或用 SKIP_FETCH=1 跳过拉取）" >&2; exit 2; }
  if [[ -d "$SRC_DIR/.git" ]]; then
    note "源码已存在，fetch $SRC_REF"
    run git -C "$SRC_DIR" fetch --depth=1 origin "$SRC_REF"
    run git -C "$SRC_DIR" checkout -f FETCH_HEAD
  else
    note "浅克隆 $SRC_URL ($SRC_REF) —— depth=1，不拉历史"
    run git clone --depth=1 --single-branch -b "$SRC_REF" "$SRC_URL" "$SRC_DIR"
  fi
else
  note "SKIP_FETCH=1，使用已有源码 $SRC_DIR"
fi
[[ -f "$SRC_DIR/Makefile" ]] || { echo "$SRC_DIR 不像内核源码树" >&2; exit 2; }
# 去掉 .git：scripts/setlocalversion 在"是 git 仓库且 LOCALVERSION 为空、LOCALVERSION_AUTO=n"时
# 会给版本号追加 "+"（我们编出来是 4.19.127+，原厂是 4.19.127）。
# vermagic 必须逐字一致，否则 /vendor/lib/modules 里的树外模块全部 ENOEXEC。
if [[ -d "$SRC_DIR/.git" ]]; then
  if mv "$SRC_DIR/.git" "$SRC_DIR/.git.disabled" 2>>"$LOG"; then
    note "已把 .git 移走（避免 UTS 变成 4.19.127+）"
  else
    note "!! 无法移走 .git，UTS 可能带 + 后缀"
  fi
fi
KVER="$(sed -n 's/^VERSION *= *//p;s/^PATCHLEVEL *= *//p;s/^SUBLEVEL *= *//p' "$SRC_DIR/Makefile" | head -3 | tr '\n' '.' | sed 's/\.$//')"
note "源码树版本: $KVER"

# ------------------------------ 2. 工具链 ------------------------------------
MAKE_ARGS=()
CLANG_BIN=""
setup_clang() {
  local bin="$CLANG_DIR/bin/clang"
  if [[ ! -x "$bin" && -x "$CLANG_DIR/$CLANG_SUBDIR/bin/clang" ]]; then
    CLANG_DIR="$CLANG_DIR/$CLANG_SUBDIR"; bin="$CLANG_DIR/bin/clang"
  fi
  if [[ -x "$bin" ]]; then note "clang 已就绪: $bin"; return 0; fi

  local archive="$CLANG_ARCHIVE_URL"
  [[ -n "$archive" ]] || archive="${CLANG_URL}/+archive/refs/heads/${CLANG_REF}/${CLANG_SUBDIR}.tar.gz"
  note "尝试 Gitiles 目录归档（最小体积，无需 git）: $archive"
  mkdir -p "$CLANG_DIR"
  if curl -fL --retry 3 --retry-delay 5 -o "$CLANG_DIR/clang.tar.gz" "$archive" 2>&1 | tee -a "$LOG"; then
    run tar -xzf "$CLANG_DIR/clang.tar.gz" -C "$CLANG_DIR"
    rm -f "$CLANG_DIR/clang.tar.gz"
  else
    note "归档下载失败，改用稀疏浅克隆"
    rm -rf "$CLANG_DIR"
    run git clone --depth=1 --filter=blob:none --sparse -b "$CLANG_REF" "$CLANG_URL" "$CLANG_DIR"
    run git -C "$CLANG_DIR" sparse-checkout set "$CLANG_SUBDIR"
  fi
  if [[ ! -x "$CLANG_DIR/bin/clang" && -x "$CLANG_DIR/$CLANG_SUBDIR/bin/clang" ]]; then
    CLANG_DIR="$CLANG_DIR/$CLANG_SUBDIR"
  fi
  [[ -x "$CLANG_DIR/bin/clang" ]]
}

case "$TOOLCHAIN" in
  clang11)
    if ! setup_clang; then
      if [[ "$ALLOW_TOOLCHAIN_FALLBACK" == "1" ]]; then
        note "!! clang 11 获取失败，按 ALLOW_TOOLCHAIN_FALLBACK=1 退回 GCC"
        TOOLCHAIN=gcc
      else
        echo "clang 11 获取失败（可设 ALLOW_TOOLCHAIN_FALLBACK=1 退回 GCC）" >&2
        exit 3
      fi
    fi
    ;;
  gcc) : ;;
  *) echo "TOOLCHAIN 只能是 clang11 / gcc" >&2; exit 2 ;;
esac

if [[ "$TOOLCHAIN" == "clang11" ]]; then
  CLANG_BIN="$CLANG_DIR/bin"
  export PATH="$CLANG_BIN:$PATH"
  ver="$("$CLANG_BIN/clang" --version 2>&1 | head -1 || true)"
  note "clang: $ver"
  [[ "$ver" == *"11.0.1"* ]] || note "!! 期望 clang 11.0.1 (r383902)，实际：$ver"
  MAKE_ARGS=(ARCH=arm64 CC=clang CLANG_TRIPLE=aarch64-linux-gnu-
             CROSS_COMPILE="$CROSS_COMPILE"
             LD=ld.lld NM=llvm-nm OBJCOPY=llvm-objcopy OBJDUMP=llvm-objdump
             STRIP=llvm-strip READELF=llvm-readelf AR=llvm-ar)
else
  command -v "${CROSS_COMPILE}gcc" >/dev/null 2>&1 || {
    echo "找不到 ${CROSS_COMPILE}gcc（apt install gcc-aarch64-linux-gnu binutils-aarch64-linux-gnu）" >&2
    exit 3; }
  note "gcc: $("${CROSS_COMPILE}gcc" --version | head -1)"
  MAKE_ARGS=(ARCH=arm64 CROSS_COMPILE="$CROSS_COMPILE")
fi

# --------------------- 3. GCC10+/13 兼容补丁 --------------------------------
# (a) dtc 的 yylloc 多重定义：4.19 的 scripts/dtc/Makefile 用
#     `HOST_EXTRACFLAGS := -I$(src)/libfdt`（makefile 赋值），命令行直接传
#     HOSTCFLAGS/HOST_EXTRACFLAGS 会覆盖掉 -I$(src)/libfdt 而炸掉 dtc。
#     正确做法是在该 Makefile 里追加一行（只影响 dtc 的 host 目标）。
apply_dtc_fcommon() {
  local mf="$SRC_DIR/scripts/dtc/Makefile"
  [[ -f "$mf" ]] || { note "没有 scripts/dtc/Makefile，跳过 dtc 补丁"; return 0; }
  if grep -q 'HOST_EXTRACFLAGS += -fcommon' "$mf"; then
    note "dtc -fcommon 补丁已存在"; return 0
  fi
  printf '\n# build_kernel.sh: GCC10+ 默认 -fno-common，dtc 的 yylloc 会多重定义\nHOST_EXTRACFLAGS += -fcommon\n' >> "$mf"
  note "已给 $mf 追加 HOST_EXTRACFLAGS += -fcommon"
}
host_gcc_major="$(gcc -dumpfullversion -dumpversion 2>/dev/null | cut -d. -f1 || echo 0)"
note "host gcc major=$host_gcc_major"
if [[ "$DTC_FCOMMON" == "1" ]] || { [[ "$DTC_FCOMMON" == "auto" ]] && [[ "${host_gcc_major:-0}" -ge 10 ]]; }; then
  apply_dtc_fcommon
else
  note "跳过 dtc -fcommon 补丁（DTC_FCOMMON=$DTC_FCOMMON, host gcc=$host_gcc_major）"
fi

# (b) 裸 `inline` → `static inline`（GCC13 对 4.19 头文件里非 static 的 inline
#     函数定义/声明会报错）。只在 GCC 路径执行；改动清单写到 gcc_inline_fix.txt。
fix_gcc_inline() {
  local mode="$1"
  [[ "$mode" == "0" ]] && { note "GCC_INLINE_FIX=0，跳过 inline 补丁"; return 0; }
  local report="$OUT_DIR/gcc_inline_fix.txt"
  python3 - "$SRC_DIR" "$mode" "$report" <<'PY' 2>&1 | tee -a "$LOG"
import os, re, sys
tree, mode, report = sys.argv[1], sys.argv[2], sys.argv[3]
skip = {'tools', 'scripts', 'Documentation', 'out', '.git', 'firmware',
        'prebuilts', 'vendor'}
pat = re.compile(r'^([ \t]*)inline[ \t]+')
hits, files = [], set()
for root, dirs, fnames in os.walk(tree):
    dirs[:] = [d for d in dirs if d not in skip]
    for fn in fnames:
        if not fn.endswith(('.h', '.c')):
            continue
        p = os.path.join(root, fn)
        try:
            with open(p, encoding='utf-8', errors='surrogateescape') as f:
                lines = f.read().split('\n')
        except OSError:
            continue
        dirty = False
        for i, line in enumerate(lines):
            s = line.lstrip()
            if not pat.match(line):
                continue
            if s.startswith('*') or s.startswith('//') or s.startswith('#'):
                continue
            hits.append('%s:%d: %s' % (os.path.relpath(p, tree), i + 1, s[:110]))
            if mode == '1':
                lines[i] = pat.sub(r'\1static inline ', line, count=1)
                dirty = True
        if dirty:
            with open(p, 'w', encoding='utf-8', errors='surrogateescape') as f:
                f.write('\n'.join(lines))
            files.add(os.path.relpath(p, tree))
with open(report, 'w') as f:
    f.write('# mode=%s 命中 %d 行，涉及 %d 个文件\n' % (mode, len(hits), len(files)))
    f.write('\n'.join(hits) + '\n')
print('[inline-fix] mode=%s hits=%d files=%d report=%s' % (mode, len(hits), len(files), report))
for h in hits[:15]:
    print('   ' + h)
PY
}
if [[ "$TOOLCHAIN" == "gcc" ]]; then
  fix_gcc_inline "$GCC_INLINE_FIX"
else
  note "clang 路径不需要 inline 补丁（跳过）"
fi


# ---- 裁剪树自愈：按 make 的报错**精确**补空桩后重试（预补桩漏掉的情况兜底） ----
MISSING_KCONFIG=""
MISSING_TARGETS=""
MISSING_HEADERS=""
UNDECL_RECORDS=""
UNDEF_SYMS=""
DUP_SYMS=""
STOCK_SYMBOLS="${STOCK_SYMBOLS:-$SCRIPT_DIR/stock_symbols.txt}"

# ---- 捐赠树：公开树被裁掉的 vendor/oplus 私有件，从同 SoC 的兄弟树拉真实文件 ----
# 实测：realme-mediatek-dev/android_kernel_realme_mt6765@android-11.0 有
#   include/linux/uifirst/uifirst_sched_mutex.h
#   drivers/soc/oplus/system/oppo_phoenix/oppo_phoenix.h
# 而 oppo 树（4.19.127）在任何分支上都没有这两类文件。
DONOR_REPOS="${DONOR_REPOS:-realme-mediatek-dev/android_kernel_realme_mt6765@android-11.0,oppo-source/android_kernel_oppo_mt6765@oppo/mt6765_s_12.1.1}"

# donor_fetch <相对路径>：成功则写入 $SRC_DIR/<命中路径> 并 echo "<命中路径> <- <url>"
donor_fetch() {
  local rel="$1" spec repo ref cand url tmp
  local -a specs
  tmp="$(mktemp)"
  IFS=',' read -ra specs <<< "$DONOR_REPOS"
  for spec in "${specs[@]}"; do
    [[ -n "$spec" ]] || continue
    repo="${spec%@*}"; ref="${spec#*@}"
    for cand in "$rel" "include/$rel"; do
      url="https://raw.githubusercontent.com/$repo/$ref/$cand"
      if curl -fsSL --retry 2 -m 30 -o "$tmp" "$url" 2>/dev/null && [[ -s "$tmp" ]]; then
        if ! mkdir -p "$SRC_DIR/$(dirname "$cand")" 2>>"$LOG"; then rm -f "$tmp"; return 1; fi
        if ! cp "$tmp" "$SRC_DIR/$cand" 2>>"$LOG"; then rm -f "$tmp"; return 1; fi
        rm -f "$tmp"
        echo "$cand <- $url"
        return 0
      fi
    done
  done
  rm -f "$tmp"
  return 1
}

_kconfig_once() {   # $@ = make 目标
  local tmp; tmp="$(mktemp)"
  echo "+ make -C $SRC_DIR O=$OBJ_DIR ${MAKE_ARGS[*]} $*" | tee -a "$LOG"
  if make -C "$SRC_DIR" O="$OBJ_DIR" "${MAKE_ARGS[@]}" "$@" >"$tmp" 2>&1; then
    cat "$tmp" | tee -a "$LOG"; rm -f "$tmp"; return 0
  fi
  cat "$tmp" | tee -a "$LOG"
  MISSING_KCONFIG="$(grep -oE "can.t open file \"[^\"]+\"" "$tmp" | sed -E "s/.*\"(.*)\"/\1/" | sort -u || true)"
  rm -f "$tmp"
  return 1
}

kconfig_with_repair() {
  local tries=0 f fixed
  while :; do
    if _kconfig_once "$@"; then return 0; fi
    if [[ -z "$MISSING_KCONFIG" ]]; then
      echo "[FATAL] kconfig 失败且没有可自动修复的缺失文件（见 build.log 尾部）" | tee -a "$LOG" >&2
      return 1
    fi
    tries=$((tries+1))
    if [[ "$tries" -gt 40 ]]; then
      echo "[FATAL] kconfig 补桩超过 40 轮" | tee -a "$LOG" >&2; return 1
    fi
    REPAIR_APPEND=1 REPAIR_REASON="kconfig retry #$tries" SRC_DIR="$SRC_DIR" OUT_DIR="$OUT_DIR" \
      bash "$SCRIPT_DIR/repair_tree.sh" >>"$LOG" 2>&1 || true
    fixed=0
    while IFS= read -r f; do
      [[ -n "$f" ]] || continue
      case "$f" in *'$'*) echo "[repair] SKIP(含变量) $f" | tee -a "$LOG"; continue ;; esac
      if [[ -e "$SRC_DIR/$f" ]]; then
        echo "[repair] 文件已存在仍报错，需人工处理: $f" | tee -a "$LOG"; continue
      fi
      if ! mkdir -p "$SRC_DIR/$(dirname "$f")" 2>>"$LOG"; then
        echo "[repair] MKDIR-FAIL $(dirname "$f")（路径上有非目录/悬空链接）" | tee -a "$LOG"; continue
      fi
      : > "$SRC_DIR/$f" 2>>"$LOG" || { echo "[repair] CREATE-FAIL $f" | tee -a "$LOG"; continue; }
      fixed=$((fixed+1))
      echo "[repair] STUB-KCONFIG $f" | tee -a "$LOG"
    done <<< "$MISSING_KCONFIG"
    if [[ "$fixed" -eq 0 ]]; then
      echo "[FATAL] kconfig 缺失项无法自动补桩" | tee -a "$LOG" >&2; return 1
    fi
  done
}

cleanup_bogus_dirs() {
  # 早期补桩 bug 会造出"名字叫 Makefile/Kbuild 的目录"，让 make 报 "Is a directory. Stop."
  local d
  while IFS= read -r d; do
    [ -n "$d" ] || continue
    if rm -rf "$d" 2>>"$LOG"; then
      echo "[repair] REMOVE-BOGUS-DIR ${d#"$SRC_DIR"/}" | tee -a "$LOG"
    fi
  done < <(find "$SRC_DIR" -type d \( -name Makefile -o -name Kbuild \) -prune -print 2>/dev/null)
}

_build_once() {
  local tmp; tmp="$(mktemp)"
  echo "+ make -C $SRC_DIR -j$JOBS O=$OBJ_DIR ${MAKE_ARGS[*]} $TARGETS" | tee -a "$LOG"
  # shellcheck disable=SC2086
  if make -C "$SRC_DIR" -j"$JOBS" O="$OBJ_DIR" "${MAKE_ARGS[@]}" $TARGETS >"$tmp" 2>&1; then
    cat "$tmp" | tee -a "$LOG"; rm -f "$tmp"; return 0
  fi
  cat "$tmp" | tee -a "$LOG"
  MISSING_TARGETS="$(grep -oE "No rule to make target '[^']+'" "$tmp" | sed -E "s/.*'(.*)'/\1/" | sort -u || true)"
  UNDECL_RECORDS="$(grep -oE "^[^ :]+\.(c|h|S):[0-9]+:[0-9]+: error: (implicit declaration of function|use of undeclared identifier) '[^']+'" "$tmp" | sort -u || true)"
  UNDEF_SYMS="$(grep -oE "undefined symbol: [A-Za-z_][A-Za-z0-9_]*" "$tmp" | sed 's/undefined symbol: //' | sort -u || true)"
  DUP_SYMS="$(grep -oE "duplicate symbol: [A-Za-z_][A-Za-z0-9_]*" "$tmp" | sed 's/duplicate symbol: //' | sort -u || true)"
  MISSING_HEADERS="$(grep -oE "fatal error: '[^']+' file not found|fatal error: [^ :]+: No such file or directory" "$tmp" \
    | sed -E "s/fatal error: '([^']+)' file not found/\1/; s/fatal error: ([^ :]+): No such file or directory/\1/" \
    | sort -u || true)"
  rm -f "$tmp"
  return 1
}

build_with_repair() {
  local tries=0 f d fixed h clean base ext got rec file line rest sym rel
  while :; do
    cleanup_bogus_dirs
    if _build_once; then return 0; fi
    if [[ -z "$MISSING_TARGETS" && -z "$MISSING_HEADERS" && -z "$UNDECL_RECORDS" && -z "$UNDEF_SYMS" && -z "$DUP_SYMS" ]]; then
      echo "[FATAL] 编译失败且没有可自动修复的缺失目标/头文件/未声明符号/未定义符号（见 build.log 尾部）" | tee -a "$LOG" >&2
      return 1
    fi
    tries=$((tries+1))
    if [[ "$tries" -gt 60 ]]; then
      echo "[FATAL] kbuild 补桩超过 60 轮" | tee -a "$LOG" >&2; return 1
    fi
    REPAIR_APPEND=1 REPAIR_REASON="kbuild retry #$tries" SRC_DIR="$SRC_DIR" OUT_DIR="$OUT_DIR" \
      bash "$SCRIPT_DIR/repair_tree.sh" >>"$LOG" 2>&1 || true
    fixed=0
    # ---- 缺失目标：先拉捐赠树真实源文件/Makefile，拉不到才建空桩 ----
    while IFS= read -r f; do
      [[ -n "$f" ]] || continue
      case "$f" in
        "$SRC_DIR"/*) f="${f#"$SRC_DIR"/}" ;;
        "$OBJ_DIR"/*) f="${f#"$OBJ_DIR"/}" ;;
        /*) echo "[repair] SKIP(树外绝对路径) $f" | tee -a "$LOG"; continue ;;
      esac
      f="${f#./}"
      f="$(python3 -c 'import os,sys; print(os.path.normpath(sys.argv[1]))' "$f" 2>/dev/null || printf '%s' "$f")"
      case "$f" in *'$'*|/*|..*|*..*) echo "[repair] SKIP $f" | tee -a "$LOG"; continue ;; esac
      case "$f" in
        *.o) d="$(dirname "$f")"; base="${f%.o}" ;;
        *)   d="${f%/}"; base="" ;;
      esac
      # 目标本身就是 Makefile / Kbuild 文件（make 报 "No rule to make target '<dir>/Makefile'"）
      # —— 必须建成**文件**；早期版本当成目录处理，造出了 "…/Makefile/Makefile"，
      #    结果 make 报 "<dir>/Makefile: Is a directory. Stop."
      case "$(basename "$f")" in
        Makefile|Kbuild)
          tf="$SRC_DIR/${f%/}"
          if [[ -d "$tf" ]]; then
            rm -rf "$tf" 2>>"$LOG" && echo "[repair] REMOVE-BOGUS-DIR ${f%/}" | tee -a "$LOG"
          fi
          if [[ ! -f "$tf" ]]; then
            if got="$(donor_fetch "${f%/}")"; then
              echo "[repair] DONOR-MAKEFILE $got" | tee -a "$LOG"
              fixed=$((fixed+1))
            elif mkdir -p "$(dirname "$tf")" 2>>"$LOG" && : > "$tf" 2>>"$LOG"; then
              echo "[repair] STUB-MAKEFILE-FILE ${f%/}" | tee -a "$LOG"
              fixed=$((fixed+1))
            else
              echo "[repair] CREATE-FAIL ${f%/}" | tee -a "$LOG"
            fi
          fi
          continue ;;
      esac
      [[ -n "$d" && "$d" != "." ]] || continue
      got=""
      if [[ -n "$base" ]]; then
        for ext in c S; do
          [[ -e "$SRC_DIR/$base.$ext" ]] && continue
          if got="$(donor_fetch "$base.$ext")"; then
            echo "[repair] DONOR-SRC $got" | tee -a "$LOG"
            fixed=$((fixed+1))
            break
          fi
        done
      fi
      if [[ ! -e "$SRC_DIR/$d/Makefile" && ! -e "$SRC_DIR/$d/Kbuild" ]]; then
        if got="$(donor_fetch "$d/Makefile")"; then
          echo "[repair] DONOR-MAKEFILE $got" | tee -a "$LOG"
          fixed=$((fixed+1))
        else
          if ! mkdir -p "$SRC_DIR/$d" 2>>"$LOG"; then
            echo "[repair] MKDIR-FAIL $d（路径上有非目录/悬空链接）" | tee -a "$LOG"; continue
          fi
          : > "$SRC_DIR/$d/Makefile" 2>>"$LOG" || { echo "[repair] CREATE-FAIL $d/Makefile" | tee -a "$LOG"; continue; }
          fixed=$((fixed+1))
          echo "[repair] STUB-MAKEFILE $d/Makefile" | tee -a "$LOG"
        fi
      elif [[ -z "$got" ]]; then
        echo "[repair] 目标缺失但 $d 已有 Makefile，需人工处理: $f" | tee -a "$LOG"
      fi
    done <<< "$MISSING_TARGETS"
    # ---- 缺头文件：先拉捐赠树真实头文件，拉不到才建空头文件 ----
    while IFS= read -r h; do
      [[ -n "$h" ]] || continue
      case "$h" in /*|*'$'*) echo "[repair] SKIP header $h" | tee -a "$LOG"; continue ;; esac
      if find "$SRC_DIR" -path "*/$h" -print -quit 2>/dev/null | grep -q .; then
        echo "[repair] 头文件在树里已存在仍报错，需人工处理: $h" | tee -a "$LOG"; continue
      fi
      clean="$h"
      while [[ "$clean" == ../* ]]; do clean="${clean#../}"; done
      clean="${clean#./}"
      if got="$(donor_fetch "$clean")"; then
        echo "[repair] DONOR-HEADER $got" | tee -a "$LOG"
        fixed=$((fixed+1))
        continue
      fi
      if ! mkdir -p "$SRC_DIR/include/$(dirname "$h")" 2>>"$LOG"; then
        echo "[repair] MKDIR-FAIL include/$(dirname "$h")" | tee -a "$LOG"; continue
      fi
      if ! : > "$SRC_DIR/include/$h" 2>>"$LOG"; then
        echo "[repair] CREATE-FAIL include/$h" | tee -a "$LOG"; continue
      fi
      fixed=$((fixed+1))
      echo "[repair] STUB-HEADER include/$h（捐赠树也没有 → 空桩）" | tee -a "$LOG"
    done <<< "$MISSING_HEADERS"
    # --- 未声明符号：原厂内核里没有该符号 → 本机不需要的厂商私有特性，在使用行上方插宏桩 ---
    # 全部记录交给一个 python 一次处理：按 (文件, 符号) 取**最小行号**（宏必须先于所有使用），
    # 同一文件内按行号**从大到小**插入（避免行号漂移），并按"标记行是否在使用点之前"判断是否已生效。
    if [[ -n "$UNDECL_RECORDS" ]]; then
      local recfile out
      recfile="$OUT_DIR/undecl_records.txt"
      printf '%s\n' "$UNDECL_RECORDS" > "$recfile"
      out="$(python3 - "$SRC_DIR" "$STOCK_SYMBOLS" "$recfile" 2>&1 <<'PYEOF'
import collections, re, sys

src_dir, stock_file, rec_file = sys.argv[1], sys.argv[2], sys.argv[3]
stock = set()
try:
    with open(stock_file, encoding='utf-8', errors='surrogateescape') as f:
        stock = {l.strip() for l in f if l.strip()}
except OSError:
    pass

pat_rec = re.compile(r"^(?P<file>[^:]+):(?P<line>\d+):(?P<col>\d+): error: "
                     r"(?P<kind>implicit declaration of function|use of undeclared identifier) "
                     r"'(?P<sym>[^']+)'$")
groups = {}
with open(rec_file, encoding='utf-8', errors='surrogateescape') as f:
    for raw in f:
        m = pat_rec.match(raw.strip())
        if not m:
            continue
        key = (m['file'], m['sym'])
        ln = int(m['line'])
        if key not in groups or ln < groups[key][0]:
            groups[key] = (ln, m['kind'])

by_file = collections.defaultdict(list)
for (fpath, sym), (ln, kind) in groups.items():
    by_file[fpath].append((ln, sym, kind))

for fpath, items in by_file.items():
    if not fpath.startswith(src_dir + '/'):
        print('skip-outside %s' % fpath)
        continue
    rel = fpath[len(src_dir) + 1:]
    p = src_dir + '/' + rel
    try:
        with open(p, encoding='utf-8', errors='surrogateescape') as fh:
            lines = fh.read().split('\n')
    except OSError as e:
        print('fail-open %s %s' % (rel, e))
        continue
    items.sort(key=lambda x: -x[0])
    for ln, sym, kind in items:
        marker = '/* NEUTRALIZED(%s)' % sym
        sym_pat = re.compile(r'\b%s\b' % re.escape(sym))
        marker_idx = next((k for k, l in enumerate(lines) if marker in l), None)
        idx = max(0, min(ln - 1, len(lines)))
        ref = lines[idx - 1] if 0 < idx <= len(lines) else ''
        m2 = sym_pat.search(ref)
        func_like = (kind == 'implicit declaration of function')
        if m2:
            func_like = ref[m2.end():].lstrip().startswith('(')
        # 该符号在本文件里是否被**赋值**（左值）？是的话不能用 `#define X 0`（会变成 0 = …），
        # 必须声明成真正的变量。
        lvalue = any(re.search(r'\b%s\b\s*(\[[^\]]*\])?\s*=(?!=)' % re.escape(sym), l)
                     for l in lines)
        if marker_idx is not None and marker_idx <= idx and not lvalue:
            print('already %s:%d %s' % (rel, ln, sym))
            continue
        if sym in stock:
            print('manual %s:%d %s (symbol exists in stock kernel)' % (rel, ln, sym))
            continue
        if lvalue:
            if re.search(r'^\s*(static\s+)?(long|int|unsigned)\s+%s\s*;' % re.escape(sym), '\n'.join(lines), re.M):
                print('already %s:%d %s (variable already declared)' % (rel, ln, sym))
                continue
            # 清掉之前可能插过的宏桩（同一轮里早先插入的）
            if marker_idx is not None:
                keep = []
                for l in lines:
                    if marker in l or re.match(r'^\s*#\s*(define|undef)\s+%s\b' % re.escape(sym), l):
                        continue
                    keep.append(l)
                lines = keep
            decl = ['/* NEUTRALIZED(%s): not in stock kernel; declared as a variable (assigned in this file) */'
                    % sym, 'static long %s;' % sym, '']
            lines[0:0] = decl
            print('patched %s:%d %s variable' % (rel, ln, sym))
            continue
        if marker_idx is not None and marker_idx <= idx:
            print('already %s:%d %s' % (rel, ln, sym))
            continue
        if func_like:
            define = '#define %s(...) 0' % sym
        else:
            orig = None
            for l in lines:
                mm = re.match(r'^\s*#\s*define\s+%s\s+(\S+)\s*$' % re.escape(sym), l)
                if mm:
                    orig = mm.group(1)
                    break
            define = '#define %s %s' % (sym, orig) if orig else '#define %s 0' % sym
        ins = ['', marker + ': not in stock kernel */']
        if marker_idx is not None:
            ins.append('#undef %s' % sym)
        ins.append(define)
        lines[idx:idx] = ins
        print('patched %s:%d %s %s' % (rel, ln, sym, 'function-like' if func_like else 'object-like'))
    with open(p, 'w', encoding='utf-8', errors='surrogateescape') as fh:
        fh.write('\n'.join(lines))
PYEOF
)" || true
      printf '%s\n' "$out" >> "$LOG"
      printf '%s\n' "$out" | sed 's/^/[repair] /' | tee -a "$LOG" >/dev/null
      local n_patched
      n_patched="$(printf '%s\n' "$out" | grep -c '^patched ' || true)"
      fixed=$((fixed + n_patched))
    fi
    # --- 链接阶段：undefined symbol → 生成通用桩函数；duplicate symbol → 从桩文件里删掉 ---
    if [[ -n "$UNDEF_SYMS" || -n "$DUP_SYMS" ]]; then
      local stub="$SRC_DIR/drivers/misc/vendor_link_stubs.c"
      local stubmk="$SRC_DIR/drivers/misc/Makefile"
      mkdir -p "$SRC_DIR/drivers/misc"
      [[ -f "$stub" ]] || { echo "/* NEUTRALIZED-LINK-STUBS: generic stubs for symbols whose implementations are not built */" > "$stub"; }
      if ! grep -q 'vendor_link_stubs.o' "$stubmk" 2>/dev/null; then
        printf '\n# NEUTRALIZED-LINK-STUBS\nobj-y += vendor_link_stubs.o\n' >> "$stubmk"
        echo "[repair] LINK-STUB-OBJ drivers/misc/Makefile += vendor_link_stubs.o" | tee -a "$LOG"
      fi
      local s
      while IFS= read -r s; do
        [[ -n "$s" ]] || continue
        if grep -qE "long ${s}\(void\)" "$stub"; then
          echo "[repair] LINK-STUB-ALREADY $s" | tee -a "$LOG"; continue
        fi
        printf '__attribute__((aligned(8))) long %s(void) { return 0; }\n' "$s" >> "$stub"
        fixed=$((fixed+1))
        echo "[repair] LINK-STUB $s" | tee -a "$LOG"
      done <<< "$UNDEF_SYMS"
      while IFS= read -r s; do
        [[ -n "$s" ]] || continue
        if grep -qE "long ${s}\(void\)" "$stub"; then
          python3 - "$stub" "$s" <<'PYEOF'
import re, sys
p, sym = sys.argv[1], sys.argv[2]
with open(p, encoding='utf-8', errors='surrogateescape') as f:
    lines = f.read().split('\n')
out = [l for l in lines if not re.search(r'long %s\(void\)' % re.escape(sym), l)]
with open(p, 'w', encoding='utf-8', errors='surrogateescape') as f:
    f.write('\n'.join(out))
PYEOF
          fixed=$((fixed+1))
          echo "[repair] LINK-STUB-REMOVED $s (duplicate symbol)" | tee -a "$LOG"
        fi
      done <<< "$DUP_SYMS"
    fi
    if [[ "$fixed" -eq 0 ]]; then
      echo "[FATAL] 缺失目标/头文件无法自动补桩（见 build.log 尾部）" | tee -a "$LOG" >&2; return 1
    fi
  done
}

# ------------------------------ 4. config ------------------------------------
mkdir -p "$OBJ_DIR"
if [[ "$CONFIG_BASE" == "stock" ]]; then
  [[ -f "$STOCK_CONFIG" ]] || { echo "CONFIG_BASE=stock 但找不到 $STOCK_CONFIG" >&2; exit 2; }
  note "config 基线 = 原厂 config（$STOCK_CONFIG）"
  cp "$STOCK_CONFIG" "$OBJ_DIR/.config"
  kconfig_with_repair olddefconfig
elif [[ "$CONFIG_BASE" == "defconfig" ]]; then
  [[ -n "$DEFCONFIG" ]] || { echo "CONFIG_BASE=defconfig 时必须给 DEFCONFIG" >&2; exit 2; }
  note "config 基线 = make $DEFCONFIG"
  kconfig_with_repair "$DEFCONFIG"
else
  echo "CONFIG_BASE 只能是 defconfig / stock" >&2; exit 2
fi

if [[ -x "$SRC_DIR/scripts/kconfig/merge_config.sh" ]]; then
  run "$SRC_DIR/scripts/kconfig/merge_config.sh" -m -O "$OBJ_DIR" "$OBJ_DIR/.config" "$FRAGMENT"
else
  note "没有 merge_config.sh，直接把 fragment 追加到 .config"
  cat "$FRAGMENT" >> "$OBJ_DIR/.config"
fi
kconfig_with_repair olddefconfig

# --- config 收敛：除 SELinux 相关项外，不允许比原厂 config 多打开任何开关 ---
# 原因：捐赠树/补桩带回来的 Kconfig 里有一批 `default y` 的厂商私有项（例如
#   CONFIG_PHYSICAL_ANTI_FRAGMENTATION / CONFIG_VIRTUAL_RESERVE_MEMORY），
#   它们的源码依赖被裁掉的私有结构体成员（mm_struct.reserve_vma、zone.zone_label …），
#   而**原厂 config 里根本没有这些开关**。原则：我们的 .config 只能比原厂多出 SELinux 那几项。
if [[ -f "$STOCK_CONFIG" ]]; then
  pass=0
  while [[ $pass -lt 6 ]]; do
    pass=$((pass+1))
    stock_on="$(grep -E '^CONFIG_[A-Za-z0-9_]+=(y|m)$' "$STOCK_CONFIG" | sed 's/=.*//' | sort -u)"
    our_on="$(grep -E '^CONFIG_[A-Za-z0-9_]+=(y|m)$' "$OBJ_DIR/.config" | sed 's/=.*//' | sort -u)"
    extra="$(comm -13 <(printf '%s\n' "$stock_on") <(printf '%s\n' "$our_on") \
             | grep -v -E '^CONFIG_(SECURITY_SELINUX_DEVELOP|SECURITY_SELINUX_BOOTPARAM|IKCONFIG|IKCONFIG_PROC)$' || true)"
    [[ -n "$extra" ]] || { note "config 收敛完成（第 $pass 轮检查）"; break; }
    n_extra="$(printf '%s\n' "$extra" | wc -l)"
    note "config 收敛第 $pass 轮：关掉原厂没有的开关 $n_extra 个"
    printf '%s\n' "$extra" | sed 's/^/# /' >> "$OUT_DIR/config_extra_off.txt"
    {
      echo ""
      printf '# %s is not set\n' $extra
    } >> "$OBJ_DIR/.config"
    kconfig_with_repair olddefconfig
  done
fi

# --- config 硬校验：缺任何一项都别往下编 ---
check_cfg() {
  local want="$1" file="$OBJ_DIR/.config"
  if grep -qx "$want" "$file"; then
    note "config OK: $want"
  else
    echo "[FATAL] .config 里没有 '$want'（merge/olddefconfig 把它丢了？源码树缺符号？）" | tee -a "$LOG" >&2
    grep -n "${want%%=*}" "$file" | head -3 | tee -a "$LOG" >&2 || true
    exit 4
  fi
}
check_cfg "CONFIG_SECURITY_SELINUX=y"
check_cfg "CONFIG_SECURITY_SELINUX_DEVELOP=y"
check_cfg "CONFIG_SECURITY_SELINUX_BOOTPARAM=y"
check_cfg "CONFIG_IKCONFIG=y"
if grep -qx 'CONFIG_ALWAYS_ENFORCE=y' "$OBJ_DIR/.config"; then
  echo "[FATAL] CONFIG_ALWAYS_ENFORCE=y 仍然开启 —— setenforce 不会生效" | tee -a "$LOG" >&2
  exit 4
fi
if grep -qx 'CONFIG_LOCALVERSION_AUTO=y' "$OBJ_DIR/.config"; then
  note "!! CONFIG_LOCALVERSION_AUTO=y：版本会带 -g<hash>，vermagic 变 → vendor 模块可能全挂"
fi

# ------------------------------ 5. 编译 --------------------------------------
note "=== make -j$JOBS $TARGETS ==="
# shellcheck disable=SC2086
build_with_repair

IMG="$OBJ_DIR/arch/arm64/boot/Image"
VMLINUX="$OBJ_DIR/vmlinux"
[[ -s "$IMG" ]] || { echo "[FATAL] 没有产出 $IMG" | tee -a "$LOG" >&2; exit 5; }
note "Image: $(stat -c%s "$IMG") B  sha256=$(sha256sum "$IMG" | cut -c1-16)"

# ------------------------------ 6. 产物 --------------------------------------
run python3 "$SCRIPT_DIR/repack_boot.py" gzip "$IMG" "$OUT_DIR/kernel.bin"
cp "$OBJ_DIR/.config" "$OUT_DIR/config"
[[ -s "$VMLINUX" ]] && cp "$VMLINUX" "$OUT_DIR/vmlinux" || note "没有 vmlinux（TARGETS 里去掉或磁盘不足）"

# ------------------------------ 7. 静态验收 ----------------------------------
VERIFY_RC=0
V_ARGS=(--image "$OUT_DIR/kernel.bin" --config "$OUT_DIR/config")
[[ -s "$OUT_DIR/vmlinux" ]] && V_ARGS+=(--vmlinux "$OUT_DIR/vmlinux")
[[ -f "$STOCK_CONFIG" ]] && V_ARGS+=(--stock-config "$STOCK_CONFIG")
set +e
python3 "$SCRIPT_DIR/verify_kernel.py" "${V_ARGS[@]}" 2>&1 | tee "$OUT_DIR/verify.txt" | tee -a "$LOG"
VERIFY_RC=${PIPESTATUS[0]}
set -e
note "verify_kernel.py rc=$VERIFY_RC"

{
  echo "=== build_kernel.sh summary ==="
  echo "date_utc      : $(date -u +%FT%TZ)"
  echo "src           : $SRC_URL@$SRC_REF"
  echo "kernel_ver    : $KVER"
  echo "toolchain     : $TOOLCHAIN"
  echo "config_base   : $CONFIG_BASE (defconfig=${DEFCONFIG:-n/a})"
  echo "targets       : $TARGETS"
  echo "image         : $(stat -c%s "$IMG") B  sha256=$(sha256sum "$IMG" | cut -c1-64)"
  echo "kernel.bin    : $(stat -c%s "$OUT_DIR/kernel.bin") B  sha256=$(sha256sum "$OUT_DIR/kernel.bin" | cut -c1-64)"
  echo "config        : $(sha256sum "$OUT_DIR/config" | cut -c1-64)"
  echo "verify_rc     : $VERIFY_RC"
  echo "selinux       : $(grep -E '^CONFIG_SECURITY_SELINUX_(DEVELOP|BOOTPARAM)=' "$OUT_DIR/config" | tr '\n' ' ')"
  echo "always_enforce: $(grep -E 'CONFIG_ALWAYS_ENFORCE' "$OUT_DIR/config" || echo '(符号不存在)')"
  echo "localversion  : $(grep -E '^CONFIG_LOCALVERSION' "$OUT_DIR/config" | tr '\n' ' ')"
} | tee "$OUT_DIR/summary.txt" | tee -a "$LOG"

note "=== done, 产物在 $OUT_DIR ==="
if [[ "$VERIFY_STRICT" == "1" && "$VERIFY_RC" != "0" ]]; then
  echo "[FATAL] 静态验收未通过（见 $OUT_DIR/verify.txt）" >&2
  exit 6
fi
