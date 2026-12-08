# fajita 原生墙纸分辨率

## 分辨率与历史证据

OnePlus 6T 面板是 `1080×2340`。已安装的 `r17j` 内核自带 `fbscale=2`，外部启动参数未覆盖它。`MiniIOMobileFramebuffer` 在该参数下向用户态报告 `750×1624`，对应 `375×812 @2x`。[内核显示参数](../xnu/files/iokit/Kernel/MiniIOMobileFramebuffer.cpp)

历史 `poster-r1` 诊断以 `750×1624 @2x` 进入 WindowServer。`CollectionsPoster` 两次申请 `1×1 BGRA`，`PosterBoard` 同一轮仍能申请全尺寸缓冲。`MiniIOSurface` 从调用者的属性表读到宽高，`alloc size too small` 分支调整分配量。该日志能把 `1×1` 追到扩展的分配请求，上游渲染状态和实际可见的 Canvas 仍需运行时关联。[IOSurface 宽高读取与分配](../xnu/files/iokit/Kernel/MiniIOSurface.cpp)

对本机 iOS 16.5（20F66）dyld 缓存的静态核对显示，`WKLogicalScreenClassString` 以 `%.0fw-%.0fh@%@x~%@` 格式构造类名，取 `UIScreen._referenceBounds`、`UIScreen.scale` 及设备类别，并包含 Display Zoom 分支。`DefaultWallpapers~iphone.plist` 的通用条目指向 `iOS_16~iphone.wallpaperCollection` 的 `7400`。该集合有 `375×812`、`393×852` 和 `430×932` 三个 `@3x` 资源。实际进程取到的类名须由新轮日志确认。

## 资源生成

```sh
python3 -I sysimage/wallpaper-variant.py "$DARWIN_WALLPAPER_ROOT" "$WALLPAPER_STAGE" --width 360 --height 780 --scale 3
python3 -I sysimage/wallpaper-variant-test.py
```

输入为本机已有的 `Library/Wallpaper`，输出为新目录。生成器检查默认与集合索引，优先使用精确尺寸，缺失时按逻辑宽高距离选取模板。`360×780 @3x` 选到 `375×812 @3x`。新变体沿用集合 UUID 和 `7400` 标识符，更新 `Wallpaper.plist` 的类名、三份 CAML 路径、文档尺寸、根及发布层边界、中心和总缩放。图像、遮罩、动画状态与动画内部坐标随模板保留，保留的图像引用逐项校验。[资源生成器](../sysimage/wallpaper-variant.py)

原生候选启动参数为 `fbwidth=0 fbheight=0 fbscale=3`。宽高为 `0` 时从面板取值，`fbscale=3` 覆盖已安装内核的 `2`。原生诊断需要观察拟用参数下的 `UIScreen` 参考坐标和类名。独立静态实验可显式加入 `wallpaper_freeze=1`，用于观察既有 SpringBoard PNG 路径。[显示参数](boot-args.md) · [SpringBoard 静态路径](../userland/src/inject_sb.c)

## 真机验收

2026-12-08 的 RAM-only R1 已实测 WindowServer 采用 `1080×2340 @3x`，`backboardd` 创建同尺寸 BGRA。该轮以 `buttons=0` 启动，`fg8998` 无法通过 `hakios_pmic_reader` 读取电量，约 34 秒触发主机停止。终态日志完整，DPU 和 GPU SMMU 恢复读回通过。

同日 R2 的系统卷完整上传，但最终命令行 `614 B` 超过 `607 B`。`battery=1` 会附加电量共享地址，必须计入长度。loader 在进入 XNU 前拒绝截断。R3 保留 R2 启动 flags，缩短诊断版本标签，离线重放已审计 loader 的命令行构造，验证前缀和拒绝分支。

R3 以 `buttons=1 buttons_steps=2` 发布只读 PMIC 接口，取得 100% SOC 与最高 36.5 °C 芯片样本，充电控制保持关闭。WindowServer 与 SpringBoard 分别报告 `1080×2340 @3x` 与 `360×780`。第 102 秒主屏壁纸可见，未启用静态壁纸覆盖。动态描述符出现 `7400`，采集到的 CollectionsPoster 分配未见 `1×1`。GPU 和 DPU 按时恢复。精确资源类及扩展最终提交画布尚未验明。

R3 仍有 PosterBoard 静态描述符、主屏配置、切换器快照、Proactive 推送错误，以及 `mobileassetd` 的 CoreTelephony 查找错误。当前只在 RAM `/private/var` 确认了 `PRBPosterExtensionDataStore` 的具体路径及 `.plist`、`.atx` 文件类型。真实持久化卷的缓存失效、换图与重启恢复仍待验证。[R3 证据](../../work/wallpaper-ram-native-20261208-r3/evidence.md)

R4 用同一内核与两份卷关闭自动解锁。第 100 秒锁屏帧保留时钟的轮廓，整帧 RGB 最大值为 2/255，墙纸区采样为零。采样前的 backboardd 日志报告非消隐与亮度系数 1。截图从 loader 的固定帧缓冲地址读取，同一地址出现在末次 DPU 活动槽日志，采样瞬间的选槽没有单独测量。动态描述符再次记录 `7400`，R3 的墙纸链异常仍在。需要观察 CoverSheet 的实际宿主图层、透明度、context 和提交状态。正式刷入未通过。[R4 证据](../../work/wallpaper-ram-native-20261208-r4/evidence.md)

R5 的三张缓冲截图显示完整锁屏墙纸，首次读回约在内核请求后 85 秒。SpringBoard 的锁屏宿主图层为 `360×780`、不透明度 1，包含非零远端 context 和 `1080×2340` 快照。R5 的末次翻页和恢复前地址均指向 slot 1，既有截图命令仍读取 slot 0。后续需对照两个缓冲，厘清 R4 暗帧和实体扫描输出的关系。本轮仍有配置、描述符、Proactive 与服务查找错误，准确资源选择和持久化尚待验证。[R5 证据](../../work/wallpaper-ram-native-20261208-r5/evidence.md)

R6 实测约第 89 秒 slot 0 仍是先前暗帧，slot 1 已显示壁纸。约第 103 秒两页均有锁屏墙纸，去除控件区域后的 21,240 个像素采样逐点一致。两次取样相隔约 0.34 秒。已确认固定首地址会漏掉另一页的出图，R4 当时实体屏的活动槽仍无法从旧截图回溯。后续应以两页和翻页记录共同验收锁屏。准确资源路径、实际持久卷的缓存失效及换图后的重启恢复待验证。[R6 真机证据](../../work/wallpaper-ram-native-20261208-r6/evidence.md)

R7 因复用锁定 `rmi4=0` 的 R6 loader 却传入 `rmi4=1`，被禁写 loader 在进入 XNU 前安全拒绝（`not-started 0 0`，零写入）。R8 对齐 R6 参数策略并注入独立探针 `libwp_probe.dylib`，满 120 秒正常返回 `returned 1442042 0`（GPU/DPU 交还 PASS，100% SOC，最高 39.1 °C），约 102 秒两页均显示锁屏壁纸。三进程（`PosterBoard[115]`、`CollectionsPoster[123]`、`CollectionsPoster[145]`）均实测 `WKLogicalScreenClassString()='375w-812h@3x~iphone'`，证明 `fbwidth=0 fbheight=0 fbscale=3` 下 WallpaperKit 直接命中原厂已有 `@3x` 变体，旧 `r17j` 失效主因系内置 `fbscale=2` 导致 `@2x` 类名缺失。R10 以新禁写 loader 证实手机现役原盘 `system-enriched-r17g.apfs` 无需修改即可在 80 秒（slot 0）与 103 秒（双页）出图，实体屏目测确认彩色壁纸。[R7 证据](../../work/wallpaper-ram-native-20261208-r7/evidence.md) · [R8 真机证据](../../work/wallpaper-ram-native-20261208-r8/evidence.md) · [R10 真机证据](../../work/wallpaper-ram-native-20261208-r10/evidence.md)

持久化验证方面，`r17k`/`r17l` 仅刷 `boot_a` 后仍黑底且图标偏小；75 秒持久化 `/private/var` 抓包（[final-log-var-wp.txt](../../work/diag-var-wallpaper-20261208/final-log-var-wp.txt)）定位两处根因：① 持久化 `systemgroup.com.apple.mobilegestaltcache/Library/Caches` 残留旧 `scale=2`，导致 `backboardd` 报 `MG scale:2`（`1080×2340 @2x`）与 `CollectionsPoster` 退回 `375w-812h@2x~iphone`；② `PosterBoard` 缺 `ca_metallib` 触发 `ogl-metal.mm:3308` `SIGABRT`。`r17m` 在 `hakios.cache_migrate.h` 升级 `-m4` 清理 MobileGestalt 与壁纸缓存，并在 `inject.c` + `/etc/inject.conf` 为 `PosterBoard` 启用 `watch_metallib_lookups()`；刷入 `boot_a` 并逐字节读回验证后，用户真机验收确认原生 `@3x` 比例正常、锁屏与桌面壁纸均正常显示，「设置 → 墙纸 → 添加新墙纸」画廊仍为空白无法换图。[r17m 结果](../../work/fajita-r17-package-20261207/flash-r17m/result.json)
