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

离线生成与 APFS 内容验证已经通过。新轮次需要从启动日志确认 `mobileassetd.v2` 注册成功，记录 WallpaperKit 请求的类名、Collection / Poster 配置、`CollectionsPoster` 的 surface 尺寸及最终提交帧。锁屏与主屏的可见结果、改图与重启后恢复、触控及 GPU 回归需要真机证据。先记录持久化墙纸目录与缓存的实际路径、类型及失效条件，再判断是否需要迁移。
