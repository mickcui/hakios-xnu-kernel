# Fajita command-mode 显示诊断（第一轮）

2026-11-09：用户报告 Metal 已流畅到约 60 FPS、壁纸正常，快速左右滑动出现贯穿黑横带和斜切。本轮仅加观测，不改 TE、固定延时、GPU shader、buffer 复用或完成通知策略。**两轮RAM-only实测已完成：活动PP0 external TE=0、Tearcheck关闭、autorefresh开启。症状完整根因尚未确定，未完成五分钟验收。**

## 持久化 r7

2026-12-06，用户确认持久化启动后，滑动桌面和卡片时均可见闪烁。左右上角首次下拉均需等待才显示，第二次稍有改善。此前 M2 的目测结论只适用于当时的 RAM 配置。

[r7 构建脚本](../../work/install-20261206/build_kernel_r7.sh)启用了 `fb_flip=2 fb_source_lease=1`，打包时却调用另一工作树的 mkpayload 默认版本生成逻辑。已核对 XNUP 条目和归档槽读回，实际 `kernel.ver=2.3.4-hakios-darwin22.5-g0fc680f7` 缺少 SoC。[flipInit](../xnu/files/iokit/Kernel/MiniIOMobileFramebuffer.cpp) 要求版本含 `-sdm845-` 才检查 DPU 布局并启用双缓冲。因此 r7 无法进入此前消除滑动闪烁的翻页路径。其对本轮肉眼闪烁的贡献待实测。

[离线重包脚本](../../work/install-r7-triage-20261206/repack_display.py)使用 r7 实际构建配置生成版本，并显式传给 mkpayload。先用旧版本逐字节复现原镜像，再以相同内核、loader、ramdisk 和 cmdline 生成 [r7-display 安装候选](../../work/install-r7-triage-20261206/hakios-fajita-install-r7-display.img)。[重包记录](../../work/install-r7-triage-20261206/repack.log)含哈希和退出码。后续打包须从匹配的构建配置传入版本并检查最终 XNUP 条目。下一轮经授权的 RAM 复测应使用独立 RAM 配套，核对 `fbflip: enabled`、递增的 flips、timeouts 及同一滑动场景的目测。

下拉卡顿【待核】。r6 日志在 74.536 s 和 89.630 s 分别采到 257 和 710 MHz，没有手势时间戳。当前 [DCVS 实现](../drivers/gpu/hakios.adreno.c)每 100 ms 检查输入与提交量，触摸本身也不保证直接升至最高档。复测时标记左右两侧第一次和重复下拉，将触摸上报、首个 CA 提交、GPU 完成与首次可见翻页对齐；若停顿在提交前，再查着色器缓存命中和管线创建耗时。[r6 日志](../../work/install-20261206/diag-r6/final-log-r6.txt)

## 当前确定的事实

12 月 5 日 GPU #6 真机测试后，用户确认操作手机时肉眼可见界面闪烁、黑色横条。此反馈确认了物理屏幕症状，未说明第三行文字是否被截断。该轮上传 12 份 live 日志并在第 145、178、209 秒截图；没有记录肉眼看到黑条的时刻，无法与 USB 上传、CPU 拷贝或 DPU 读帧逐次对应。后续对照应覆盖相同手势下无日志/截图上传的区间，用外部相机记录屏幕，并保留内核运行期健康保护。

- `MiniIOMobileFramebuffer` 把 IOSurface 用 CPU 缩放/复制到同一块 boot framebuffer；不是由它交替提交两个 DPU scanout buffer。已有 `tl: v ... done` 是 CPU 复制完成，不是 DPU tx-complete。
- 现有 `fb_beam` 读 video-mode INTF；command-mode PP 诊断不接入它的调度逻辑。既有 fb_hz/fb_beat/fb_filter/fb_threads 等不变。
- 原生 Metal queue 有 GPU fence waiter。日志的 `0 waits for completion` 只统计客户端方法，不表示全链路没等待 GPU。
- `metal_defer=1` 的 commit 可在实际 GPU 提交前返回；CA 插件随后交付 scheduled 通知。若 CA 的 SwapEnd 依赖该通知，可能读到旧 surface fence；这是待验证假设，不是既定根因。
- `surface->drawn` 是最后引用该 surface 的 submission，读和写都可能更新；变化只证明再次引用，不单独证明覆盖。持有 surface 对象也不等于锁住像素禁止写入。
- 旧日志 `223453/224913/225731-run.log` 没有明确 GPU 超时/恢复或显示等待 500 ms 失败的记录。这不排除毫秒级竞态，也不能证明 TE 正确。

## fajita Metal 参数（GPU #4）

`devices/fajita/metal.args` 的有效行是 `bootcpu=7 cpus=8 fb_hz=60 fb_threads=3`。60 Hz 是软件复制节拍。11 月 9 日 `logs/221106-run.log` 里，10 份 PP0 配置均为 tear=0、sync=0x80088、autorefresh=0x80000001，路由和动态读数见下文。PP0 行计数可作只读观察。现有 `panelInterface()` 只为 SC7280 自动选 INTF；通用 benchmark 虽附加 `fb_measure=1`，fajita 在未填 `fb_intf` 时会在映射 MMIO 前返回。不要把 PP0 地址填入 INTF 参数。

## RAM-only 着色器种子（GPU #5，离线准备 2026-12-05）

适用后端是 `METAL_PLUGIN=ca` 的 hakios-metal AIR → ir3 绘制 stage。原有 `metal-cache-seed.sh` 从持久化 var_store 取数据；这里使用同版本的手机编译器在运行负载时自然预热，随 RAM 会话日志取回已编译 stage，再随独立诊断镜像带入下一轮。主机直接运行 `sweep` 缺少目标编译器 build key、相同 ABI 和 CA 运行时特化参数。种子保留原始文件名；构建标识、Stage/Kernel 布局、A630 芯片表、AIR、函数常量、IBO base 和已知 buffer 内容都参与键计算。

1. 在独立 WSL 构建副本准备冷组，使用本轮编译器重建 Metal 静态库和 CA 插件，确认 `userland/hakios-metal-cache` 为空或不存在。沿用相同 metallib 和工作负载。构建时设置 `METAL_RAM_EXPORT=1`；复制该负载的 `rc.jobs` 到独立文件，在所需手势和稳定等待之后追加一行 `/redwood/bin/metal_ram_export db`，由 `RC_JOBS` 指定这份文件。插件的写目录是 `/private/var/db/hakios-metal-cache`，若实际使用 tmp 回退目录则参数为 `tmp`。工具要求目录位于 ramfs，仅导出名称为 32 位小写十六进制并以 `.stage` 结尾的普通 HMCS 文件，跳过未发布的临时文件。按单文件 1 MiB、最多 1024 项、归档 16 MiB、压缩后 2 MiB 限界，超限或读取失败时退出。
2. 后续每轮真机均须重新确认冷启动和 RAM-only loader。沿用 `ufs=0` 及既有健康门控，命令行省略全部 `var_*` 和 `ufs_write` 参数。归档通过 demo job 的控制台输出，在本地保留该轮独立的主日志和定期 live 副本。按每 192 字节压缩数据间隔 10 ms 及实际日志吞吐，给导出留足有限运行时间。缺块会使还原失败。日志内有编译产物，仅留在本地。
3. 在独立暖组构建副本的主仓根目录执行以下**离线**命令，输入文件均来自同一可信冷组轮次。输出目录须尚不存在。工具验证分块重叠、长度、压缩流、SHA-256 以及每项文件名和 HMCS 标识；验证成功后一次发布目录。摘要用于验证传输完整性，不能验证日志来源。

   ```sh
   python3 -I tools/metal-ram-seed.py --out userland/hakios-metal-cache \
       "$cold_log" "$cold_log".live.*
   ```

   只传实际存在的文件；若采集工具还保留无编号的 `.live`，一并传入。现有 `userland/build.sh` 将 stage 打入 `/redwood/share/hakios-metal-cache`。比较两组时复用同一内核、Metal 插件和 system，核对哈希及打包位置；冷暖 root 的受控差异是 seed。导出任务排在首帧及测量窗口后。采集轮若专用于导出，则另备相同工作负载的冷/暖计时组。
4. 暖组用全新 RAM var：编译器先查本轮可写缓存，再查只读 seed，未命中则正常编译。日志的 `first read-only stage seed hit` 应与 backboardd PID、A630 芯片表 0x06030000 对应（历史设备 ID 为 0x06030001）。保存同一时间基准下的首次 framebuffer 显示、相同手势的帧间隔与错误计数；插件 `presented=0` 不适合作为首帧标记。历史 `223453` 轮约 121 s 仅作参考。本次主机使用构造的 stage 验证编解码、跨特化/芯片 miss 与不完整输入拒绝；目标编译、真实导出、命中覆盖率和首帧收益待验。

## 第三行标签和 GLES sb3（GPU #6，2026-12-05 复核旧证据）

12 月 5 日 21:25（北京时间）第三行标签轮完成原厂 fastboot 预检。设备已解锁，8 项主机文件哈希匹配。两次电压读取为 4198 和 4199 mV，原厂仅另报 `battery-soc-ok:yes`，未给出其阈值、电量百分比或最高芯片温度。此时尚未启动 RAM-only loader，面板观察待测。见 `work/gpu6-label-phone-20261205T131757Z/usb-20261205T132531Z/` 的 `enumeration.json`、`stock.json` 和 `health-fields.json`。

随后以 12 月 2 日 GPU r2 内核和已有 Metal root/system 单次运行 240 秒。原厂 USB 切换时首次枚举给出临时问号序列号，脚本在上传前停下；只读复核唯一 `xnuloader`、`ram-only=1`、`result=idle` 后从该 loader 继续。全轮各执行一次 RAM boot 和内核运行。运行期间实测电量 84%、21 个温度传感器的采样峰值 47.2℃。充电器已连接，内核低电量保护报告等待，主机另行检查已采集的读数。终态 `returned 1441823 0`，12 份 live 日志及终态日志未检出 panic 标记。稳定内核、配置、Metal root/system 四项 SHA-256 均与启动前相符。

同轮第 145 秒截图为设置页。第 178、209 秒的主屏截图中 TV、Podcasts、App Store、Maps 均可读；前一张的整宽标签带（y=1490–1529，172800 个 BGRX 字节）与后一张上移 32 行的同一区域完全匹配。第二行在两张图中分别出现重影和缺字。物理面板是否同时出现上述现象仍待现场反馈。本轮仅运行 Metal 基线，新 seed 与 GLES 探针的目标验证待办。原始证据在 `work/gpu6-label-phone-20261205T131757Z/kernel-collection/` 的 `screen-178.png`、`screen-209.png`、`label-pixels.json`、`terminal.raw`、`verification.json`。

**12 月 5 日原始像素复核。** 三张 PNG 的 RGB 通道均与各自的 USB BGRX 原始数据完全一致。两张主屏图的共同断点位于第 5 MiB 后的像素 (680, 1213)，落在一条扫描行中间。第 178 秒图中，该点前后各 138240 字节（32 行长度，含 256 种字节值）完全相同，第 9 MiB 也重复了 32 行。第 209 秒图中，同一断点两边分别与第 178 秒图的 −32、+32 行匹配。另用 11 月同布局 `metal-nogmem-shots/after.png` 的局部区域对齐：第 178 秒两侧的唯一偏移是 −256、−288 行（重复 32 行）；第 209 秒是 −288、−256 行（跳过 32 行）。参照图仅用到同一 USB 块内的两个相邻区域。复算命令为工作区 `.venv/Scripts/python.exe -I work/gpu6-label-phone-20261205T131757Z/analyze-screens.py`，数值见该轮 `kernel-collection/usb-seams.json`。

**采集机制。** 本轮冻结的 `work/loader-timeline-20261109/ramonly.pp.c` 将活动 framebuffer 地址直接暂存后以 1 MiB 分块上传。两张主屏图的 USB 上传分别耗时 0.294、0.297 秒。第 145、209 秒图底部有 `[oosexgang] 82%`。从本轮启动镜像解压的 U-Boot 与 fajita 预置二进制逐字节相同，内含 `[oosexgang]   %llu%%`。U-Boot 手册记录了 USB 上传期间向屏幕打印传输进度。推断进度输出滚动了共享 framebuffer，渲染端又可能重画主屏，分块读取把不同时刻的内容拼接到一张图里。断点和重复/跳行有像素证据；各次控制台写入、重画与面板扫描先后顺序尚无同步观测。区分采集干扰和独立面板异常，可在同一静止主屏用外部相机连续覆盖无 USB 采集与截图上传两个区间。参见 [U-Boot 屏幕状态输出](u-boot.md#what-the-screen-says)。

11 月 8 日的三轮提供了以下对照。时间戳与截图内容同用；主日志中的统计按实际采样窗口计数。

| 轮次 | 渲染与参数 | 画面和证据 |
|---|---|---|
| `223453` | A630 Metal，`fbscale=2`，38 个 FPS 窗口里 25 个报告非零 GMEM passes | `logs/fajita-metal-223453-after.png` 的第三行四个名字只剩上部；下方已有 loader 控制台文字 |
| `224913` | A630 Metal，`fbscale=2 metal_gmem_draws=0`，36 个窗口均为 0.0 GMEM passes | `logs/metal-nogmem-shots/3.png` 能读出 TV、Podcasts、App Store、Maps；同目录 `after.png` 在标签处截断 |
| `225731` | A630 Metal，原生渲染尺寸，`metal_gmem_draws=0`，39 个窗口均为 0.0 | `logs/metal-native-shots/after.png` 的壁纸有色，标签处仍有横向断面 |

`xnuloader/loader.c` 的 `oem screenshot` 暂存活动 framebuffer 指针，`upload` 每次取最多 1 MiB。fajita 的 BGRX stride 为 4320，第五块之后的首像素位于 **x=680、y=1213**（从 0 计）。在 `224913` 同轮图中，以该像素为界，前 32 行长度的全部 RGB 字节与运行中截图的 +288 行唯一匹配，后 64 行长度与 +320 行唯一匹配。偏移在同一行内部切换，跨过了 32 行画面内容。这定位了该结束截图的断面；同轮运行中第三行标签确实画全。推断上传期间画面随控制台滚动。物理屏幕是否曾在运行中独立出现标签缺失仍【待核】。可从主仓复算两段哈希和偏移：

```sh
python3 -I tools/fajita-label-compare.py logs/metal-nogmem-shots/3.png logs/metal-nogmem-shots/after.png
```

GLES 证据来自另一条路径：`logs/123427-run.log:2095` 记录 FD630 GLES 3.2，8666 行明确拒绝 function 40 “sb3”。在 `userland/src/inject.c` 中，`my_function_supported` 检查 CA GLESContext 的函数表；40 对应单遍四采样模糊，现有 `glsb3=1` 是为匹配的 QuartzCore 版本补四点等权片元源码的实验开关。`eagl.c` 的无程序 fallback 与 CA 查 shader 表的分支不同。没有源码时单用 `glyes=40` 会错误报告支持，已有项目记录显示会使 WindowServer 重启。fajita 尚无该补源开关的成功验收，设备默认值未开启它。

本轮在既有 `glsb3=1` 实验路径加入 `GLES sb3 query: renderer support=0/1 before override`。只有 CA 真正查询 40 才记录，每种返回值至多一次；主机用模拟 CA 上下文核对了原始返回值与现有覆盖值。后续对照应使用相同 GLES 镜像和 app switcher 模糊场景，分别记录查询、补源、编译/绘制、拒绝、进程重启和可见差异。“已给 shader”及“支持查询为 1”均不足以验收视觉效果。

标签的物理判别可在相同静止主屏同时保留物理照片、运行中截图，以及现有 `rec_secs` 录到的源 IOSurface 帧，并记录 `record()` 实际覆盖的图层。

## 诊断开关

默认全部关闭。只在 `fb_pp_diag=1` 且 `hakios_kver` 含 `-sdm845-`、已有图形帧时启用 MMIO。尚未确认目标块上电、时钟和映射可访问时**不要启用**；时间门控和机型字符串不是电源状态证明。本补丁不会打开显示时钟或解除复位。

| 参数 | 默认 | 含义 |
|---|---:|---|
| `fb_pp_diag` | 0 | 1 开启 SDM845 只读快照；其他值不启用 MMIO |
| `fb_pp_start` | 60 | 驱动启动后多少秒开始诊断，不是显示延时 |
| `fb_pp_secs` | 300 | 采集窗口秒数，1–600，越界回退300 |
| `fb_pp_every` | 60 | 每 N 帧打印，1–600，越界回退60；另打印首8帧和最多16次异常 |
| `gpu_log` | 原值 | 既有开关；启用时额外输出实际 submission 的 surface ID/fence/BO flags/时间 |

示例附加参数（**不是可直接启动的命令，上机门控见后文**）：

```text
fb_pp_diag=1 fb_pp_start=60 fb_pp_secs=300 fb_pp_every=60
```

对短时 deferred/fence 竞态可另做 `fb_pp_every=1`、短窗口和 `gpu_log=1` 的采集。不要把逐帧日志负载下的性能当验收结果；不为了观察而更改 metal_defer、GMEM、分辨率或固定延时。

窗口按驱动启动计时，只有 show() 到来时才采样/打印结束信息；如果编译 shader 导致首帧很晚，或最后没有新 swap，窗口可能没有记录或缺少 end 标记。保留完整启动参数和日志，不能把缺失当成功。

## 记录内容与解释

`fbdiag: config`：PP0–3 的 tearcheck、vsync config、height、init、threshold、start、RD IRQ 行阈值、WRCOUNT 配置、autorefresh。

- `PP_SYNC_CONFIG_VSYNC[19]`：counter enable。
- **`[20]`：external TE 连接使能**。这个位为1不是收到外部边沿的证据。
- PP `+0x014` 高16位为 RD frame，低16位为 RD line；PP `+0x02c` 低16位为 WR line。
- `+0x00c` WRCOUNT 和 `+0x020` RD_PTR_IRQ 是配置，不能当实时计数/指针。

`fbdiag: ctl/route`：CTL0–4 TOP/START/FLUSH、LM0/1/2/5 的 LAYER/EXT/EXT2/EXT3。LM0/1/2/5 对应 PP0/1/2/3。**不预设 PP0 活跃**。TOP 接口编码2是 INTF1/DSI0，bit17是 command mode。LM5 LAYER 的偏移为0x24，不是0x14。单独 BORDER_OUT(bit24) 不能当活动像素源；静态路由仅为候选，还要看动态计数。

`fbdiag: sample/pp`：每次 CPU 复制前后，记录两组 IRQ STATUS/ENABLE、CTL_START、四个 PP 的 RD frame/line、WR line，以及采样开始/结束时间。不是同时锁存的原子快照。

- STATUS `MDP+0x014`：PP DONE bits8–11，PP RDPTR bits12–15。
- STATUS `MDP+0x00c`：CTL START bits9–13。
- `kickoff_latched/done_latched/rd_latched` 都只是锁存位。反复为1不能数成多个事件，无法将其配对到当前 swap。
- 首轮不清 IRQ、不改 ENABLE、不触发 PREPARE/FLUSH/START，不照搬会清 IRQ 的 Linux helper。
- RD frame 前进仅证明这个计数器在变化，不能单凭此算面板成功帧数或外部 TE 次数。

`fbdiag: frame/surface`：enqueue 时的 drawn、等待前/CPU复制前/复制后的 GPU 快照，字段顺序均为：

```text
drawn, submitted, completed, faults, ready
```

其中 `completed` 是 GPU scratch fence 内存字，读取复用原有 cache maintenance，不调用 wait/reap/recovery，不写 MMIO。`ready=0` 是未知，不是成功。A630 recovery 可以人为推进完成字，所以 faults 必须一起解释。

- `queued != wait.drawn`：排队后又有 GPU 引用，未必错误。
- `wait.drawn != copy.drawn`：等待前与实际复制前的目标变了，应检查是否等了旧 fence。
- `copy.drawn != end.drawn`：复制窗口内有新引用，需要用 submit flags/上下文区分读和写。
- `pending_mask != 0`：在复制前观察到有效 GPU 的 completed 落后于 surface drawn，值得优先定位，但采样会扰动时序。
- `timeout_mask != 0`：原来的 500 ms 等待返回失败。本轮保留原来“仍显示”的行为并记录，**没有暗中修复超时策略**。
- `cpu_done` 明确不是 Frame Done。日志打印发生在 CPU 复制结束后，但仍会增加下一帧的工作量。

当前快照覆盖正常 show()，不覆盖 settle() 的每次补绘、所有客户端 CPU 写入、每个 helper 的逐行时序，也不能发现未经过内核提交桥的写入。若证据仍不够，下一轮应按缺口补采样，不从零异常推导无竞态。

## 地址与 Linux 对照

MDSS=0x0ae00000，MDP=0x0ae01000。PP0–3：0x0ae71000/71800/72000/72800；CTL0–4：0x0ae02000 起，每项0x200。

依据 Linux v6.6：

- https://github.com/torvalds/linux/blob/v6.6/drivers/gpu/drm/msm/disp/dpu1/dpu_hw_pingpong.c
- https://github.com/torvalds/linux/blob/v6.6/drivers/gpu/drm/msm/disp/dpu1/dpu_encoder_phys_cmd.c
- https://github.com/torvalds/linux/blob/v6.6/drivers/gpu/drm/msm/disp/dpu1/dpu_hw_ctl.c
- https://github.com/torvalds/linux/blob/v6.6/drivers/gpu/drm/msm/disp/dpu1/dpu_hw_interrupts.c
- https://github.com/torvalds/linux/blob/v6.6/drivers/gpu/drm/msm/disp/dpu1/catalog/dpu_4_0_sdm845.h

Linux command-mode 的软件拥有提交链：等待前一次 PP_DONE，按需要停 autorefresh/重连 external TE，设置 FLUSH，触发 START，分别处理 CTL_START、PP_RDPTR、PP_DONE。现有 HakiOS 显示拷贝没有这条所有权链，不能把 Linux 写寄存器序列直接复制到诊断补丁。

## 构建与离线验证

- 主工作目录 `work/build-display-diag.sh`：备份 WSL 源文件/稳定内核，校验 applied tree 与源一致后只同步本轮六个 C/C++/头文件，单独输出诊断内核，不替换 Windows 或 WSL 的 `hakios-kernel`。
- 首轮内核：`hakios-kernel-ppdiag-20261109-r2`；补采内核：`hakios-kernel-ppdiag-20261109-r3`（构建结果见 FAJITA-PLAN.md）。
- XNU 构建仍有已有的 kext symbol-set 检查失败，工程的 `make-kernel.sh --judge` 将其与真正编译/链接错误分开；不能称原始 make 为零错误。
- `tools/fajita-display-diag.py --self-test`：7项，包括 fence wrap、unknown GPU、fault history、sticky IRQ、截断日志。
- `tools/boot-args-test.py` 和 `tools/boot-args.py --check`：参数目录回归。

```text
../.venv/Scripts/python -I tools/fajita-display-diag.py logs/NAME-run.log
```

工具只做日志摘要，不自动判根因、活动 PP 或五分钟通过。没有诊断帧/有坏行会返回非零。

## 零分区写入门控：独立 RAM-only loader

普通构建的 write_logs() 仍会写 logdump，因此不能拿普通 loader.efi 做本轮测试。2026-11-09 用户授权后新增独立的 `LOADER_RAM_ONLY=1` 构建，**稳定 loader.efi 原件保持不变**。

诊断构建：

- `write_logs()` 只调用 `compose_logs()`，USB staged log 保留；分区查找、写、flush与回读验证代码不进入诊断构建。
- `block_poll()` 拒绝所有非READ操作（包括WRITE、WRITE_FAST、FLUSH、未知op），返回EFI_ACCESS_DENIED；底层write/flush调用被条件编译移除。
- 不开放UFS共享块服务/native DMA区域/写能力；拒绝storage/root重定向/remoteproc参数、重复参数中的危险项与歧义空白，命令行会截断时拒绝引导。测试使用明确的 `ufs=0`。
- `getvar ram-only` 返回1，banner标明RAM-only。它不是对任意恶意内核的沙箱，只配合已审查的诊断内核和RAM系统镜像使用。
- `xl` 新增 `XL_KERNEL`（显式文件不存在即失败）和 `XL_RAM_ONLY=1`（必须已运行有ram-only=1标识的loader，不自动启动普通loader），不需替换稳定内核。

文件位于主工作目录 `work/loader-ramonly-20261109/`：

- `loader-ramonly.efi` SHA256 `280620b229ca863e933aceb6bd7883ab9e689602f785a91e94383f78539e5610`
- `fajita-ramonly.img` SHA256 `afca9d4e04e4e7742d0ee75106ae50ad01d09b3726c2975a8fb7b237c9dfb26e`
- `build.sha256`、`test.log`、两种构建的预处理源码用于追溯。

`work/build-ramonly-loader.sh`只做本地构建/打包，输出目录必须不存在。`tools/ramonly-loader-test.py`测试实际提取的write_logs/block_poll函数：25种参数、10种写/flush/未知op拒绝、正常读/错误读/重复请求、USB日志拼接，另有11种xl模拟设备门控。预处理检查确认诊断构建无firmware write/flush调用，普通构建作为负对照仍有；两种分支均经编译检查。U-Boot二进制与本机已构建版本哈希一致，其配置ENV_IS_NOWHERE且未启用BOOTCOUNT_LIMIT，RAM引导env没有saveenv操作。

用户已确认冷启动进入fastboot、电量≥20%、温度正常；只读getvar验证unlocked=yes、槽b、电压4290mV。已通过单次fastboot boot启动该诊断镜像，并实测product=xnuloader、ram-only=1、version=0.5。稳定Metal系统镜像已上传RAM；首轮240秒内核采集已启动，结果见FAJITA-PLAN.md，不能把引导成功当成TE验收通过。

稳定文件校验清单在主工作目录 `work/display-diag-stable-20261109.sha256`；内核/loader/root/system 稳定文件均已核验未变。不得调用flash/erase/set_active/安装工具。

## 首轮实机结果与日志保留修正

2026-11-09，`logs/215449-run.log`：240秒正常返回。窗口计数3310帧，0个layer等待超时，3151个layer观测到引用fence改变，525个layer在复制前观察到GPU fence尚未完成。故障计数采样为0；未见panic或GPU恢复，日志所见最高69.4℃，电量100%。用户尚未反馈黑带的具体时刻，不能直接给出症状因果结论。

具体样本swap921（日志24539行起）：queued/wait.drawn=1119，copy.drawn=1121、completed=1120，end.drawn/completed=1121。说明等待阶段对应的引用fence与复制前已不同；不能将引用变化直接当成GPU写入，也不能排除fence在采样后、实际复制前已完成，仍需更精细关联。

PP0的RD line在4–2300间变化，PP1–3的读数为0，支持PP0活动的线索；全部回收样本RD frame高16位=0、WR line=0。IRQ状态为0x101100/0x200、enable两组为0；这不是刷新完成计数。

**TE配置仍未确认**：一次性config/route日志未保留到最终IOLog环形缓冲；全部21份live日志都没有fbdiag，不能靠增加USB拉取频率解决。r3将原来的配置dump提取为同一只读函数，启动、每300帧、窗口结束时重复记录，以保住最新配置。不修改TE/IRQ/CTL寄存器或显示策略。

补采内核 `hakios-kernel-ppdiag-20261109-r3`：SHA256 `d253ffc9b304b30f25109132ef7110c2c341acf0f3886bd55b0d0dc24129f46b`。已经构建并在用户再次冷启动确认后完成补采。第一轮xl关于“已跑过内核”的提示来自手工fastboot boot后未清理宿主旧`.ran`标记；该轮实际先只读确认原厂product=sdm845，再boot新loader，仅启动一次内核。

## 第二轮：TE配置已核实

`logs/221106-run.log`，180秒正常返回。回收的10份完整PP0配置完全一致（包括诊断窗口结束时的记录）：

| 项目 | 读数 | 结论 |
|---|---|---|
| CTL0 TOP | `0x20020` | command mode，INTF1/DSI0 |
| CTL0 LM0 LAYER | `0x1000005`，EXT/EXT2/EXT3=0 | 有像素源路由；其他所查LM/CTL无对应路由 |
| PP0 TEAR_CHECK_EN | `0` | Tearcheck关闭 |
| PP0 SYNC_CONFIG_VSYNC | `0x80088` | counter bit19=1，**external TE bit20=0** |
| PP0 AUTOREFRESH_CONFIG | `0x80000001` | 自动刷新开启，配置frame_count=1，不是累计完成一帧 |
| PP0 height/init | `0x955 / 0` | 原始配置，不将其直接当面板时序测量 |
| PP0 RD line | 样本范围8–2389 | 计数活动；PP1–3读数全0 |

证据：日志26566–26595行；配置解码再次核对Linux v6.6 `dpu_hw_pingpong.c` 的 enable_te、connect_external_te、autorefresh 读写实现。

**本轮活动通路为CTL0→LM0→PP0→DSI0。该PP0没有启用面板外部TE的Tearcheck同步，开启了硬件autorefresh；HakiOS仍按软件节拍复制同一boot framebuffer，不是每个软件帧都触发一次CTL_START。** 未测量TE物理波形，因此不说“面板不输出TE”。也未据此将黑带/斜切的完整根因定案。

第二轮诊断窗口3087帧、timeout_layers=0、changed_layers=2892、pending_layers=435；这仍是引用/完成状态的观测，不能把每次引用变化都当GPU写覆盖。faults采样0，无明确panic/恢复日志；最高记录温度67.4℃、SOC100%。稳定内核/loader/root/system五个文件最终SHA256均与保留清单一致。没有实现显示修复，没有五分钟连续滑动的视觉验收。

后续应分别验证：surface在等待后至复制期间的GPU再引用/写入；CPU改写与DPU读取同址buffer的生命周期；安全接入外部TE/Frame Done所需的完整前置条件。不能未经验证直接置bit20或开启Tearcheck，更不能把此操作当作已验证修复。

## 后续实验与验收

1. RAM-only loader 安全门控通过；确认设备已解锁、电量至少20%、温度不超过95℃、相关显示块可安全读取。用户确认物理冷启动到 fastboot 后，才进行单次 RAM boot。
2. 保持当前稳定画质与时序参数，先采集静止/慢滑/快滑三个区间，同时记录肉眼或外部视频中的黑带、斜切时间。若用过 mi8rp_hold，每次会话前物理冷重启。
3. 从 CTL 路由和 PP 动态状态确认候选/活动通路，检查 external TE 配置与计数；结合 submit→surface→swap 时间线分辨 GPU 未完成、再次引用、CPU/DPU 同址竞争。证据不足时保持未定因。
4. 根因明确后只修该机制，不顺手调整 Shader/延时或其他渲染配置。
5. 修复镜像连续左右滑动300秒，要求无撕裂、无黑带、无斜切，统计呈现间隔和 FPS、GPU faults/timeout。关闭重日志后另做近60 FPS性能验收；仅 CPU 复制 FPS 或截图不算物理面板验收。

## 后续图形与显示适配计划（M1–M5，参考 K90 annibale，2026-12-05）

本节结合参考仓 `iola1999/hackios-redmi-k90-annibale`（只读浅克隆于工作区 `work/ref-k90-annibale/`）的图形与显示实践，按“可借鉴度 × fajita 现有进度”排定下一阶段适配顺序。本节为文档规划，不代表已完成硬件实现或真机验收；未核实寄存器/协议细节标【待核】。

### 优先级总览

| 阶段 | 任务 | 可借鉴度 | fajita 当前进度 | 核心目标 |
|---|---|---:|---|---|
| **M1** | GPU #5：RAM-only 着色器种子 | 高 | **已完成（2026-12-05 真机冷/暖对照通过）**：导出 88 个真实 A630 `.stage`（341,454 B），暖组 20 s 内命中 `pid 13 / chip table 0x6030000`，`backboardd` 15 s/20 s CPU 由 98%/58% 降至 <17%/<12%，`swap 1/2` 提前至 `live-020`，手势峰值 57 vs 47 FPS，0 panic、`SMMU restoration PASS`。证据 `work/gpu5-seed-20261205/`、`work/gpu5-cold-phone-20261205/`、`work/gpu5-warm-phone-20261205/` | 压缩冷启动编译峰值，为 M2–M5 提速 |
| **M2** | T2.3：`splash@9d400000` 命令模式双缓冲翻页（`fb_flip=2`）+ 干净帧录制 | **极高** | **已完成（2026-12-06 源/目标双端闭环真机通过）**：`hakios-kernel-fbflip-r1`（`9590f2b2…`）在 `fb_source_lease=1 fb_flip=2 fb_beat=0` 下单轮 180 s RAM-only（`work/fbflip-lease-phone-20261206/`）实测 `sourcelease` 2247/2246 零违规（367 次阻塞放行）、`fbflip` 2248 flips 零超时（`wait_max_us=15062 us`）、0 panic、`SMMU restoration PASS`，**用户肉眼确认闪烁与黑色横条消失** | 消除 CPU 写与 DPU `autorefresh` 读同址竞争（闪烁/黑横条/偶发撕裂） |
| **M3** | 屏幕亮度控制（`AppleARMBacklight` + DSI0 TPG FIFO 发 DCS `0x51`） | 高 | **部分完成（2026-12-06 真机实测通过“设置”滑块）**：`work/fbdcs-20261206/hakios-kernel-fbdcs-r1` + `root-fbdcs-warm.apfs` 在 `fb_dcs=2`（splash 末尾 `0x9f7ff000` 命令 DMA + `inject.c` `BrightnessSystem` 桥接 `kern.hakios_brightness`）下 180 s RAM-only（`work/fbdcs-phone-20261206/`）实测捕获 `level=254→190→178→145→134→111` 全部 `dma=ok status=0 ack=0`，0 panic、`SMMU restoration PASS`；**用户确认“设置 → 显示与亮度”物理调光有效，下拉控制中心滑块暂未接通（待后续补齐）** | 打通 iOS 16.5 设置/控制中心真实 OLED 调光 |
| **M4** | 面板拷贝减负（`fb_rows` 四路标量 FNV + `fb_beat=0`） | 高 | **已完成（2026-12-06 R3 真机通过，待目测无残影确认）**：`work/m4m5-20261206/hakios-kernel-m4m5-r2`（`7d6ccb92…`）在 180 s RAM-only（`work/m4m5-r2-phone-20261206/`）实测 `fbrows: frames=2453 skipped=139 partial=1780 full=534 hash_skipped=220 avg_rows=1128 key_chg=73 catchup=106 span=135`（72.6% 局部更新，平均拷贝行数 -51.8%，轻载 `driver_us` 由 11.5 ms 降至 2.7–4.6 ms），峰值 50 FPS，0 panic、`SMMU restoration PASS`、`fbflip` 2384 flips 零超时 | 降低静止/局部更新 CPU 拷贝耗时与发热，改善 60 Hz 延迟 |
| **M5** | `hakios.gpu.cpp` / `hakios-metal` 热路径与容量加固 | 中等 | **已完成（2026-12-06 真机通过）**：`hakios.gpu.cpp` `kept` 池 1.25× 复用 + `hakios.adreno.c` `keep_tables[1536]`（覆盖 2.75 GiB VA）在 `work/m4m5-phone-20261206/` 180 s RAM-only 实测 0 panic、`SMMU restoration PASS`，累计复用 175 次 `kept`（单窗口最高 52 次，保留池 57–88 MB）；审计确认 `hakios-metal` 已支持 `MTLLoadActionDontCare` 跳过 GMEM load、`GEM_NEW` 保持标准 16 B ABI | 减少大缓冲反复分配、防止 SMMU 空间耗尽与多余 GMEM load |
| **暂缓** | DPU 经 `apps_smmu` 直扫 IOSurface / UBWC / 硬件 TE VSync 中断 | 暂缓 | 未开始 | 与 K90 一致，待 M1–M4 稳定后再评估 |

### M1：落地 GPU #5（RAM-only 着色器种子）

1. 在独立 WSL 构建副本以 `METAL_RAM_EXPORT=1` 编译 Metal 静态库与 CA 插件，使用独立 `RC_JOBS` 在主屏/设置/翻页后运行 `/redwood/bin/metal_ram_export db`。
2. 单轮 RAM-only 真机采集冷组，保留主日志与全部 `.live.*`。
3. 离线运行 `python3 -I tools/metal-ram-seed.py --out userland/hakios-metal-cache ...` 还原并打包独立暖组 `root.apfs`（确保跨进程读取无 `EACCES`）。
4. 同内核/同 `system.apfs`/同手势单轮真机跑暖组，核对 `first read-only stage seed hit` 与首帧耗时对照。

### M2：T2.3 命令模式双缓冲翻页（`fb_flip=2`）与干净取证

- 依据：`splash@9d400000` 共 `0x2400000`（36 MiB），单帧 1080×2340×4 仅 9.64 MiB，可划分 Slot 0（`0x9d400000`）与 Slot 1（`0x9d400000 + 0x00A00000`），均在 splash 预留区内，无需改 `apps_smmu`。
- **M2.1（静态核对 + 干净取证，不写 DPU）**：对照 Linux v6.6 `dpu_4_0_sdm845.h` / `dpu_hw_ctl.c` / `dpu_hw_sspp.c` 核实 SDM845 `VIG0 SRC0_ADDR`、`CTL0 CTL_FLUSH` 的 `VIG0` 位掩码及 `autorefresh=0x80000001` 下锁存条件【待核】；扩展 `rec_secs` 支持采样写出到目标 slot 的缩略帧并附带 `swap_id`/slot 序号，避开 `oem screenshot` 的 U-Boot 进度滚屏干扰。
- **M2.2（实现 `fb_flip=2`，默认 `0` 关闭）**：在 `MiniIOMobileFramebuffer.cpp` 实现双缓冲切换与主机测试；**内核退出回 loader 前强制将 `VIG0 SRC0_ADDR` 恢复为 `0x9d400000` 并完成一次带超时保护的 `CTL_FLUSH` 锁存**。
- **M2.3（单变量真机对照，2 轮 RAM-only）**：固定 `fb_source_lease=1`、`gpu_recover=0`、`fb_hz=60`，分别在无 USB 截图/live 干扰区间外拍 `fb_flip=0` 与 `fb_flip=2`（静止、横滑、设置竖滚，300 秒连续手势），验收无黑横条/闪烁/斜切且退出回 loader 正常。

### M3：屏幕亮度控制（`AppleARMBacklight` + DSI0 DCS `0x51`）

- **M3.1（只读核查）**：对照 `work/fajita.dtb` 与 Linux 主线 `panel-samsung-s6e3fc2x01.c` 核实面板调光指令（DCS `0x51` 字节数、大小端、DBV 上下限与 HBM 边界）【待核】；增加只读开关 `fb_dcs=1` 打印 DSI0（`0x0ae94000`）的 `VERSION`、`CTRL`、`CMD_MODE_DMA_CTRL`、`TRIG_CTRL`（核实 `BLOCK_DMA_WITHIN_FRAME`）及 `DMA_CMD_OFFSET`【待核】。
- **M3.2（受控单值写入 + `0x52` 回读）**：复用 K90 的 DSI0 `TEST_PATTERN_GEN_CTRL`（TPG 命令 FIFO）方案，在 `fb_dcs=2` 门控下发固定安全 DBV 并经 DCS `0x52`（`RDDISBV`）回读一致，退出前恢复初始 DBV。
- **M3.3（接入 iOS 16.5 `CoreBrightness`）**：核对 iOS 16.5 `AppleARMBacklight` 必需属性字典（`IODisplayParameters`、`backlight-calibration-parameters`、`backlight-marketing-table` 等）【待核】，在 `fb_flip` 帧边界限频下发 `IOMFBBrightnessLevel`，真机验证滑块调节与 `0x52` 回读一致且 `backboardd` 零崩溃。

### M4：面板拷贝 CPU 减负（`fb_rows` + `fb_beat=0`）

- 前提：M2 真机验收通过。
- 实现 `fb_rows=1`（默认 `0`）：采用四路标量整数 FNV 逐行哈希（避开 ARM64 NEON 与通用寄存器互传开销）、双缓冲脏行同步序号 `fAllChangedSeq`、像素格式缓存键，以及连续整屏动画（>90% 行变化）跳过哈希 6 帧；先通过主机 ASan/UBSan 双缓冲回归，再单变量上机验证。
- 稳定后另行单变量对比 `fb_beat=0`（GPU 完成即拷贝翻页）对 60 Hz 帧间隔 P95/P99 与流畅度的影响。

### M5：`hakios.gpu.cpp` / `hakios-metal` 热路径与容量加固

按需单变量排查并验证（均先过主机/ASan 回归与 A630 探针）：
1. `hakios.gpu.cpp` `kept` 保留缓冲池由严格相等改为允许 `size <= kept <= size * 1.25` 复用；
2. 核查 A630 SMMU 地址空间与页表槽位上限，预防多任务大缓冲分配失败；
3. 评估 `GEM_NEW` 合并返回 `IOVA` 减少二次 ioctl；
4. 审计 `hakios-metal` GMEM 路径对 `MTLLoadActionDontCare` 是否跳过多余 tile load；
5. 按需评估 unmap 异步回收与 A630 完成中断替代轮询。

### 全程安全门控

所有 M1–M5 真机验证继续遵守：RAM-only loader（`ram-only=1`、`ufs=0`、禁写物理分区）、逐轮物理冷启动与新用户确认、电量 ≥ 20% 且芯片温度 ≤ 95℃、独立产物不覆盖稳定镜像、原始证据保存于独立 `work/<任务-轮次>/`。

## N4 R3 显示交还

N4 R3 在既有 DPU 退出路径回写启动缓冲后读取 `SRC0_ADDR` 和 `CTL_FLUSH`。VIG0 的 flush 位清零且读回等于启动地址才记录 `restore PASS`。原生 UFS 真机轮从 `0x9de00000` 恢复到 `0x9d400000`，flush 已清零，用户看到实体屏 SpringBoard。现有首个 latch 事件仅发一次 `IOLog`，本轮所有采集均缺该事件，冻结验收脚本退出 2。实体屏主屏耗时未记录。[R3 真机证据](../../work/native-ufs/n4-phone-20261206-r3-native/evidence.md)

R4 在呈现线程完成第一条 latch 地址和时间采样后发布记录，退出路径读到完整样本再写入 USB 终态，后续帧保留第一条的值。地址不符的首条样本同时进入 live 日志。主机测试覆盖未发布、重复发布和地址不符，arm64 目标链接与配对包预检通过。[R4 离线证据](../../work/native-ufs/n4-r4/evidence.md)

2026-12-07，R4 真机终态保留首个 latch。原生读根组观测点为 XNU 启动后 17.244842 秒，常规 RAM 对照为 15.829843 秒。两组首个样本均读回第二缓冲 `0x9de00000`，退出时扫描地址恢复为 `0x9d400000`，flush 清零。用户确认两组均到实体屏主屏。[R4 原生组证据](../../work/native-ufs/n4-phone-20261207-r4-native/evidence.md) · [常规 RAM 对照](../../work/native-ufs/n4-phone-20261207-r4-control/evidence.md)

