# XNU 12377 与 iOS 26 的隔离验证

这里是 fajita 移植的主机、ARM64 链接和 QEMU 测试。只在 WSL 的新目录运行。当前 EFI 必须同时定义 `LOADER_RAM_ONLY=1`、`HAKIOS_QEMU_TEST=1`，并拒绝手机平台。链接表中的 fajita 行保持 `features=0`。可选的健康诊断单独检查板型和硬件条件。不能用这些产物启动手机，也不能把虚拟屏或动态小程序计为真机功能。

## 准备

在顶层工作区用 `scripts/ios26/replay.py linux` 重放固定提交。`RUN` 是独立的 Linux 目录，`PORT` 指向本仓冻结源码副本的绝对路径，保留 xnuloader、xl、tools、userland、xnu、xnu26 的相对结构。`APPLE_REPO` 和 `LINUX_KERNEL_REPO` 是已准备好的本地源仓。不要把输出放入现役构建树。

```bash
set -euo pipefail
umask 077
python3 -I -B scripts/ios26/replay.py linux --apple "$APPLE_REPO" --reference "$LINUX_KERNEL_REPO" --out "$RUN/linux"
cd "$RUN"
bash "$PORT/xnu26/prepare.sh" linux
CC=gcc bash "$PORT/xnu26/test.sh" linux host
```

[准备脚本](prepare.sh)核对 Apple `ac9718f`、Linux `f6255b6` 和补丁树，应用 [GIC 改动](patches/0001-gic-vtimer.patch)，再用上游流程同步源码。不得在同一树重复应用。标准结果树为 `2600a46935444ff9e5ee7c87ddfd75fda20fc6b6`。[主机用例](test.sh)通过 GCC、ASan 和 UBSan 运行 13 个 GIC、5 个 PSCI 场景，包括 DT 虚拟计时器编号及边界。无 DT 属性时为 27，fajita 为 19。

## 可选的电池与热保护诊断

另起一份 Linux 重放目录，完成上一节后、第一次构建前运行下列命令。冻结源码时还需带上 `drivers/core/hakios.health.c`、`drivers/power/hakios.thermal{,_sdm845}.c`、`xnu/files/bsd/sys/hakios.{health,thermal}.h` 和设备仓 `69b606c` 的 `devices/fajita/drivers/power/hakios.bq27441.c`。这些文件只作输入。

```bash
cd "$RUN"
bash "$PORT/xnu26/prepare-health.sh" linux
CC=gcc bash "$PORT/xnu26/test-health.sh" linux health-host
cd linux/reference
python3 -I -B tools/kconfig.py check
```

[准备脚本](prepare-health.sh)按 SHA-256 核对来源并组装到独立目录。复用健康检查核心、SDM845 温度表、BQ 标准命令读和解码，不接入 SPMI、充电状态或 8796 的退出接口。[配置和交还补丁](patches/0004-health.patch)及[编译清单](patches/0005-health-files.patch)适用于组装树 `60c19640e55ba3fc6e9cad815c8690db2e66867d`。后续构建用 `KCONFIG_FRAGMENTS=fajita_health`，替换下一节的 `qemu`。配置文件[列出互斥驱动](boards/fajita/health.config)，默认配置关闭诊断。

[设备驱动](boards/fajita/fajita_health.c)只在显式诊断、单核、60 秒返回、已挂定时器、正确板型、帧缓冲与 Kryo 385 MIDR 等条件全部满足后才映射硬件。每秒判定，电量计每 5 秒采样，两个 TSENS 块每 2 秒采样。先检查上轮数据是否失效。电量不高于 20%、电池达到 60 ℃ 或 OT 置位、任一有效芯片温度达到 95 ℃、缺测或过期均要求停止。健康检查的 READY 只表示该次软件样本通过。

电量计读取需要临时改变 GPIO55/56 的复用与输出锁存器。保存两个快照后才取得总线，正常和出错路径都读回恢复值。若在采样中退出，停核后执行 STOP 和恢复。STOP 失败、恢复中断或读回不符将保留日志并阻断正常交还，届时需要物理关机。[主机测试](test-health.sh)用[寄存器模型](health_test.c)验证实际代码，不覆盖硬件时序、引脚归属、中断或实际恢复。

完成下文的 `test-loader.sh` 对照后，在同一 `$RUN` 执行 `bash "$PORT/xnu26/test-health-stop.sh" linux loader stops`。[测试](test-health-stop.sh)在 qemu-virt 上故意请求不适用的诊断，按[链接和回传检查](verify_health.py)核对单核与四核均在采样前因板型不符而提前返回。仅在诊断树追加 [EFI 补丁](patches/0006-health-mailbox.patch)，只允许已启用的 UEFI 电池源发布共享地址。健康停止、主机请求与定时退出分别留痕。

## 构建与板型

WSL 测试使用 Clang/LLD 21、GCC 15、GNU awk、Theos cctools、iPhoneOS 16.5 SDK、既有 XNU host 工具和 macOS 26.5 的 Kernel.framework 头。设置 `DARWIN_RENOIR` 指向已核对的依赖来源，`THEOS` 指向 Theos 目录。将自备的 Kernel.framework 放在 `$RUN/linux/xnu-deps/26/MacOSX26.5.sdk/System/Library/Frameworks/` 下，检查其 Headers/DriverKit。

```bash
export XNU_SRC="$RUN/linux/xnu-12377" XNUDEPS="$RUN/linux/xnu-deps/26"
export HAKIOS_DEVICES="$PORT/xnu26/boards" KCONFIG_FRAGMENTS=qemu
export TOOLCHAIN=cctools XNU_CLANG_DIR=/usr/bin JOBS=6 XNU_WARNINGS=1
export KERNEL_BUILD_DATE="$(LC_ALL=C date -u)"
cd "$RUN/linux/reference"
python3 -I -B tools/boards.py check
python3 -I -B tools/gen_headers.py --out "$RUN/generated"
rc=0
kernel/build.sh -j6 > "$RUN/build.raw.log" 2>&1 || rc=$?
echo "$rc" > "$RUN/build.rc"
K="$XNU_SRC/BUILD/obj/mach.development.bcm2837"
judge=0
KERNEL="$K" bash "$PORT/tools/make-kernel.sh" --judge "$RUN/build.raw.log" > "$RUN/judge.log" 2>&1 || judge=$?
echo "$judge" > "$RUN/judge.rc"
test "$rc" = 0 && test "$judge" = 0 && test -s "$K" || exit 1
llvm-nm -u "$K" > "$RUN/undefined.txt"
test ! -s "$RUN/undefined.txt"
for f in board_table.h kconfig.h; do cmp "$RUN/generated/$f" "$XNU_SRC/bsd/dev/board/$f"; done
sha256sum "$K"
```

保留原始日志、judge 结果和实际链接产物。每次重建单独记录摘要。真实 UTC 构建日期、EFI 的 COFF 时间戳都可能改变哈希。当前 qemu 配置未启用本机电量、温度、UFS 或 Adreno 驱动。

## QEMU 复核

需要 `qemu-system-aarch64`、AAVMF、`fdtget`、Clang、`ld64.lld`、`lld-link` 和 Python 3。以下命令均使用新输出目录。建静态盘时目录模式和文件名都会影响 APFS 摘要，mkapfs 以输出文件名为 UUID 种子。限定在私有父目录内，以 `umask 022` 构建 `static-root.img`，这个 4 MiB 控制盘没有供体文件。

```bash
cd "$RUN"
(umask 022; bash linux/reference/tools/qemu-root.sh "$RUN/static-root.img")
bash "$PORT/xnu26/test-loader.sh" linux static-root.img loader
bash "$PORT/xnu26/test-runner.sh" linux loader/cpu1.xnup runner-cases
python3 -I -B "$PORT/xnu26/check-board.py" linux loader/xnuloader/loader.c "$DTB_A" "$DTB_B"
bash "$PORT/xnu26/test-stage0.sh" linux loader "$METADATA" dual
bash "$PORT/xnu26/test-stage0.sh" linux loader "$METADATA" dynamic --dyld "$DYLD" "$SYSTEMOS"
python3 -I -B "$PORT/xnu26/test_verify_boot.py" loader dual dynamic
```

- [单盘](test-loader.sh)仅在副本上应用 [loader 补丁](patches/0002-xnuloader-12377.patch)。先验证拒写策略，再用 1 核、4 核运行 18 秒。静态盘 SHA-256 为 `a6b0032462cd5b84d2f27bf01cbb3bb1fb38c75b005e3e8ecb3800cbafc91e47`。虚拟屏 1125×2436，行跨度 4512 B。[板型核对](check-board.py)另需两份本机 DTB，只做静态比较。
- 默认空设备树模板只用于受控小程序。要单独复核公开机型字段，可为 test-loader.sh 指定新输出目录并追加 `--tree "$V57AP_BIN"`。[字段读取](qemu-identity.py)只接受来自自备 23G90 的已解压 DeviceTree.v57ap，按完整 SHA-256 固定输入。仅读取根节点 model、compatible、target-type。生成的 identity.h 和固件原件留在本地。
- [双盘](test-stage0.sh)以 md0 为系统、md1 为只读工具卷。`METADATA` 下按原名提供 SystemVersion.plist、launchd.plist 和 launchd.plist.sig。机内验证 [stage0](../userland/src/stage0.c) 交接给 [诊断 PID 1](qemu-init.c)、新建 RAM /private/var 和三份原始数据。动态模式另需 23G90 的 /usr/lib/dyld 及只读 SystemOS 原卷，使用 `virtio_blk=1`，分别运行 [arm64e、arm64 父子进程](dyld-probe.c)并在 40 秒后返回。
- [结果检查](verify_boot.py)比对 XNUP 各成员、合成命令行、内存布局、挂载、子进程、计时器、心跳和完整返回串口。[回归](test_verify_boot.py)使用实际日志的内存副本构造负例。单盘和双盘共 67 项，提供动态目录时共 121 项。常规对照出现健康诊断日志也会失败。保留每轮的 `review` 列表逐条复核。

[QEMU 补丁](patches/0003-qemu-final-log.patch)修复无交互运行时进程退出与最后一轮轮询的竞争。只有子进程正常退出且日志确有目标行时才补记命中。[主机回归](test-runner.sh)调用实际 runner，另查尾行不全、异常退出、待输入和待截图。补记命中不代表内核成功启动，仍需核验完整回传及错误。

可在 test_verify_boot.py 命令后追加一个或多个 `--panic-log "$SERIAL"`，以真实回传中的 panic 做额外负例。每个输入都应保留完整的串口与返回日志。仅在确实读到 panic 并被校验器按崩溃拒绝时，此项负例才通过。

这里的静态 shell 固定打印 /sbin/launchd。确认原厂 PID 1 必须另看原版进程快照、启动任务、服务注册与退出。原厂三卷试验与上述小程序分开记录，不能以运行器返回、启动画面或某一行日志宣布系统可用。

## 23G90 原厂 PID 1 首次映射

已验证的限定场景是 V57AP、工具盘 md1、三卷只读切根及临时 ramfs。原厂 launchd 的首次查找使用 `/System/Library/Caches/com.apple.dyld/`，普通动态程序先打开 `System/Cryptexes/OS`。预先运行普通程序会建立共享区，掩盖前一个路径缺失。以下工具只供该 QEMU 试验使用。

用顶层 `scripts/ios26/verify_cache.py` 对同一 SystemOS 生成本地 JSON，交给[准备脚本](prepare-cache.py)。从新目录内的 `root` 继续制作工具盘，保留唯一新链接 `cache-links/com.apple.dyld`。静态试验 init 包含 [cache-link.h](cache-link.h) 和生成的 `cache-paths.h`，需先定义出错即停止的 `stop`，在挂好三卷并确认原版资源后、派生观察进程前调用 `mount_cache_link()`。其中的 bindfs 使用只读 union，两个原条目必须保持原有类型及文件身份，86 个路径必须指向原卷同一文件。大小用解压长度。该步骤没有提供 Preboot 卷或完整性服务。

```bash
python3 -I -B "$PORT/xnu26/prepare-cache.py" "$CACHE_JSON" "$NEW_BUILD"
python3 -I -B "$PORT/xnu26/verify_cold.py" "$SERIAL"
python3 -I -B "$PORT/xnu26/test_verify_cold.py" "$SERIAL" --reject "$WARM" --reject "$PANIC"
```

[日志判定](verify_cold.py)面向 `cpus=1 rd=md0 ufs=0 virtio_blk=1 loader_return_after=45 systrace=2 systrace_name=launchd trace_open=launchd` 的完整跟踪。检查首次查询、84 个文件的打开次序、首次映射、后续查询、五次进程快照、计时、回传长度和 panic。[负例](test_verify_cold.py)同时覆盖信号缺失、预加载及受损回传。成功仅表示特定冷起路径已复现。仍须单独检查启动任务、未实现的接口、Preboot、原版签名验证服务与退出。
