# K10 / MT6765 内核编译 + boot.img 重打包流水线

> 目标：编一个开启 `CONFIG_SECURITY_SELINUX_DEVELOP` 的 4.19.127 内核，让
> `adb shell su -c setenforce 0` 真正可用，然后用**原厂 dtb + 原厂 ramdisk** 重打包成可刷的 boot.img。
> 本目录只做本地准备：不 push 任何远端、不刷机、不碰设备。

---

## 0. 一句话结论

原厂内核 `setenforce 0` 用不了，**根因不是 cmdline，而是 `CONFIG_SECURITY_SELINUX_DEVELOP=n`**：
4.19 主线把 `/sys/fs/selinux/enforce` 的写回调 `sel_write_enforce()` 整段包在
`#ifdef CONFIG_SECURITY_SELINUX_DEVELOP` 里（`#else #define sel_write_enforce NULL`），
现网内核 kallsyms 里也确实**只有 `sel_read_enforce`、没有 `sel_write_enforce`**。
`enforcing=` 启动参数同样只在 DEVELOP=y 下注册，`selinux=` 只在 BOOTPARAM=y 下注册 ——
所以前序会话给 TWRP 加的 `selinux=0` cmdline 是**空操作**。
设备 config 里根本没有 `CONFIG_ALWAYS_ENFORCE` 这个符号，去掉它是空操作；真正要做的只有
`DEVELOP=y` + `BOOTPARAM=y`（+ 保持 vermagic 不变）。

---

## 1. 第 1 步实测结论：原厂 boot 格式（`dump/boot_a.img`，证据可复现）

复现命令：`python3 repack_boot.py info dump/boot_a.img`

### 1.1 mkbootimg header（v2）

| 字段 | 值 |
|---|---|
| magic / header_version | `ANDROID!` / **2** |
| page_size | **2048** |
| header_size（字段） | 1660 |
| kernel | **10,231,959 B @ 0x40080000** |
| ramdisk | **8,832,049 B @ 0x51b00000** |
| second / recovery_dtbo | 0 / 0 |
| dtb | **94,494 B @ 0x47880000**（独立字段，不是拼在 kernel 后） |
| tags_addr | 0x47880000 |
| os_version | 0x16000161 → Android **11.0.0**，patch level 2022-01 |
| name / extra_cmdline | 空 / 空 |
| cmdline | `bootopt=64S3,32N2,64N2 buildvariant=user androidboot.selinux=permissive` |
| id[32] | `0b9aff20490a91cca9c0a8b2ccfbbbf7ea3047df` + 12 字节 0（**过期的 SHA1**，原厂值，Magisk 改过 ramdisk 后已不匹配） |

段偏移（page 2048 对齐）：kernel@0x800、ramdisk@0x9c3000、dtb@0x122f800，
**image_end = 19,165,184 (0x1247000)**，其后 14,389,248 B slack 除 vbmeta/footer 外**全 0**。

### 1.2 kernel 段：**gzip 压缩的裸 arm64 Image**（不是 Image.gz-dtb）

```
magic 1f8b0800 00000000 02 03   → gzip, FLG=0, mtime=0, XFL=2(最大压缩), OS=3(Unix)
流长度 = 段长度（10,231,959，尾部 0 字节垃圾，单流）
解压后 24,016,896 B：
  0x38  = "ARM\x64"（arm64 Image magic）
  0x08  text_offset = 0x80000   ← arch/arm64/Makefile 4.19 默认 TEXT_OFFSET=0x00080000
  0x10  image_size  = 0x1a77000
  0x18  flags       = 0xa
  内嵌 IKCFG_ST/IKCFG_ED → 可直接抠出原厂 .config（本目录 stock_config_from_image）
版本串：Linux version 4.19.127 (nobody@android-build)
        (Android (6443078 based on r383902) clang version 11.0.1 ...)
```

### 1.3 ramdisk 段：gzip → cpio(newc)

`8,832,049 B gzip → 20,811,032 B cpio（magic 070701）`，
**内含 `magiskinit` / `magisk.xz` / `magisk/...`（57 处）** ——
即 `work/stock/ramdisk.bin` 是**当前设备上 Magisk 修补过的 ramdisk，不是纯原厂**。
用它重打包的好处是**保留 root**；想要"干净原厂 ramdisk"必须另外从原厂固件提取（会丢 Magisk）。

### 1.4 dtb 段：MTK 64 字节头 + FDT

```
00: d7b7ab1e 0001711e 00000020 00000020 00000001 00000020 00000800 00000000
20: 000170de 00000040 00000000 ...            （全部大端）
    magic=0xd7b7ab1e  total_size=94,494  fdt_size=94,430  fdt_offset=64
0x40: d00dfeed 000170de ...                   FDT v17, totalsize 94,430
```
→ **必须把这 94,494 B 原样放进 v2 的 dtb 字段**（lk 解析这个 MTK 头，不能只给裸 FDT，
也不能用 `dtc` 重新生成）。

### 1.5 AVB：footer 在分区末尾，vbmeta 紧跟镜像

```
footer @ 33,554,368（分区 33,554,432 - 64），大端：
  magic=AVBf  ver=1.0  original_image_size=19,165,184  vbmeta_offset=0x1247000  vbmeta_size=1600
vbmeta @ 0x1247000（= image_end，2048 对齐，非 4096）：
  layout  = legacy 256 B header（**没有 auth 块偏移字段**，aux_off 相对 header 末尾；
            AOSP avbtool 1.x 的标准 header 是 272 B，两者不通用）
  alg=1 (SHA256_RSA2048)  hash 32@0  sig 256@32  aux 1024@320  desc 496@0  pubkey 520@496(bitlen 2048)
  rollback_index=0  flags=0  rollback_index_location=0  release="avbtool 1.1.0"
  descriptors: 1×hash(partition="boot", image_size=**18,941,952**)
               3×property: com.android.build.boot.fingerprint=
                 BLU/G90/G0310WW:10/QP1A.190711.020/1585383273:user/release-keys
                 com.android.build.boot.os_version=11
                 com.android.build.boot.security_patch=2019-06-06
vbmeta_a（dump/vbmeta_a.bin）：rollback_index=0，**flags=2（VERIFICATION_DISABLED）**，
  3×chain_partition + dtbo hash + dtbo property，**没有任何 boot 描述符**
```

### 1.6 由证据得出的三条关键推论

1. **lk 不校验 boot 的 hash**：hash descriptor 覆盖 18,941,952 B（出厂镜像大小），
   而现网镜像是 19,165,184 B（Magisk 把 ramdisk 撑大 223,232 B），digest 早已失效，设备照样启动。
   → 重打包**不需要**重新签名，**复用原厂 vbmeta blob 即可**（本流水线默认 `--avb keep`）。
2. **lk 仍然要求 footer 存在**：无 footer 的 boot.img 会被拒绝（前序教训 15）→ 必须重算 footer。
3. **test key 路线要付出 `fastboot erase vbmeta_a/b` 的代价**（前序教训 16），而笔记警告
   "不还原 vbmeta 连 fastboot 都进不去"。所以 keep 模式明显更安全。

### 1.7 只替换 kernel 的精确重打包步骤（`repack_boot.py` 做的就是这些）

1. 读原厂 header 页（2048 B）→ 原样复制，**只**改 `kernel_size`(offset 8)；
   `ramdisk_size` / `dtb_size` / `second_size` / `recovery_dtbo_size` 按实际段长回写（值不变）。
2. 段顺序与 mkbootimg 一致：kernel、ramdisk、(second)、(recovery_dtbo)、dtb，
   每段后补 0 到 2048 的整数倍（原厂 padding 已验证全 0）。
3. `image_end = 2048 + pad(kernel) + pad(ramdisk) + pad(dtb)`；
   `vbmeta_offset = image_end`（原厂约定：vbmeta 紧贴镜像末尾），写入原厂 vbmeta blob（1600 B）。
4. 输出补 0 到 **33,554,432**（整分区），最后 64 B 写 footer：
   `AVBf | ver 1.0 | original_image_size = vbmeta_offset = image_end | vbmeta_size`。
5. 自校验：footer 可解析、vbmeta 是 AVB0、header size 与实际段长一致、slack 全 0。

**已验证的自检**（强烈建议每次改脚本后重跑）：

```bash
python3 repack_boot.py selftest dump/boot_a.img
# 模板 sha256     = dbe69ddd305b8e736f9d8167b9bdc36169b2bef2c3a3fbaa46c0481caed49fcd
# 重打包 sha256   = dbe69ddd305b8e736f9d8167b9bdc36169b2bef2c3a3fbaa46c0481caed49fcd
# 逐字节一致 OK
```
另外：我们的确定性 gzip（mtime=0/XFL=2/OS=3 + zlib level 9）能把原厂 `kernel.bin`
**逐字节复现**（10,231,959 B，sha256 相同），所以整条打包链是可复现的。

---

## 2. 文件清单

| 文件 | 作用 |
|---|---|
| `build_kernel.sh` | 参数化内核编译：源码 URL/分支、defconfig、config 基线（defconfig / 原厂 config）、工具链（clang11 优先 / gcc）、GCC10+13 兼容补丁、fragment 合并、config 硬校验、产出 `Image` + `kernel.bin` + `config` + `build.log` + `summary.txt` + `verify.txt` |
| `selinux_permissive.fragment` | 要合并的 config fragment：`SECURITY_SELINUX_DEVELOP=y`、`SECURITY_SELINUX_BOOTPARAM=y`、`ALWAYS_ENFORCE` 关闭、`LOCALVERSION_AUTO=n`、`IKCONFIG=y` |
| `stock_config_from_image` | 从原厂 Image 的 IKCFG 抠出的**原厂 .config**（5537 行）。`CONFIG_BASE=stock` 时作为基线，把改动面压到最小（vendor 模块 CRC 风险最低） |
| `repack_boot.py` | `info`（格式取证）/ `build`（重打包 + AVB keep·avbtool·none + header diff）/ `check`（产物验收）/ `selftest`（逐字节自检）/ `gzip`（确定性压缩）/ `extract-vbmeta` |
| `verify_kernel.py` | 不刷机静态验收：gzip 帧、Image header、UTS 版本、内嵌 config 的 SELinux 项、与原厂 config 的 vermagic 相关差异、vmlinux 符号（`sel_write_enforce` 必须存在） |
| `.github/workflows/kernel-build.yml` | GitHub Actions：checkout → 装依赖 → `build_kernel.sh` → 重打包 → `check` → 产物发 **Release**（匿名可下载）+ artifact |
| `ci_assets/` | 推远端时需要的原厂拆件：`header_template.bin`(2048 B 原厂 header 页)、`ramdisk.bin`、`dtb.bin`、`stock_vbmeta.bin`(1600 B)、`testkey_rsa2048.pem`、`SHA256SUMS` |
| `README.md` | 本文件 |
| （`tmp/`、`out/`） | 本地试验/构建产物目录，脚本按需自动创建；本次交付前已清空 |

> 注意：`ci_assets/ramdisk.bin` == `work/stock/ramdisk.bin` == 现网 boot_a 的 ramdisk，**含 Magisk**。

---

## 3. 构建方式 A：GitHub Actions（主方案，NAS 编不动）

### 3.1 准备仓库（推送由你决定，本流水线不 push）

```bash
# 把 work/kernel_build 的内容放进一个仓库（示例：仓库根就是流水线根）
cp -a work/kernel_build/{build_kernel.sh,repack_boot.py,verify_kernel.py,\
selinux_permissive.fragment,stock_config_from_image,ci_assets,README.md}  <repo>/
mkdir -p <repo>/.github/workflows
cp work/kernel_build/.github/workflows/kernel-build.yml <repo>/.github/workflows/
cd <repo> && git add -A && git status        # 核对路径：workflow 引用的 pipeline_dir 默认 work/kernel_build
```
若流水线不在 `work/kernel_build/`，把 workflow 的 `pipeline_dir` 输入改成实际目录
（或直接改 yml 里的默认值）。**推送前用 `git ls-files` 核对一遍**，前序会话为此浪费过 4 轮 CI。

### 3.2 触发（Actions → Run workflow）

关键输入：

| 输入 | 建议值 |
|---|---|
| `kernel_repo` | 一个**能编过**的 MT6765 / k62v1_64_bsp 4.19 源码仓库 |
| `kernel_ref` | 对应分支/tag |
| `config_base` | **`stock`**（用原厂 config 做基线） |
| `defconfig` | `config_base=defconfig` 时才需要 |
| `toolchain` | **`clang11`**（r383902，与原厂编译器一致） |
| `avb_mode` | **`keep`**（复用原厂 vbmeta，无需 erase vbmeta） |
| `jobs` / `targets` | `4` / `Image vmlinux` |

### 3.3 产物（Release assets，匿名可下载）

`kernel.bin`（已 gzip 的 Image）、`Image`、`boot.img`（32 MiB 可刷）、`config`、
`build.log`、`summary.txt`、`verify.txt`、`boot_info.txt`、`boot_check.txt`、
`boot_manifest.json`、`selinux_syms.txt`、`README.txt`。
失败时也会发（`if: always()`），便于匿名诊断。

### 3.4 源码仓库的现实约束（前序会话已踩）

`FINAL_REPORT.md` 记录：ALPS(KrutosVIP) 缺 `mtk_ppm_platform.h` / `mtk_sd.h` /
`met_ftrace_touch.h`；xiaomi-mt6765 缺 `helio-dvfsrc.h` —— 都是 MTK BSP 私有头，
空 stub 顶不上去。**本次不解决源码可得性**，只保证"给一个能编的树就能一条龙跑完"。
如果换了树仍缺头文件，`build_kernel.sh` 会在 `make` 阶段失败并把日志发到 Release。

---

## 4. 构建方式 B：本地 Docker（NAS：2 核 / 3GB / 11GB 空闲）

```bash
cd /vol1/@appdata/deepseek.harness/home/k10
mkdir -p work/kernel_build/_docker_work

docker run --rm -it \
  -v "$PWD/work/kernel_build:/work/kernel_build:ro" \
  -v "$PWD/work/kernel_build/_docker_work:/work/w" \
  -w /work/w \
  -e SRC_URL='https://github.com/<org>/<mt6765-kernel>.git' \
  -e SRC_REF='main' \
  -e CONFIG_BASE=stock \
  -e TOOLCHAIN=clang11 \
  -e JOBS=2 \
  -e SRC_DIR=/work/w/src \
  -e CLANG_DIR=/work/w/toolchain/clang \
  -e OUT_DIR=/work/w/out \
  ubuntu:22.04 bash -lc '
    set -euo pipefail
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y --no-install-recommends \
      build-essential bc bison flex libssl-dev libelf-dev libncurses-dev \
      device-tree-compiler python3 python-is-python3 git curl ca-certificates \
      gcc-aarch64-linux-gnu binutils-aarch64-linux-gnu
    bash /work/kernel_build/build_kernel.sh
  '
```
注意：
* `build_kernel.sh` / `repack_boot.py` / fragment / `stock_config_from_image` 都在只读挂载里，
  可写区只有 `/work/w`（源码、obj、产物）。`scripts/dtc/Makefile` 的补丁写在容器内的源码树里。
* 2 核 3GB 跑 MTK 4.19 全量编译大概率 OOM / 磁盘吃紧（源码 2–5 GB + obj 2–4 GB）。
  **本地只建议跑 `repack_boot.py`（秒级）与 `verify_kernel.py`，编译走 Actions。**
* 只做重打包时不需要 Docker：
  ```bash
  python3 work/kernel_build/repack_boot.py build \
    --template work/kernel_build/ci_assets/header_template.bin \
    --kernel <new_kernel.bin> --kernel-mode auto \
    --ramdisk work/kernel_build/ci_assets/ramdisk.bin \
    --dtb work/kernel_build/ci_assets/dtb.bin \
    --vbmeta work/kernel_build/ci_assets/stock_vbmeta.bin \
    --partition-size 33554432 --avb keep \
    --out work/kernel_build/tmp/boot.img --manifest work/kernel_build/tmp/boot_manifest.json
  python3 work/kernel_build/repack_boot.py check work/kernel_build/tmp/boot.img \
    --kernel <new_kernel.bin> --ramdisk work/kernel_build/ci_assets/ramdisk.bin \
    --dtb work/kernel_build/ci_assets/dtb.bin --vbmeta work/kernel_build/ci_assets/stock_vbmeta.bin \
    --template work/kernel_build/ci_assets/header_template.bin
  ```

---

## 5. 验收标准

### 5.1 静态（不刷机，全部机器可检查）

```bash
# 1) 一条命令跑完所有静态项（必须 RESULT: PASS）
python3 work/kernel_build/verify_kernel.py \
  --image out/kernel.bin --config out/config --vmlinux out/vmlinux \
  --stock-config work/kernel_build/stock_config_from_image

# 2) 版本串：必须精确是 4.19.127，不能带 -g<hash>
strings -a out/Image | grep -m1 'Linux version 4.19.127 ('
#    Linux version 4.19.127 (…clang version 11.0.1 …)

# 3) config 三件套
grep -E 'CONFIG_SECURITY_SELINUX(_DEVELOP|_BOOTPARAM)?=y' out/config
#    CONFIG_SECURITY_SELINUX=y / _DEVELOP=y / _BOOTPARAM=y
grep -E 'CONFIG_ALWAYS_ENFORCE' out/config || echo 'no such symbol (OK)'

# 4) 符号：原厂没有 sel_write_enforce，新内核必须有
nm out/vmlinux | grep -w -E 'sel_write_enforce|sel_read_enforce|selinux_enforcing_boot'

# 5) Image header 与原厂一致
python3 - <<'EOF'
import struct,gzip
raw=gzip.decompress(open('out/kernel.bin','rb').read())
print(raw[0x38:0x3c], hex(struct.unpack_from('<Q',raw,8)[0]),
      hex(struct.unpack_from('<Q',raw,24)[0]))   # 期望 b'ARMd' 0x80000 0xa
EOF

# 6) boot.img 结构与内容
python3 work/kernel_build/repack_boot.py info out/boot.img | head -40
python3 work/kernel_build/repack_boot.py check out/boot.img \
  --kernel out/kernel.bin --ramdisk work/kernel_build/ci_assets/ramdisk.bin \
  --dtb work/kernel_build/ci_assets/dtb.bin --vbmeta work/kernel_build/ci_assets/stock_vbmeta.bin \
  --template work/kernel_build/ci_assets/header_template.bin      # RESULT: PASS
stat -c%s out/boot.img            # 33554432
tail -c 64 out/boot.img | head -c 4      # AVBf

# 7) 打包逻辑自检（用原厂 kernel 必须逐字节复现原厂镜像）
python3 work/kernel_build/repack_boot.py selftest dump/boot_a.img
```

硬性门槛（任一不满足就不要刷）：
* `Image` 大小与原厂同量级（gzip 后 ≤ ~14 MB；`image_end + 1600 + 64 ≤ 33,554,432`，
  `repack_boot.py` 会自动检查并报错）；
* `text_offset == 0x80000`、`flags == 0xa`、`magic == ARM\x64`；
* UTS **精确** `4.19.127`；
* `CONFIG_SECURITY_SELINUX_DEVELOP=y` 且 `nm` 能找到 `sel_write_enforce`；
* boot.img 32 MiB、尾部 `AVBf`、kernel 段与 `kernel.bin` 逐字节一致、ramdisk/dtb 与原厂逐字节一致。

### 5.2 刷机后（**本次不做，仅列出**）

```bash
adb shell getenforce                          # 开机默认 Enforcing
adb shell su -c 'setenforce 0'                # 原厂内核这里会失败；新内核应无输出
adb shell getenforce                          # → Permissive   ★核心验收
adb shell su -c 'echo 0 > /sys/fs/selinux/enforce; cat /sys/fs/selinux/enforce'   # 0
adb shell uname -r                            # 4.19.127（不能有 -g 后缀）
adb shell su -c 'zcat /proc/config.gz | grep SELINUX_DEVELOP'   # CONFIG_SECURITY_SELINUX_DEVELOP=y
adb shell su -c 'lsmod | head -20'            # vendor 模块已加载（vermagic/CRC 正常）
adb shell su -c 'dmesg | grep -iE "SELinux:  Initializing|avc:  granted" | head'
```
回滚：`fastboot flash boot_a out/backup_boot_a_patched.img`（或设备内 `dd`），
`dump/vbmeta_a.bin` 留作还原；**keep 模式不需要 erase vbmeta**。

---

## 6. MTK 私有补丁（`CONFIG_ALWAYS_ENFORCE`）识别方法

原厂 config 里**没有**这个符号，所以多数情况下"去掉 ALWAYS_ENFORCE"是空操作。
换源码树后按下面顺序确认（都在源码树根执行）：

```bash
# 1) 有没有这个 Kconfig 符号 / 用在哪
grep -rn "ALWAYS_ENFORCE" security/ include/ arch/arm64/configs/ kernel/ 2>/dev/null

# 2) 有没有写死的 enforcing 逻辑（主线 4.19 的对照基准）
grep -rn "selinux_enforcing_boot" security/selinux/
#   主线 hooks.c:108  #ifdef CONFIG_SECURITY_SELINUX_DEVELOP
#                     static int selinux_enforcing_boot;  + __setup("enforcing=")
#                    #else  #define selinux_enforcing_boot 1
grep -n -A6 "sel_write_enforce" security/selinux/selinuxfs.c | head -40
#   主线 selinuxfs.c:134  #ifdef CONFIG_SECURITY_SELINUX_DEVELOP  sel_write_enforce()
#                         #else  #define sel_write_enforce NULL
grep -rn "always_enforce\|return -EACCES\|enforcing_set(.*, *1)" security/selinux/ | head

# 3) 处理
#   - 有 Kconfig 符号：fragment 里已经写了 `# CONFIG_ALWAYS_ENFORCE is not set`；
#     build_kernel.sh 会在编译前检查 .config，出现 =y 直接失败。
#   - 没有 Kconfig、只有写死代码：必须手改源码（把 sel_write_enforce 开头的
#     提前 return / 把 enforcing_set() 里的写死 1 去掉）。这类改动不影响 vermagic，
#     也不改导出符号签名，MODVERSIONS CRC 不受影响。
#   - 改完的唯一验收标准：nm vmlinux | grep -w sel_write_enforce 有输出。

# 4) 编译后交叉验证（不依赖源码可信）
nm out/vmlinux | grep -w sel_write_enforce          # 必须有
grep -E 'CONFIG_SECURITY_SELINUX_DEVELOP=y' out/config
```

---

## 7. 最容易踩的坑（按危险程度）

1. **vermagic / MODVERSIONS —— 最容易"开机了但半残"**
   原厂 `CONFIG_MODVERSIONS=y`、`CONFIG_MODULE_SIG` 关闭、`PREEMPT/SMP/HZ=250/4K pages`，
   vendor 模块在 `/vendor/lib/modules`（不在 boot 里），内核会**精确比较 vermagic 字符串**
   并校验每个导出符号的 CRC。
   * CI 从 git 检出 + `CONFIG_LOCALVERSION_AUTO=y` → 版本变成 `4.19.127-g<hash>` → **所有模块 ENOEXEC**
     → 没显示/没 WiFi/没基带，而 boot 本身"看起来成功"。fragment 已强制 `LOCALVERSION_AUTO=n`、
     `LOCALVERSION=""`，`build_kernel.sh` 与 `verify_kernel.py` 都会拦。
   * 换源码树 / 换 defconfig → 导出符号签名变化 → CRC 全变 → 同样症状。
     所以 `CONFIG_BASE=stock`（原厂 config 做基线）是最稳的，**只改 SELinux 那几项**。
   * 缓解手段：先用 `fastboot boot`（若这台 LK 支持）或只刷 boot 后立刻 `lsmod` 检查。

2. **AVB：footer 必须有，但不需要（也不应该）重签**
   * 无 footer → lk 拒载（前序教训 15）。`repack_boot.py` 三种模式都会写 footer（none 除外，仅诊断）。
   * test key 签名 → key 与 vbmeta 不匹配 → 要 `fastboot erase vbmeta_a/b`（前序教训 16），
     而这会毁掉 vbmeta 备份（笔记：不还原 vbmeta 连 fastboot 都进不去）。
   * 原厂 vbmeta 是 **legacy 256 B 布局**，AOSP avbtool 产出 **272 B 标准布局**，不可能逐字节复现；
     本地 `tools/avbtool` 是 **Python 2**（`2L**32` 直接 SyntaxError）、
     `tools/avbtool_p3.py` 是个**坏掉的 py3 移植**（`AvbVBMetaHeader` 的
     `struct.calcsize(FORMAT_STRING) == SIZE` assert 失败）→ `avbtool` 模式必须自带 py3 版 avbtool
     （workflow 里用 `avbtool_url` 输入）。
   * 因此默认 `--avb keep`：复用原厂 vbmeta blob（OEM key + 本来就失效的 hash），只重算 footer 位置。
     依据见 §1.6。

3. **CI 的"假成功"与"日志拿不到"**
   * `cmd | tee` 吞退出码 → 每个 run 块都 `set -euo pipefail`；
   * `lunch | tee` 丢环境变量（前序教训 14，本流水线不涉及 lunch，但同一类错误）；
   * `make` "Nothing to be done" 也返回 0 → `build_kernel.sh` 显式检查 `Image` 存在且非空；
   * 匿名身份下载不了 artifact/日志 → 诊断信息一律发 Release（`if: always()`）；
   * Release 拒绝 0 字节 asset → 收集步骤 `[ -s ]` 过滤 + 强制写非空 `README.txt`；
   * GCC 路径的 dtc `yylloc` 多重定义：**不能**用命令行 `HOSTCFLAGS=`/`HOST_EXTRACFLAGS=`
     传 `-fcommon`（4.19 的 `scripts/dtc/Makefile` 里 `HOST_EXTRACFLAGS := -I$(src)/libfdt`
     会被命令行覆盖，dtc 反而编不过）→ 必须往该 Makefile 追加 `HOST_EXTRACFLAGS += -fcommon`
     （脚本已这么做，且幂等）。
   * stdout 重定向到文件时 stderr/stdout 顺序会错乱 → 排查时用 `python3 -u` 或 `2>&1 | tee`。

（次要但会浪费时间：GitHub API 匿名 60 次/小时限流；googlesource 在本机沙箱里访问超时，
所以 clang 预编译包和 avbtool 都做成了可覆盖的 URL 输入。）
