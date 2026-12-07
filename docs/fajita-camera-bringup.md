# Fajita 摄像头适配：原生捕获推进

2026-12-02。**r12 真机实测全面打通 `cam=5` `/dev/hakios-camera` 连续多帧视频流、在线 3A 曝光/增益调节、前摄 IMX371（D-PHY 4-lane，`4656×3456`，连续 7 帧）与后置主摄 IMX519（MIPI C-PHY 3-trio，`2328×1748`，连续 6 帧）热切换及 `HAKIOS_CAMERA_KEEP` `RWCAM001` 导出（`5,095,424` B），双会话 `err=0 smmu_dirty=0` 并干净定时返回（`returned 26883 0`），无 panic/隔离。`camera` 保持 `partial`（待接入 `system.apfs` 完成 iOS `Camera.app` 端到端界面验收；后置副摄 IMX376K 因 DT `GPIO78/79` 供电命名矛盾显式阻塞）。**

## r14 SpringBoard + iOS `Camera.app` 实测：**首次在 iOS 相机取景器实时出画面**（2026-12-02）

r14 独立 12 驱动内核 `work/imx519-r14-springboard-20261202/target-r1/hakios-kernel-camera-r14`（SHA256 `e158b6d0…9a1813eb`，`raw=2`/`judge=0`）预分配 20 MiB 连续 DMA + 19 页 SMMU + 20 MiB `ready_buf` 池并修复早期退出无条件 `physical_quiesce()`；配合稳定 `userland/root.apfs` + `userland/system.apfs` 单次 RAM-only 运行 300 秒（证据 `work/imx519-r14-phone-20261202/`，`returned 1441823 0`，27 份 live + `terminal.raw` 1,446,728 B，无 panic，稳定 4 项哈希不变）：
- **4 次连续会话与 iOS `Camera.app` 实时取景成功**：
  - 预热与前台切摄连续完成 4 次会话（`IMX519 → IMX371 → IMX371 → IMX519`），零内存碎片分配失败；
  - 用户前台打开 `Camera.app` 后，后置主摄 IMX519（MIPI C-PHY 3-trio，`2328×1748`）累计出帧至 **`frames=195`**，向 `Camera.app` `PrimaryScaler` 实时送出 **17 幅 `1504×1128` 420f 软 ISP/3A 画面**（`exposure 15.3 ms, gain 1.0x, green 27 above black; white balance R 1.03 B 1.22, lux index 145, about 4475 K`）。
- **尾段中止原因**：第 195 帧时 BQ27441 出现短暂 `status=3`（`BATTERY_UNAVAILABLE`，`battery_generation=41`），安全关停摄像头（`smmu_dirty=0`）后立即重试 `stage=1` 仍为 `status=3` 并锁死 `cam_stream.faulted=1`，导致后续无法自动恢复。

## r13 SpringBoard + iOS `Camera.app` 首轮真机实测（2026-12-02，77 帧入软件 ISP/3A，定位第 3 次会话 20 MiB 连续内存碎片化根因）

独立 12 驱动内核 `work/imx519-r13-springboard-20261202/target-r1/hakios-kernel-camera-r13`（SHA256 `594f0e52…8fb6b9d54`，含健康 5 + 摄像头 3 + `GOODIX` + `BUTTONS` + `ADRENO` + `SOCINFO`，`raw=2`/`judge=0`）配合稳定 `userland/root.apfs` + `userland/system.apfs`，单次 RAM-only 启动 300 秒（证据 `work/imx519-r13-phone-20261202/`，`returned 1441823 0`，27 份 live + `terminal.raw` 1,446,728 B，无 panic、稳定 4 项哈希不变）：
- **首轮 iOS 用户态贯通**：`mediaserverd` + `libhakios.media.dylib` 自动识别 `/dev/hakios-camera` 并创建 `BWFigCaptureDeviceVendor`（前后双流）；后置主摄 IMX519（`2328×1748`）正常出帧 2 帧并干净切换前置 IMX371（`err=0 smmu_dirty=0`）；前置 IMX371 连续向 `camera_isp.c` 软件 ISP/3A 输出 **75 帧**（累计 `frames=77`，日志 `exposure 11.5 ms, gain 1.0x, green 73 above black, lux index 127, about 5351 K`）。
- **定位 `Camera.app` 前台重开卡点**：用户打开 `Camera.app` 发起第 3 次会话时，`physical_prepare()` 后在未 `arm` 前返回 `err=-5`（`FC_IO`，指向 `SpringBoard`/`Camera.app` 启动后物理内存碎片化导致 `kmem_alloc_contig(20 MiB)` 失败）；且 `stream_session_run()` 在 `armed==0` 时跳过了 `physical_quiesce()`，导致 `hw.dma_quiet==0` 使 `physical_restore()` 拒绝关闭 PLL0，后续重试触发 `inherited PLL at 0 active; refused`。已明确两点修复：启动阶段一次性预分配连续 DMA/SMMU 缓冲供会话复用，且 `prepared` 清理无条件调用 `physical_quiesce()`。

## r12 真机实测：IMX371 连续流 + 3A + 热切换后置主摄 IMX519（C-PHY 3-trio）全通（2026-12-02）

- **构建纠偏（r11 复盘）**：r11 克隆 WSL 构建树时未删旧 `doconf` 生成的 `bsd/DEVELOPMENT/Makefile`，导致 `.d` 实际编入 r10 的旧 `.c` 文件；r12 删除旧 `Makefile` 重新 `hakios-config.py` 构建，`.d` 路径与二进制字符串均核验编入最新修复（`0x2068=1` `VFE_BUS_IRQ_CLEAR_GLOBAL`、`camdev_read()` 切摄等待 `ready_buf` 重建、异常寄存器诊断日志），独立 8 驱动内核 `work/imx519-r12-verified-20261202/target-r1/hakios-kernel-camera-r12`（SHA256 `3ced198e395f8032511a8f3b3552f83cd5da7d73b4b349d18f8cec1d4592ae0e`，`raw=2`/`judge=0`）。
- **单次 RAM-only 真机实测**（证据 `work/imx519-r12-phone-20261202/`，原厂 fastboot `sdm845`/`unlocked=yes`/槽 `b`/`4195 mV`，fresh epoch `1796176240`，`349/607` 字符，不上传 `system.apfs`）：
  - **前摄 IMX371 连续流 + 3A**：`seq=1..7` 连续 7 帧 `4656×3456` RAW10 BGGR（每帧 `20,127,864` B）零超时；`set_exposure(2000, 512)` 在 `seq=5` 生效、`seq=6` 亮度由 `px_sum=129405` 升至 `139305`；会话干净结束 `session ended sensor=2 frames=7 err=0 smmu_dirty=0`。
  - **在线热切换后置主摄 IMX519（MIPI C-PHY 3-trio）+ 3A + 导出**：复用保留的 6 组 RPMh baseline，启动 GPIO `8/27/28/13`、MCLK0、CSIPHY0 (`0x0ac65000`, IRQ `509`)、验证芯片 ID `0x0519` 并配置 328 项寄存器与 CSIPHY0 3-trio / CSID0 `0x01032102`；`seq=8..13` 连续 6 帧 `2328×1748` RAW10 RGGB（每帧 `5,090,296` B）；`set_exposure(1500, 512)` 在 `seq=12` 生效；`HAKIOS_CAMERA_KEEP` 导出 `observe/recording.raw`（`5,095,424` B，SHA256 `2405fcf6…cba121c7`，`RWCAM001 2328×1748 stride=2912 bayer=0 IMX519`，桌面平放背面遮挡下黑电平 `63..66` / 均值 `64.54` / 高点 `209`，`camraw.py` 解码输出 `preview-imx519.png-0.png` `1164×874`，本地保留不提交）；会话干净结束 `session ended sensor=1 frames=13 err=0 smmu_dirty=0`。
  - **退出与完整性**：`returned 26883 0`（16 份 live + `terminal.raw` 31,848 B），SOC `83%`、电池 `28.8–28.9℃`、21/21 TSENS 最高 `37.1℃`，无 panic/恢复失败/隔离；稳定 4 项哈希不变，未提交推送。

## r10-r2 真机实测（2026-12-02，`/dev/hakios-camera` 首次向用户态输出真实 16MP IMX371 RAW10 帧，定位第 2 帧超时根因并修复至 r11）

经用户确认冷启动进入原厂 fastboot（`sdm845`、`unlocked=yes`、槽 `b`、`4189 mV`），单次 RAM-only 引导 `xnuloader`（`ram-only=1`、`idle`、`0x03f00000`）后以完整参数（`cpus=8 bootcpu=7 thermal=1 thermal_stop=95 battery_stop=20 battery_stop_poll=5 battery_bq=1 battery=1 cam=5 cam_power=1 cam_baseline=1 cam_sensor=2 ddr=0`）运行 `hakios-kernel-camera-r10` + 静态 arm64 测试客户端 `cam5_hello`（16,616 字节，不上传 `system.apfs`），证据 `work/imx519-r10-phone-20261202-r2/`：
- **真机达成**：
  - `returned 24583 0`，17 份 live 日志 + 29,489 字节 `observe/terminal.raw`，SOC `83%`、电池 `27.1–27.3℃`，无 panic、无恢复失败、`smmu_dirty=0`，稳定 4 项哈希不变；
  - `/dev/hakios-camera` 字符设备与用户态 `cam5_hello` 端到端贯通，**首次经 `/dev/hakios-camera` 向用户态读出完整 16MP IMX371 RAW10 帧**（`got=20127864 = 120 + 20127744`，`seq=1 sensor=2 4656x3456 stride=5824 bayer=3 exp=1000 gain=256 fll=3552 px_min=15 px_max=85 px_sum=130066`）。
- **定位第 2 帧超时根因（r11 修复）**：
  - 第 2 帧等待返回 `err=-6`（`FC_TIMEOUT`），触发旧逻辑锁死 `cam_stream.faulted=1`，导致后续 `HAKIOS_CAMERA_SENSOR=1`（后置主摄 IMX519 C-PHY）未及启动。
  - 核对固定 `camss-vfe-17x.c`（L131/L349）：`VFE_BUS_IRQ_CLEAR_GLOBAL` 为 **`0x2068`**，r9/r10 `fajita_camss_rearm_wm()` 误写 `0x2040` 导致 VFE Bus 中断未清零、第 2 帧 VFE0 复合中断不再触发。
  - r11 已在 `hakios.camera_camss845.c` 修正为 `0x2068=1`，在 `hakios.camera_imx371_hw.c` 增加 `cam=5` 异常寄存器原值日志且在 `dma_quiet && !hw.smmu.dirty` 时允许干净重置会话以继续切换传感器；`camera-imx519-test.py` 补充 `0x2068==1` 断言，主机回归 48+408+1471 项全通；独立 8 驱动 r11 内核 `work/imx519-r11-rearm-20261202/target-r1/hakios-kernel-camera-r11`（SHA256 `1d800b3c0aecec19da6f0f35a8d94d97f3dd02bf18a803c3b434aed8cf2434ac`，`raw=2`/`judge=0`）链接完成，待新冷启动实测。

## r10 后置主摄 IMX519（C-PHY 3-trio）与多摄切换（2026-12-02，离线完成，未上机）

依据 `fajita.dtb` 与固定 SDM845 参考驱动（`gitlab.com/sdm845-mainline/linux` commit `85f1df2a4ec7`，本地留存 `work/imx519-reference-20261202/`）：
- **CCI 参数化与 IMX519 传感器驱动**：在 `hakios.camera_imx371.c/.h` 导出 `fajita_cci_write_addr()` / `fajita_cci_read_id16()`；新增 `hakios.camera_imx519.h/.c`（注册于 `devices/fajita/drivers/camera/conf`），校验 CCI 总线 0 从地址 `0x1a` 芯片 ID `0x0519`（FIFO LE `0x1905`），写入 `272` 条公共配置、`28` 条 C-PHY 3-trio 双 PLL 配置（`0x0820=0x0ce40000` 拆分为两次 16-bit 写）、`23` 条 `2328×1748@30fps` 2×2 binned RAW10（`stride=2912`，`5,090,176` 字节，原生 RGGB）与默认控件，并实现 `fajita_imx519_stream()` 及 `0x0104` group hold 原子 `fajita_imx519_set_exposure()`（Sony 1024-base 模拟增益 `0..960`）。
- **CAMSS C-PHY 3-trio 接收路径**：在 `hakios.camera_camss845.h/.c` 新增 `fajita_camss_arm_cphy()`，实现 CSIPHY0 C-PHY 3-trio（`0x814=0x2a`、`0x818=1`、`0x81c=2`，三组 `0x100/0x300/0x500` 共 19 项配置、`settle_cnt=15`）及 CSID0 C-PHY RX（`0x100=0x01032102`，`PHY_TYPE_SEL=1`、`PHY_NUM_SEL=0`、`3 trios`），沿用 r8 真机验证的 RX/RDI 掩码与 VFE0 WM0。
- **`cam=5` 多摄切换与 IMX376K 阻塞**：`hakios.camera_imx371_hw.c` 按 `sensor_id` 切换 IMX519（`sensor=1`，CSIPHY0 `0x0ac65000`、IRQ `509`、MCLK0 `0x4004/0x401c`、CSIPHY0 时钟 `0x5004/0x501c/0x5020`、GPIO `8/27/28/13`、`9 ms` 复位释放延迟）与 IMX371（`sensor=2`，既有参数），`cam_sensor=1|2` 可选设默认传感器，收到 `HAKIOS_CAMERA_SENSOR` 后干净关停并重置会话状态（复用已保留的 6 组 RPMh baseline）后切换。后置副摄 **IMX376K** 因 `fajita.dtb` 与 `fajita-running.dtb` 中 `GPIO78`/`GPIO79` VANA/VDIG 命名矛盾，显式拒绝上电。
- **验证证据**：5 组主机 ASan/UBSan 测试全通过（3154 IMX371 + 79 SMMU + 408 CAMSS + 1471 provider/AArch64 编译 + 新增 `tools/camera-imx519-test.py` 48 项 IMX519/C-PHY 用例）；4 项仓库校验全 0；独立 8 驱动 r10 内核 `work/imx519-r10-multisensor-20261202/target-r1/hakios-kernel-camera-r10`（SHA256 `32b680453ec73b4d7819a9643d8fa61c37d167bcb32608e8a73c9cb57484b7ff`，`raw=2`/`judge=0`）链接完成。Windows 稳定 4 项哈希未变，未上机、未提交推送。

## r9 连续视频流、3A 曝光增益与 `/dev/hakios-camera` 接入（2026-12-02，离线完成，未上机）

- 在 `hakios.camera_imx371.c/.h` 新增 `fajita_imx371_set_exposure()`，在 `hakios.camera_camss845.c/.h` 新增 `fajita_camss_rearm_wm()`；`hakios.camera_sdm845.c` 放行 `cam=5`；`hakios.camera_imx371_hw.c` 实现 `/dev/hakios-camera` 字符设备（对接既有 `userland/src/camera_isp.c`、`camera_device.c`、`inject_media.c`、`camera_test.c` 的 `RWFRAME1` 与 `HAKIOS_CAMERA_*` 协议）。
- 独立 r9 内核 `work/imx371-r9-stream-20261202/target-r1/hakios-kernel-camera-r9`（SHA256 `1e66c6afe8ff8ad68bbe6825206fe07d09e0bfa7bd287087c41f534d90eab3ec`，`raw=2`/`judge=0`）链接完成，已被 r10 超集替代。

## r8 修复与首次真实 16MP RAW10 帧真机实测（2026-12-02，`camera` 升级 `partial`）

依据 OnePlusOSS `222822c2d0042067b7964c6302ef4d756dc4bed9` `cam_ife_csid_core.h` 修正 `hakios.camera_camss845.c`：
- `RX` 错误掩码改为 `0x07bff800`（排除 Sony IMX371 辅助/嵌入数据包触发的 `BIT(22) UNMAPPED_VC_DT`，保留全部真实 PHY/CRC/ECC/FIFO/underflow/TPG 错误）；
- `RDI` 错误掩码改为 `0x6004`（排除 `BITS(8:5) CSID_PATH_INFO_FRAME_DROP_*` 正常帧边界 INFO 脉冲，保留 `FIFO_OVERFLOW` 与 `PIX/LINE_COUNT`）。

主机 79 SMMU + 408 CAMSS + 1471 provider 回归通过，独立链接 r8 内核 `5c6be049…768edb`（`raw=2`/`judge=0`）。经用户确认后单次 RAM-only 实测（`epoch=1796141644`，不上传 `system.apfs`）：
- **干净返回**：`returned 26150 0`，SOC `83%`、电池 `26.5–26.9℃`、21/21 TSENS 最高 `35.2℃`，无 panic/隔离；
- **完整捕获与导出**：`WM0+SOF/EOF, no known CSI/VFE/SMMU error, all rows changed, guards intact`，硬件字节计数 `0x132ea00`（`20,113,920 = 5820×3456`）；成功导出 `work/imx371-r8-phone-20261202/observe/recording.raw`（`20,131,840` 字节，SHA256 `96ae4cdd…eb81ad`，本地保留不提交）；
- **主机像素核验**：`RWCAM001` 头 `4656×3456 stride=5824 packed10 BGGR IMX371`，119,136 像素抽样 `min=57 max=1023 mean=120.79 std=98.89 unique=241/1024`，行均值 `83.46–216.60`，证实真实光学场景数据。稳定 4 项前后哈希不变，未提交推送。

## r6 单轮 RAM-only 真机实测（2026-12-01，SMMU 绑定/恢复与干净返回首次通过，phase=8 返回 FC_IO）

经用户确认后，原厂 fastboot 只读核验 `sdm845`/`unlocked=yes`/槽 `b`/`4182 mV`，6 项输入哈希通过，fresh epoch `1796139260` 打包 `camera-r6-live.xnup`（SHA256 `e73acdc5…7a62`，373/607 字符，不上传 `system.apfs`）；单次 RAM-only boot 确认 `xnuloader`/`ram-only=1`/`idle`/`0x03f00000` 后单次运行 r6 内核 `8ac01c4a…5741c8`。证据 `work/imx371-r6-phone-20261201/`（`observe/terminal.raw` 31722 字节、17 份 live 日志、`evidence.md`、`result.json`）。

- **首次真机通过的里程碑**：
  - 健康 `capture-ready`（SOC 82%、电池 26.7–27.2℃、21/21 TSENS 最高 35.5℃）、6 组 RPMh baseline ACK；
  - Phase 1–5（供电/时钟/GPIO/CCI/IMX371 ID `0x7103` 与模式配置）、Phase 6（Apps SMMU CB3 `0x43000` + 槽 9–14 完整绑定 `s2cr=3f smr=3f context=1 bind_result=0`，CAMSS CSIPHY2/CSID0/VFE0 arm）、Phase 7（IMX371 stream-on）；
  - 完整清理与 SMMU 恢复：`cleanup stop=0 reset=0 dma=0 cci=0 restore=0`、`dirty=0 restore_failed=0 status=NO_PENDING_SMMU_RESTORE`；
  - 120 s 到期后干净返回 loader（`returned 26795 0`），无 panic、无资源隔离。
- **新卡点**：`phase=8 primary=-5`（`FC_IO`，非超时 `-6`），尚无 RAW 导出。可能来自 `fajita_camss_wait_wm()` 的 CSID/VFE/Bus 错误位，或 `fajita_smmu_faulted()` 的 `CB_FSR`/`GFSR`；需补充 phase 8 状态寄存器原值日志定位。稳定 4 项前后哈希不变，未提交推送。

## r6 修复与独立采集候选（2026-12-01，离线完成，未上机）

依据固定 Linux 源码（`arm-smmu.h`）及 r5/Wi-Fi 实测日志修改 `hakios.camera_camss845.c`：
1. `CB_TCR2`（`+0x10`）写入 `0x38012` 后仅接受精确 `0x38012` 或 `0x38072`（SDM845 SMMU-500 `VA64=1` 下 bits `[6:5]` 读回 `0b11`），其他任意位差异仍拒绝；
2. `CB_FSR`（`+0x58`）在选 CB、故障检查及恢复清除均按 `ARM_SMMU_CB_FSR_FAULT = 0xc00001fe` 判定，排除只读 `FORMAT[10:9]=0x400`；
3. 恢复时在 `CB_SCTLR=0` 且 SMR 已撤销后先还原 `CBAR`/`CBA2R` 再还原 `CB_TCR2..MAIR1`；
4. `CB_SCTLR` 启用值改为 `0x127`（省略 RAZ/WI 的 `S1_ASIDPNE` bit 12），保持全字精确读回。

主机回归 79 项 SMMU 专项 + 406 项 CAMSS + 1471 项 provider/1244 故障点（ASan/UBSan）与仓库一致性检查全通过；独立 8 驱动 r6 内核 `work/imx371-r6-fix-20261201/target-r1/hakios-kernel-camera-r6`（SHA256 `8ac01c4ad596ec1926b4d977aa93e1a09a84f16920fae24d75c4bd1b6d5741c8`，`raw=2`/`judge=0`）链接完成，Win/WSL 8 项稳定产物哈希未变。证据 `work/imx371-r6-fix-20261201/evidence.md`；尚未上机、未提交推送，camera 保持 `missing`。

## r5 单轮 RAM-only 真机实测（2026-12-01，无帧，定位 CB7 新首错）

经用户授权，原厂 fastboot 只读核验 `sdm845` / `unlocked=yes` / 槽 `b` / `4192 mV`，6 项输入与工具 SHA256 全部匹配，以 fresh epoch `1796138043` 打包 `camera-r5-live.xnup`（SHA256 `fe8748f3…3b288`，373/607 字符，不上传 `system.apfs`）。单次 `boot` 固定 RAM-only loader 确认 `xnuloader` / `ram-only=1` / `idle` / `0x03f00000` 后，单次 `stage`/`oem run` r5 内核 `f4fc69df…b79cd62`。证据 `work/imx371-r5-phone-20261201/`（`observe/terminal.raw` 11318 字节 + 17 份 live 日志、`evidence.md`、`result.json`）。

- **已通过步骤**：健康同步门控 `capture-ready`（SOC 82%、电池 25.7–26.3℃、21/21 TSENS 最高 34.8℃）、6 组 RPMh baseline ACK、选中 CB7（`cb=0x47000`）与槽 9–14（`saved_smr=0`/`saved_s2cr=0x200ff`）；`CB_SCTLR=0`、`CBA2R7=1`、`CBAR7=0x1f300` 均写入且全字读回一致；无 kernel panic 标记。
- **绑定首错**：`off=0x47010`（`CB_TCR2`），`expected=0x38012`，`observed=0x38072`（`observed_valid=1`，差异 `0x60`，即 bits `[6:5]` 为 `0b11`）。
- **恢复首错**：`off=0x47058`（`CB_FSR`），`expected=0`，`observed=0x400`（`observed_valid=1`，`CBA2R7=1` 下只读格式位，代码在还原 `CBA2R7` 前要求 `fsr==0`）。
- **安全停机**：120 s 到期后输出 `MEDIA QUIESCENCE UNCONFIRMED: audio=0 camera=0x59 slider=0; RAM retained, no loader return; physical cold power-off required`，loader 终态 `hung 6360 0`。已提示物理关机，稳定 4 项前后哈希不变，未重跑/刷写/提交。

## r5针对r4首错的采集修复（2026-11-15，实现/回归/目标链接完成，尚无真机帧）

**本轮目标回到第一张真实RAW，不再将独立SMMU survey或Linux绕行设为默认前置。** 修改实际 `hakios.camera_camss845.c` 的绑定/恢复流程，未新增诊断入口，也未放宽通用寄存器比较。独立采集候选内核已构建；本轮没有手机命令，不沿用上一轮健康GPIO授权来启动Camera。证据 `work/imx371-r4-fix-20261115/`。

### 首错原因与实际修复

r4在匹配尚invalid时先写FAULT占位值20000、要求整字读回20000；实测仍为原200ff，因而在建立TRANS之前失败。固定公开SDM845 Linux commit `a4a685e21b3a97d5b2ee39ac612929c1a868fd20` 的 `arm-smmu.c:972–977`先S2CR后SMR；并无inactive条目必须先写FAULT的要求。`arm-smmu-qcom.c:431–451,485–518`描述部分固件忽略FAULT写、BYPASS编码转为FAULT。因此只保留ff或只忽略低8位不够：之后从TRANS退出仍可能无法恢复。

1. **匹配最后发布。** 保持六个原invalid SMR不变，先配置CB并完成原TLB同步，随后逐条写入并全字核验实际TRANS（TYPE/CB/PRIVCFG均不放宽），全部准备完成才发布六个精确Camera SID。发布前核对原SMR/S2CR，写尝试journal仍先于可能已生效但报错的回调。
2. **恢复先撤销全部匹配。** 仍必须producer/DMA quiet、持有原锁且非EXID；先将所有尝试发布的SMR恢复成完整原invalid快照。只接受本次精确SMR或原值，未知SMR不覆盖。全部完成后才进行原CB禁用、TLB失效/同步、上下文还原及S2CR恢复。不是以SMR invalid代替在途事务静止。
3. **受限FAULT编码。** 先尝试直接恢复原S2CR，全字读回成功即结束。仅当原值恰为200ff、恢复前与直接写后都精确为本轮TRANS值时，才在再次确认非EXID/原invalid SMR后使用公开QCOM逻辑FAULT编码100ff；必须整字读回200ff才成功。普通/FAULT规范化模型不走该分支；返回真正BYPASS、错误TRANS、其他值或访问错误均隔离，不追加第三种写尝试、不清除首错、不设置泛化quirk=true。

BYPASS编码始终不用于活动匹配；这与旧方案在活动SMR上“FAULT失败再试BYPASS”有本质区别。SMR-first撤销是基于本项目quiet/非EXID/独占前提的推导，不伪称Linux也采用相同teardown。快照仍不能证明固件租约；现有锁只约束合作写者，这些限制没有被改成owner_proven=true。

### 与真实失效关联的验证

- `natural-replay/`不预设新写顺序，仅用相同寄存器模型调用实际生产C：本轮修改前代码自然返回bind=-5，off=c24/expected20000/observed200ff；修改后bind=0/restore=0、完整快照相等、活动Camera匹配上的BYPASS写0。旧基线已有前次journal修复，故其restore=0，不把它冒充原手机r4的restore=-9。模型行为与r4相容，不证明手机固件根因已经确定。
- 实际C专项77场景通过（ASan/UBSan）：normal、FAULT规范化、QCOM双行为、全部忽略、错误TYPE/CB、跨槽失败、写已生效报错、SMR/EXID变化、未知quiescence、不二次恢复等。相同新测试对旧源码失败，原日志保留。
- CAMSS组件405场景、完整物理provider1471场景/1244故障点通过。新增r4槽9/CB7模型实际走完sensor配置→stream→WM完成→静止→SMMU恢复→RWCAM001导出；“忽略FAULT但不转换BYPASS”的模型则虽产生模拟数据也拒绝导出并保留隔离。**所有模型帧都是夹具，不是真机图像。** 五个生产单元AArch64 MMIO/cache/barrier分支也编译通过。
- 首轮旧测试仍期待原FAULT步骤/失败位置而失败，更新为实际新控制流；新增导出测试曾错误期待stop释放已发布RAW，修正为既有保留到loader的契约。原始失败保存在host-main-r1/r2及recovery-agent-r1，未通过删除断言或改为假成功消除。

### 采集候选与下一次验收

- 独立WSL目标 `~/hakios-camera-r5-20261115-target-r1/repo`，真实XNU链接完成，raw make2（既有symbolset/export检查）/judge0；全部要求对象新鲜、源hash一致。稳定Win/WSL八项产物未改变。
- `target-r1/hakios-kernel-camera-r5` SHA256 **f4fc69dfd789d6a1174d525fbb8d08c0e7d41230021d6c2a85b106d05b79cd62**。不是cam=0链接检查：`fajita + fajita-health-observe + fajita-imx371`组合得到八个可选驱动（五健康＋Camera三个），cam=2及power/raw/baseline/isolation均为1；关闭只适用于60秒健康测试的HEALTH_FAJITA logger。无GPU/无线电/存储驱动。
- 独立本地载荷 `payload-r1/camera-local-only.xnup` SHA256 **2cc3364474f134f51333dfebe2185b4547cdf1b53959869f54d0b70e4d37022c**，14938464字节；raw hello、不上传system；请求120秒返回、hello_wait=180。参数长度模型373/607，另留64字符；保存RAM-only策略118断言通过。旧准备epoch不直接上传，现场须重新生成并核验。健康专用分析器不适用于此包（没有health_diag）；终态先保存raw日志，再在成功导出条件下取RAW。
- 下一次硬件验收目标是实际RWCAM001/RAW及尺寸、长度、内容和退出/恢复证据，不只是返回或读到寄存器。需新的冷启动与主动Camera/RPMh/时钟/CCI/CSI/VFE/SMMU范围授权；电源baseline票仍按原provider保留到物理冷启，不伪造旧票恢复。固件实际行为、资源所有权、恢复及真实图像均未由host升级为已验证。camera仍missing；未QEMU、未上机、未提交推送。

## HakiOS健康专用首轮真机观测通过（2026-11-15，Camera未启动）

**本轮实际完成健康初始未就绪→READY、持续更新和正常定时返回的观测，不是仅host或链接结果。** 用户明确确认现场/物理冷启动/电量≥20%/温度正常，并单独批准BQ临时GPIO55/56测量与必要时物理恢复。固定RAM-only loader只boot一次，健康内核只stage/run一次；未上传system、未发分区写命令、未重启或同会话重跑。证据 `work/hakios-health-phone-live-20261115-r1/run-01/`。

- 内核仍为SHA256 `8f1274970e4826affa32384bf8ed83583090af3a445ae5d89ae748d8221c114f`；本轮fresh epoch=1794710794，实际上传XNUP SHA256 `2c855bdf227b24d59aca52ac6e7ac7372207b55c99f60c7b35a09a4c435b860b`。旧准备包未上传。实际完整参数322/607字符与固定profile一致，日志确认六可选驱动、md0根及静态Darwin hello。
- 50条观测：首条status3/BATTERY_UNAVAILABLE且两个来源尚无数据；第1001ms首次READY，后续49条READY直到第49050ms，end为window_complete，转换1次。初始缺失未伪造正常值。
- BQ：SOC始终82%，电池26.3–26.4℃，健康OT标志0；代次4→22，观测软件年龄802–4862ms。TSENS：21/21、mask/required均0x1fffff，最大值34.5–35.2℃；代次3→51，软件年龄0–1024ms。这些是此次日志里的读数/软件更新证据，不是硬件转换新鲜度保证。
- 60秒定时标记后 `returned 34392 0`；组合raw共39267字节，内核段34392字节精确匹配。主机从run请求到完成取证约61.78秒（包含轮询/最终传输，不是精确内核运行时长）。保留8份live及1份terminal原始字节；离线分析器无错误，9份日志未见panic/恢复失败/隔离标记。`panic_trace: PE_arm_debug_enable_trace enter/exit`是出现的具体trace文字，不冒充panic事件。
- 日志仍含标准PE节点查找失败、日历时钟提示及swap文件创建失败；因此不能称无告警或完整系统验收。实际根为md0，未上传system，未链接存储驱动。通用battguard在USB接入时记录等待，不能据此声称其低电保护触发；BQ专用低电/OT退出同样未在本轮触发。
- Win/WSL稳定kernel/.config/root/system八项前后hash一致，输入/冻结工具后核对一致。`observe/terminal.raw` / `observe/analysis.json` / `closeout/result.json`保存原始结果与派生统计。

### 本轮协议纠错与验收边界

host准入脚本误要求初始`idle 0 0`而停止；固定保存源 `ramonly.pp.c:2416`明确初始化`last_result="idle"`，getvar原样返回；只有后续set_result才格式化三字段。实际`idle`不是故障或已用状态。保留原失败后按固定源核实，未再次boot、未删任何标记，只继续尚未用过的这一次kernel。早期准备runbook的“idle（零计数）”不能解释为要求数字后缀。此前CRLF/Windows默认编码的本地解析失败也保留，不算多次硬件试验；元数据必须明确编码并保留raw字节。

基础健康观测子项完成，battery/thermal仍partial；非法值/过期/OT/低电/高温故障路径只保留原host验收，GPIO恢复、物理关机与强制保护动作未验收。Camera代码未链接，本轮不证明Camera阶段拒绝或SMMU槽位归属/恢复，不恢复全链路。**本loader会话已用；后续必须新的物理冷启动和授权。** 物理关机尚未收到用户确认；未提交推送。

## 历史准备：Camera关闭的HakiOS健康观测（2026-11-15，当时未上机）

**健康专用软件包已独立构建和本地打包，不再使用仅链接验证的旧内核。** 证据 `work/hakios-health-phone-prep-20261115/`；现场步骤见该目录 `runbook.md`，汇总见 `result.json` / `evidence.md`。本轮零手机命令，不复用早前Linux ADC试验授权，也不恢复Camera全链路。

- `fajita-health-observe.config` 仅选择 BATTERY/BATTGUARD/BQ27441/HEALTH_FAJITA/THERMAL/THERMAL_SDM845 六个可选驱动。Camera、GPU、无线电、音频/执行器和UFS/virtio block未链接；标准内核与平台初始化不等于无硬件写。实际XNU独立链接内核SHA256 `8f1274970e4826affa32384bf8ed83583090af3a445ae5d89ae748d8221c114f`；原始make2（既有symbolset）、judge0，稳定Win/WSL八项hash保持。
- 新 `health_diag=1` 默认关闭，仅在已有 `loader_return_after=60` 和非零epoch配套时观察软件快照；每秒一次、50秒后停止记录。它不访问传感器、不覆盖READY、不请求第二次退出。60秒是原定时返回请求，不是硬件看门狗。
- root为已审查16528字节静态arm64 hello，raw mockfs `/sbin/launchd`；不启动launchd jobs、不上传system。`hello_wait=120`避免正常情况下提前退出；bootargs读取失败或超时后PID1退出/panic均为失败。旧音频APFS root和旧prebuilt hello不适用。
- `fajita-health-payload.py`严格固定参数/输入hash/条目/容量/版本标签；本地载荷SHA256 `02804c69318f7b070fd4c5733023d5238bf81bc2bb167703a84b4b35c4041fd8`，14885168字节。它是旧epoch的准备产物，**不得直接上传**；授权现场须用同一固定输入、fresh epoch重打包。RAM-only镜像与策略不变，完整参数模型322/607字符并另留64字符；保存策略C的118断言通过，不是实时loader证明。
- 本轮host范围：实际logger C 15场景（ASan/UBSan），离线分析器11测试，全部subprocess mock的collector12测试，打包器8测试。初始READY如实接受，不伪造NOT_READY转换；验收需完整begin/end、来源/21路mask/年龄/代次、至少3个跨10秒READY样本、真实定时标记和returned完整字节，不能单看returned。

### 可复用日志教训与判停规则

保存的实际loader源码在非busy时处理 `oem log` 会调用 `compose_logs(NULL, 0)`，覆盖已经staged的最终kernel日志。**看到返回/终态后只直接get_staged，不先oem log。** 新collector将live staging截止设在run请求后45秒、host观测截止150秒；提前返回与live请求之间仍有竞态，失去证据只判不完整，不自动重跑。整个collector不boot/stage内核/run/stop/reboot，停止观测不等于手机停止。

最终raw包由loader前缀、KERNEL LOG分隔符、klog_len内核字节、END分隔符组成；returned长度比内核段而非整包，保留NUL，不以xl过滤文本冒充原始字节。成功状态仅为 `OBSERVATION_AND_RETURN_EVIDENCE`，不证明无遗漏错误、GPIO恢复、真实保护动作、关机或未来授权。

本轮BQ仍会临时驱动GPIO55/56以进行I2C读数，故现场必须说明这一实际动作和原恢复路径，而不能把health logger的observer-only扩展成整个内核只读。硬件恢复未验收，必要时由现场用户物理恢复；未知健康不能填成安全。旧根选择分配失败fallback仍存在，使用未链接存储驱动、ufs=0/无块共享及RAM-only拒写多层限制，不能声称任意内核被loader沙箱化。单次尝试在stage/run前留标记，失败也不重试；新试验必须新的物理冷启动和确认，禁止删除标记或软件重启替代。原计划里相反的早期连续运行建议已标为废止。

battery/thermal仍partial，camera仍missing；本包尚无QEMU或真机验收，SMMU槽位归属和安全恢复阻塞不变。没有修改Linux转场工具的300秒策略，也不把Nura作为HakiOS运行期健康依赖。

## HakiOS健康快照与Camera同步门控已实现（2026-11-15，host＋真实XNU链接，未上机）

**本轮已落实到HakiOS代码，不再只是准入分析。** 数据链为本内核的BQ采样、TSENS采样→统一快照→Camera阶段检查；没有从Nura JSON、loader电量估值或DSP缓存填充新门控。没有恢复Camera全链路真机试验，也未操作手机或改动Linux诊断包/300秒转场工具。证据统一在 `work/hakios-health-gate-20261115/`。

### 实现边界与分层

- **公共状态层**：新增标准编译单元 `drivers/core/hakios.health.c` 和 `sys/hakios.health.h`。每来源带采集开始/结束时间、代次、来源与有效性；短临界区复制一致快照，争用直接拒绝，不等待锁或执行硬件IO。publish/invalidate先推进该来源epoch，丢失发布也会使旧样本不再合格，另一来源不能将它重新“补成有效”；计数溢出锁存为拒绝。没有“健康强制成功”的boot-arg或可写sysctl。
- `hakios_health_read()`检查公共软件健康条件；`hakios_health_check()`再检查设备消费者要求的来源与覆盖。只读 `kern.hakios.health_status`是公共状态，**单独为0不代表Camera已经获得操作授权**。Fajita Camera明确要求BQ来源、SDM845来源和完整21位mask。
- **软件更新期限**：BQ10秒、TSENS4秒，从采集开始计龄，分别对应当前名义5秒/2秒周期的两个周期。用途是拒绝停止更新/延迟数据，不是物理转换新鲜度或温度恒定保证，也不是替换旧跨系统300秒策略。慢于该期限的自定义thermal_poll会使数据过期，不会自动延长门槛。
- **设备电量生产者**：BQ初始化/采样开始/失败/停止撤销资格，成功解码后发布SOC和毫摄氏度；温度百分之一度乘10转毫度。OT位独立进入安全标志，正常数值不能掩盖过温位；低电<=20%、电池>=60℃或OT均拒绝。后台线程未启动、身份失败或映射失败不能留下旧READY。旧GPIO事务/读命令/恢复顺序未扩展，无新增PMIC配置或存储写。
- **SoC温度数据层**：新增纯数据 `hakios.thermal_sdm845.c` / `sys/hakios.thermal.h`，与固定DT的13+8通道/名称/地址逐项匹配。`HAKIOS_THERMAL_SDM845`默认n，fajita fragment选择y；仍仅用原有thermal=1启用硬件，不新增runtime selector、不修改loader白名单。选定SDM845后必须匹配Kryo385 MIDR并拒绝TM地址覆盖；无该profile的SDM845拒绝读取参考表，其他非SDM构建保持27路reference。
- 全无效或部分缺失立即清除最大值/名称/list，并撤销完整快照；新增thermal_valid区分0不可用、1部分、2完整。已知高温子集仍会触发原三次高温停止，不因另一通道无效而忽略高温。停止后若loader_return意外返回，也不继续安排采样；这不是硬件退出已验证。

### Camera接线与真实拒绝行为

`capture_owned`、`physical_prepare`、`physical_arm`、`physical_wait`分别在开始、硬件准备、SMMU绑定/ARM和等待采集前调用新检查。初始缺失/未就绪/过期/来源不符/低电/过热时，实测host的 **Camera映射、寄存器读写、分配均为0**；后台已授权的健康测量本身不属于这个“零Camera IO”计数。

若在阶段间失效，则不进入下一阶段，但原reset/quiesce/CCI close/restore链仍可执行，不能因健康坏了就阻止恢复。一次拒绝仍保留原单会话USED标志，不做自动重试。开始时记录健康数值、软件年龄、代次和mask；失败记录具体阶段/状态。**检查仅是时点前置条件，不是持续硬件租约，不覆盖检查后状态变化，也不证明SMMU槽位所有权。**

### 新增边界回归发现并修复的真实输入过滤缺口

补测原始TM整字 `0xffffffff`，旧过滤会把它解释成合法−0.1℃：原始失败日志显示 `health=1 valid=2 max_mc=-100 publishes=2`。本轮增加整字全1哨兵拒绝，后测为 `health=0 valid=0 max_mc=-273000 publishes=1`；单通道全1也撤销完整性，而合法编码的−0.1℃仍通过。见 `thermal-sentinel-before-r2/enabled-all-ones.log` 与 `verification-final-r2/native-evidence/thermal/enabled-all-ones.log`。这是实际C host复现，不声称手机发生过总线全1故障。

### 验证结果与产物

- 最终健康核心：67项确定性断言及40000次并发读取，ASan/UBSan和ThreadSanitizer两档通过，并实际覆盖并发READY快照一致性及争用拒绝。
- BQ：16个实际monitor/init/decoder＋真实health core场景通过，包括线程/身份/USBIN/映射失败、失效后旧数据撤销、低电、过热、OT位与慢采样。
- Thermal：54条编译/运行命令通过（3档配置编译＋51运行），ASan/UBSan；默认关闭零访问、错MIDR、无profile、地址覆盖、逐路缺失、全invalid、全1哨兵、合法负温度、hot＋invalid、停止和映射/分配失败均覆盖。DT哈希/21路映射检查通过。
- Camera provider＋真实health core：1470个host场景、1244个原物理访问故障点通过，原SMMU恢复/隔离回归保留；已有battguard23项也通过。模型生成RAW仅是测试夹具，不是硬件图像。
- drivers-check、device check、boot-args check及独立配置检查通过。没有新启动参数。`fajita-health-linkcheck.config`包含Camera生产代码供链接检查，但cam/power/raw/baseline/isolation均为0；不是已批准的上机profile。
- **最终真实XNU r2**：在独立ext4副本中，以现有真实SDK重编译health、battery、BQ、thermal、SDM数据和Camera provider六对象并全链接；不是只有声明的交叉对象。原make=2来自既有symbolset检查，judge=0、freshness=0；符号、SDM数据引用、Camera health调用及生产sysctl wrapper均核对。原树/稳定产物没有替换。
- 最终产物：`target-preparation/executed-r2/hakios-kernel-health-linkcheck`，SHA256 **cd8d5aca602cf852f522a1870e549bbaf6c3e77cef20d4350c6c19dc38502f0f**。r1产物80c48d74…是在全1修正前构建，保留但不作为最终版本。Windows与WSL两侧稳定kernel/.config/root/system八项前后哈希均一致。

原失败均保留：早期host桩缺常量/名字冲突、配置工具拒绝不在目录中的绝对fragment（改用正常命名设备fragment，未放宽解析器），以及上面的真实全1过滤缺口。独立只读复核在哨兵补测前未发现确认问题；该结论不替代后续补测，最终修正以r2实际C回归与目标链接验收。

**当前只完成实现、host与目标链接。** 未进行新代码QEMU/真机功能验收；TSENS转换新鲜度、真实低电/高温触发、GPIO恢复和最终退出能力仍需独立验证。Camera缺失状态、SMMU槽位归属/恢复阻塞不因健康条件通过而消失。thermal/battery仍partial，camera仍missing；源与生成文档同步，不提交、不推送。

## 健康保护与试验准入复核（2026-11-15，回到HakiOS主线）

**结论：现有证据不足以把HakiOS运行期监测当成Linux RAM包或Camera/SMMU写实验的启动准入。本轮不放行新上机；暂停把Linux quirk导出作为HakiOS移植的必经前置，不再机械要求用户往返Nura。** 300秒门槛没有被删除/延长，旧包、冻结工具和历史批准记录保留；本次仅源码/证据复核、host验证及事实文档纠正，无手机命令、无驱动修复或新镜像。证据 `work/hakios-health-admission-20261115/`。

### 已经存在的HakiOS能力，不应被Nura诊断路线掩盖

- **BQ电量读数和系统接入已真机观察。** 计划4.7及11-08日志 `131958-run.log` / `132527-run.log` 记录SOC/电压/电流/电池温度、HakiosBattery/powerd/IOPS；11-11 `logs/231831-run.log:79–81`再次读到100%与31.2℃。不需要Nura才能让HakiOS读电量。充电控制及真实低电退出仍未验收。
- **SoC TSENS读数已真机观察。** 同一11-11日志`:74–75`记录thermal_stop=95、21个有效读数，最高39.4℃。固定fajita DT实际是TM0 **13路**、TM1 **8路**，不是27路硬件中坏了6路；本轮DT/C表核对证实当前通用27项表涵盖全部21个实际ID，但另外6项来自参考机型，部分名字也不是SDM845功能映射。例如bank0/id11、12实际是GPU温区，当前标签是cpu-1-4/5。完整比较在 `verification-r2/tsens-map.json`。
- **Nura的23温区是21个SoC温区＋PMIC＋电池的Linux枚举。** 该收集器为了完整性固定23项，不是项目要求HakiOS实现23个同名sysfs节点，更不是iOS移植前必须先运行Nura。HakiOS健康契约应根据本机真实传感器与明确安全范围定义；不能以这个认识为理由偷偷降低现有Linux包的23项要求后上机。

### 当前代码的真实保护边界

这些能力都受运行参数门控：`battery=1 battery_bq=1`才启动fajita电量计；仅设置battery_stop不等于启动了测量。thermal需要thermal=1，源代码默认停止阈值105℃，项目95℃策略必须通过thermal_stop=95明确传入并核对实际日志；11-11日志确实传入95，但不是所有构建/启动都自动如此。

1. `devices/fajita/drivers/power/hakios.bq27441.c:243–282`在线程里先识别USBIN、映射GPIO，再立即首采、每5秒重复。`:199–202,254–267`对SOC<=20、温度>=60℃/OT标志或三次采样失败请求退出，**不因USB连接而豁免**。失效经battery.c:202–210撤销valid/SOC。可是线程创建失败只记日志，启动函数不向调用者提供ready结果；没有“首样本已有效”的同步契约。I2C采样会暂时控制GPIO55/56并恢复，不是无硬件写的测量。
2. 通用 `drivers/power/hakios.battguard.c:75–95`仅在有电池、SOC合法且**无charger**时累计低电三次；未知SOC也不会触发该guard。首轮是延迟poll后才看数。当前fajita的BQ专用保护与这个通用guard是两条不同路径，不能将通用guard的局限误报成BQ也没有保护。文件头“COMPILED ONLY”已落后于11-11读到100%的日志，但没有因此获得真实低电退出验收。
3. `drivers/power/hakios.thermal.c:179–207`过滤无效status；若全部无效，增加reads后直接返回，**保留上次maximum和list**，没有本轮失效标志或采样时间。`:221–236`是在三次有效高温时请求loader_return，不是瞬时熔断。实际C host harness复现：先30℃，再全部invalid，结果仍max_mc=30000、reads=2、stop_calls=0；三次95℃只证明调用了mock loader_return。不是传感器故障的真机复现，也不是关机验证。
4. 热监测挂在EARLY_BOOT，而BQ从input_init创建异步线程（input.c:289）。单纯启动顺序、`cam_after=20`都不是健康屏障。当前相机 `physical_authorized()`（camera_imx371_hw.c:659–674）检查隔离/竞争者，不检查健康；worker等待后`:827–835`直接进入`:705–709`的capture路径。函数名admit_capture只保证一次性/并发占用，不代表温度和电量已准入。
5. `loader_return.c:392–469`先停止/清理资源；若清理未确认，进入MEDIA QUIESCENCE UNCONFIRMED并停在WFI，不跳回loader。11-11原始日志`:8991`确有该隔离行为。**返回loader也不是关机或充电；请求退出不等于已经退出。** 这些XNU回调更不能保护另一个独立运行的Linux内核或早期挂起。

### fastboot与300秒的证据界限

- 已有11-11原始预检 `work/imx371-r3-phone-precheck-20261111/evidence.md:15–19`：battery-voltage=4288mV；battery-soc/battery-temperature均返回GetVar Variable Not found。电压不是SOC或芯片温度。本轮没有重查手机，所以只将此作为**历史支持范围证据**，不声称所有OEM接口都不支持。
- 11-15这次真实fastboot观察仅证实serial/product/解锁/512MiB容量与空版本，**没有新增SOC/温度来源**。空版本已被用户接受记未知，不改变健康证据不足。
- 当前300秒来自 `tools/smmu-attended-session.py` 的MAX_AGE及转场审批检查，是软件策略上限；没有测得温升/耗电变化界限、传输延迟或厂商规格来证明“299秒一定安全、301秒一定危险”。本轮没有依据另造一个更长数字。不能借“不是硬件时限”把旧值当新值；也不应继续让这个临时策略主导移植进度。
- 对未来HakiOS运行期状态，软件读数时间戳只能说明何时读取，**不自动证明硬件转换的新鲜度**；还需核实来源、有效位、引擎状态/更新行为及覆盖范围，不能只加时间戳便宣称完成保护。

### 明确准入决策与下一项代码范围

| 对象 | 本轮结论 |
|---|---|
| 现有Linux RAM quirk包 | 暂停推进；保留为可选诊断，不因已有包而强行安排上机。没有当前有效准入证据，也不能借用HakiOS监测来放行它。 |
| 原Camera/SMMU写实验 | 不放行；除健康同步准入外，槽位归属、其他有效stream影响与恢复仍是独立阻塞，修好健康也不自动解除。 |
| HakiOS健康能力完善 | 应成为下一项集中代码工作：统一来源/有效性/采样代次，SDM845准确21路映射，无效/未就绪/超期明确拒绝，主动路径开始前同步检查。 |
| 后续HakiOS健康诊断真机轮次 | 只验证健康就绪/错误处理，不启动Camera；必须先完成上述代码/失败分支验证、冻结配置和新当轮确认。本轮没有给它签发启动许可。 |

下一项实现的完成条件应是：监测未启动、线程失败、缺失/过期/非法数据时，主动路径的MMIO/供电回调调用次数为零；首次有效读数不是靠sleep猜到；有效热值/低电条件进入真实停止链，但硬件恢复层级仍单独验收。Nura可用于一次性对照或已有测量来源，**不是系统依赖**。Linux软件quirk若读取成功，只能证明该次native probe选择了分支，不能单独区分S2CR写被转换/被忽略，也不能证明slot9可写，故不值得无限扩展其启动配套来替代HakiOS本身的准入工作。

本轮重跑已有23项battguard host检查并增加2项实际thermal函数检查，ASan/UBSan通过。首轮新harness缺NSEC_PER_SEC模拟定义而编译失败，原日志保留；修正仅在新冻结host脚本，未动驱动。`device.conf`的thermal验收范围收窄为partial：保留真实readout已通过的事实，不把阈值参数存在说成保护动作已验收；生成设备文档已由docs-gen更新并检查通过。无目标重建、QEMU或手机测试，无提交推送。

## 当前Nura健康预检通过（2026-11-15，未启动诊断内核）

**空版本处理已单独获准；下一步仍需新健康。** 用户针对实测空version-bootloader明确选择“接受版本未知，继续准备”。维护入口新增会话绑定的明确policy字符串，仅允许该响应字段明确存在且为空；缺失/重复响应、其他空字段和generic true均拒绝。接受时只记UNKNOWN_USER_ACCEPTED，boot审批仍hardware_verified=false。35项host mock测试通过，未手机调用；`work/smmu-attended-live-20261115-r2/frozen-tools-v2/`为新冻结入口，`session-v2/`已用真实原bundle离线prepare。旧kit工具/镜像和历史拒绝记录不改。下一轮必须使用v2入口并记录该真实选择；300秒健康窗口、设备/解锁/下载容量、fastboot可执行文件哈希和单次启动限制完全保留。冻结时一次Git LF/CRLF提示被空stderr断言误判为失败，已保留日志并以只读autocrlf=false校验区分，无实际空白错误；见version-policy-final.json。当前未启动内核，不复用过期健康。

**r2后续真实fastboot元数据观察完成，仍无boot。** 用户再次确认物理冷启/在场及单次RAM批准。首个本地检查UTC16:38:30时健康年龄297.4秒，剩余不足3秒，未在300秒窗口内完成启动准入；没有抢时启动。UTC16:39:47只进行独立只读metadata观察，明确不是有效启动预检：设备serial与期望相符，product=sdm845、unlocked=yes、secure=yes、max-download-size=536870912（512MiB），候选boot.img为6467584字节；version-bootloader返回空字符串。7条命令exit0，完整响应在 `work/smmu-attended-live-20261115-r2/fastboot-observations-01/result.json`。空版本不伪装成已验证，非空版本门槛未修改；先保持设备fastboot，待用户决定是否接受版本未知的首轮兼容性试验限制，再安排真实健康重采。无boot、内核上传、分区写或重试，hold-01.json记录两项阻塞。

**r2重采通过。** 用户重新启动Nura后，用上次地址192.168.70.24尝试并通过固定host-key/model校验；新boot_id与r1不同，本次前后一致，exit0。采样UTC2026-11-14T16:33:33.016504Z：SOC77%、电池28.7℃、23个必需温区最高35.8℃、直接PMIC IIO31.835℃。`work/smmu-attended-live-20261115-r2/health-01/health.json`是新实测receipt，原始stdout/stderr/命令/哈希均保留；没有改旧样本时间。仅采健康，未查询USB、重启或boot；仍须本轮重新确认的物理冷转场/试验批准，并检查样本不超过当轮窗口上限300秒。

**后续停在启动前：健康超窗（2026-11-15）。** 用户明确确认在场、完整关机/冷启原厂fastboot，并批准本轮原厂ABL单次RAM试验及初始化/ADC采样。主机本地检查时UTC16:27:37.720139，最新health-02采样开始UTC16:06:08.622815，已过去1289.1秒，超过约定300秒上限。故未执行任何fastboot查询/boot、未上传内核，preflight和boot-attempt标记均不存在；冻结工具哈希一致。此处原厂fastboot状态仅为用户报告，未独立观察；不修改receipt时间、不扩大窗口或自动重启。需新的真实Nura健康样本和重新确认的冷转场，证据 `work/smmu-attended-live-20261114-r1/hold-01.json`。用户的本次批准不被伪造成健康通过或无限期执行许可。

用户提供当前Nura地址192.168.70.24后，仅通过已固定host key的普通user SSH执行身份/健康采集，未USB查询、重启、切换fastboot或boot诊断内核。证据 `work/smmu-attended-live-20261114-r1/` 保留任务开始日期；采样时间UTC2026-11-14T16:01:18.537181Z，按采样开始计龄，不自动延长有效期。

机型OnePlus6T，运行6.14.0-rc5-sdm845；身份和健康采集boot_id一致。SOC78%，电池26.8℃；必需23温区完整、最高32.2℃；唯一已绑定ADC@3100的直接IIO PMIC温度28.859℃，不是仅用alarm默认值。SSH/健康采集exit0；启动参数中的serial只作为期望值，仍须当轮fastboot独立比对。

交接前实际另采 `health-02/`（UTC16:06:08.622815Z），同boot_id，SOC77%、电池26.4℃、23区最高31.9℃、直接PMIC27.829℃；`latest-health.json`指向最新receipt，health-01保留未改时间戳。

冻结现场工具及bundle哈希复验通过，本地 `session/` 已prepare，exit0，尚无preflight/boot记录或boot-attempt标记。只有PRE_TRANSITION_NURA健康证据，不是fastboot实时温度或执行批准；超过当轮认可的短转场窗口（工具上限300秒）必须真实重采，不能改时间戳放行。后续仍需用户在场、物理冷启原厂fastboot、核验设备并明确批准本轮native RAM试验。camera仍missing，未读取A级quirk，未写分区、未commit/push。

## 有人值守RAM试验软件准备完成（2026-11-14，尚未上机）

**本轮已交付真实Android boot.img、独立整核、诊断DT、最小RAM PID1、健康采集、USB接收和单次会话入口。下一轮进入真实设备预检，而不是再重复零散软件准备。** 用户明确选择“允许有人值守的分阶段测试”：允许准备必要共享初始化/ADC采样写，必要时人工物理冷启动；不是本轮手机执行授权，也不是宣称自动恢复已经实现。旧“无人值守且不新增PMIC写”的NO_GO结论仍适用于旧约束，不能改写历史验证。

### 固定产物与验证

统一证据 `work/smmu-attended-ready-20261114/`，现场顺序见 `RUNBOOK.md`，允许操作与未验证边界见 `route-review.md`。bundle恰好包含五个payload及manifest，无旧Nura启动脚本或模块。

- `bundle/boot.img`：**6467584字节**，SHA256 **8378571c44449145a326452dd0e0715d1d0efccfbd440e980756b83d3d497733**。
- manifest外部pin：**a3bedd77b3ba6abdd12565a944b6c1129e766688f43d92dd29fde2de8e88dfcb**。
- release：`6.14.0-rc5-sdm845-smmu-ram-20261114`；GNU build ID：`1676fcdb4d0793224788c834bf5dd91ff6eb63f8`。
- 新源码在 `~/smmu-attended-20261114/linux`，输出独立out，固定A4 commit后应用Stage-A/GCC/PMIC三补丁；旧完整源码树及旧诊断产物未改。整核Image/vmlinux链接**exit0**，不是仅对象编译；新profile禁NET/SMB，未使用旧SMB单对象编译规避参数。
- 原始Image SHA256=`bcbc40c065bb37fd23e6e34301665c2d0dda7e147f741fe9a4ac3f327911fe7d`；config=`faa60080b6b1da6e3ccc9e6429961c41db1adc927c8aea82ec9c4e08f7bedee0`；DTB=`21d1e0730a8982a817776d601ec07e266a9b778df3618276d7f29561d32b4ff8`。已验真实ELF/关键诊断符号、Image头/release/内嵌IKCONFIG、gzip+DTB、canonical最小CPIO、v0 size/padding/ID与包内逐字对应。
- Windows现场入口对**真实bundle**执行离线prepare，exit0，证据 `real-bundle-test/`。该测试serial明确OFFLINE_VALIDATION_NOT_FOR_BOOT，不能拿去上机。清单一致性不是硬件安全认证。
- 原样生产Image及initramfs在无磁盘/网络/USB passthrough的QEMU virt运行，QMP观察guest-shutdown、exit0（`qemu-production-r1/`）。强制ttyMSM0在virt不存在，没有PID1原因日志或A_INFO，不把此烟测说成fajita功能验收。前轮旧Image的BOARD_ERROR日志仍是不同轮次证据。

### 这次解决的具体软件缺口

1. `tools/linux-smmu-pmic-diag.patch`：新增默认n、内建依赖及boot-only/fajita门控；只允许PM8998 SID0、rev2 ADC、base3100、die-temp channel6。保持源码原ADC配置/触发序列，polling而不mapping/request外设IRQ；转换/缩放错误全会话latch，重绑不清除，不做盲写恢复。alarm不改阈值/使能，不初始化IRQ，getter在注册期间也必须真实ADC或报错，不再回退37℃/stage。297项实际C断言和config-off检查通过，ASan/UBSan通过；r1/r2测试桩编译错误与r3成功均保留。补丁hash=`2a1362fbf483eb95691bdec059f35c774697a1f2ff3f96ca08c98d2519fd4728`。
2. `tools/fajita-smmu-attended-profile.py`：恢复PMIC ADC/alarm及完整PMIC温区，在DT中删除这两个外设的interrupts/interrupt-names，避免probe前IRQ mapping；21项实际配置/DT正负检查通过、olddefconfig幂等、DT roundtrip通过。恢复GPI provider只为已保留电量I2C，两条活消费者引用均指向该总线，不再留“固件选择GPI就必然无provider”的缺口；真实模式/数据仍待手机验证。23温区要求没有缩减，THERMAL_EMULATION关闭。
3. BLOCK/MTD/MODULES/NET/MEDIA仍关闭，Camera/UFS等叶入口及Camera专属GPIO/供电节点保持禁用。共享GDSC/RPMh/普通时钟、Apps SMMU、TSENS、SPMI host、I2C/GPI与USB的正常原生初始化**保留并明确列为试验操作**，不再声称全启动只读或所有共享Camera电源完全不动。原r4单槽/Camera捕获实验不恢复。
4. `tools/smmu-nura-health.py`与测试：普通user/固定SSH host key，采集当轮boot_id前后、SOC、电池和23区；额外要求唯一已绑定ADC@3100的直接IIO温度，避免Nura alarm默认值冒充PMIC实测。6组解析/拒绝测试通过，本轮未SSH。未来读Nura现有thermal/IIO接口也会触发正常驱动ADC转换，清楚标注。receipt按采样开始计龄，不能冒充fastboot实时温度。
5. `tools/smmu-attended-session.py`与测试：30项全mock测试通过。真实包反向解析；固定serial/read-only getvar校验product/解锁/版本/download-size；fastboot路径和SHA在preflight/boot间不变；详细当轮人工审批+独立CLI确认后只尝试一次，先落盘并fsync标记，超时或失败仍耗用。日志接收限唯一0525:a4a7，保留DTR/ioctl控制写事实；断开仍保存原始数据及解码，不能把断开当关机。所有phone/串口操作本轮均未执行。

### 下一轮准入与未验证项

用户先正常进入Nura并提供当前IP、确认在场；得到真实健康后，再按已核实流程物理关机进原厂fastboot，核对设备/解锁/容量。前置健康源为PRE_TRANSITION_NURA，必须明确批准具体短转场窗口（工具最多300秒）；不能修改时间戳续期。接收器在fastboot确认后、boot之前启动。

需要本轮特定bundle/serial/session的真实批准，尤其明确接受**原厂ABL首次RAM兼容性试验**，不能沿用XNULoader Mach-O/ram-only marker。v0参考地址字段只是格式事实，真实ABL放置、USB送达、23区真实读数与退出/物理恢复仍是待测项；未批准此原生路线则拒绝。90秒用户态窗口/host timeout/QEMU关机均不是手机硬件自动退出保证。采样配置不自动恢复，退出不确定由在场用户物理恢复，无重试/第二次内核。

PMIC及Nura测温的窄范围provenance已登记，无存储写权限扩大。全仓provenance既有mkdatavol.py、sparse-split.py两项失败原样保留，不补flash白名单制造通过。现场pyserial3.5通过已有uv安装进现有.venv；最初pip缺失失败已记录，没安装到系统Python。稳定产物哈希、完整差异及最终工具冻结索引在本轮final记录。未连接手机、未读取真实quirk、未刷写/切槽/重启，camera仍missing，未commit/push。

## 共享provider整改第一步：GCC门控与PMIC约束收敛（2026-11-14，整包仍受阻）

用户在上一轮说明独立诊断源码整改范围后要求“继续下一步”。本轮实现局部GCC源码门控，不将该要求视为手机启动、PMIC采样写或共享资源接管授权。证据 `work/smmu-provider-guard-20261114/`；没有修改固定Linux基线树、旧profile、PID1或稳定产物，没有生成新完整内核/boot.img。

### 已实现并验证：只移除明确的GCC初始化操作

维护补丁 `tools/linux-smmu-gcc-diag.patch`，配套 `tools/linux-smmu-gcc-diag-test.py`。三文件补丁：qcom clock Kconfig、gcc-sdm845.c和局部helper头文件。

- `CONFIG_SDM845_GCC_SMMU_DIAG`默认n，依赖内建SDM_GCC_845、ARM_SMMU_SW_STATE和OF；只有配置开启且boot-only `smmu_ram_diag=1`才启用排除。不是运行期可写参数，状态位进入ro_after_init。配置关闭或未请求时保留正常初始化行为。
- 请求非法/重复、机型非fajita、controller非SDM845、匹配descriptor异常时，在映射寄存器前失败。分配失败保留错误，不继续初始化。
- 为本次device克隆descriptor和时钟指针表；仅去掉Camera AHB/AXI/XO三个注册项，不修改共享静态表、时钟init flags、寄存器数值或其他时钟。AHB/XO不再因CLK_IS_CRITICAL注册而启用；AXI也不向该诊断provider注册。
- 诊断模式跳过原probe的0x09ffc、0x71028两处MMSS/GPU GPLL0写；普通模式仍走原写路径。**后续GDSC/common注册仍会执行；这不是全部GCC无写，也不是资源所有权证明。**
- `git apply --check`通过。host-r1执行实际patched helper和probe的27个n/y场景，ASan/UBSan通过；覆盖非法/重复参数、身份、两次分配失败、map/DFS/common失败和原表保持。host mock不替代真实clock core/GDSC。
- target-r2用完整真实Linux Kconfig根加同等条件新声明，n/y只有该符号一项差异。两档在隔离输出中以真实Kbuild生成内建AArch64 gcc对象，非MODULE；y有early setup/ro_after_init，n无诊断状态/入口符号。只是对象编译，不是完整链接或QEMU。首次target-r1把带mainmenu的根Kconfig作为嵌套source导致语法错误、make exit2；原日志保留，r2复制根声明内容后通过，未修改基线Kconfig。

补丁尚未应用进旧完整Linux源码树或旧profile，不清除旧打包闸门中的GCC阻塞，也不把旧Image当新实现；后续集成必须重新固定输入/编译/校验。

### GDSC/RPMh不能伪造成功来绕过

固定Linux源码 `drivers/clk/qcom/common.c:314–327` 在clock注册前调用gdsc_register；`gdsc.c:403–506`包含GDSCR等待/控制字段更新、投票、保留位及电源操作。只跳过两处probe写或删critical flags不覆盖这些路径。没有证明固件状态/投票所有权和恢复，因此本轮不以空回调替代power_on/off，也没有全关共享provider。

`drivers/regulator/qcom-rpmh-regulator.c:163–174`将请求送入rpmh_write/rpmh_write_async；`:197–226`查询的是软件缓存，`:450–452`初始enabled=-EINVAL、voltage_selector=-ENOTRECOVERABLE、mode=INVALID。它们不是当前固件供电/电压读回。缺失状态不能改成“已启用”，也不能在吞掉写错误后返回成功；共享USB/SoC供电与恢复缺口保留。

### PM8998真实温度与“无新增PMIC写”存在不可兼得条件

只读审计报告 `pmic-audit/audit-results.txt`、源码摘录/哈希 `source-evidence.txt` / `audit-manifest.json`：18个相关文件与固定commit一致，结论为SOURCE_VERIFIED而非实测。

1. `qcom-spmi-temp-alarm.c:206`的get_temp经IIO进入 `qcom-spmi-adc5.c:236–270,314–352,435–471`，真实采样先写SID0 **0x3142–0x3147**，包含channel、enable、conversion request。轮询也不消除写；现有错误退出未恢复全部采样前配置。
2. alarm probe还写 **0x2440**关断/阈值策略和 **0x2446**使能；thermal/ADC IRQ配置、激活、确认、屏蔽也经SPMI写PMIC。只删alarm write或只禁IRQ均不构成只读测温。
3. 无ADC路径返回默认**37℃**或alarm stage/历史估值。当前critical125℃路径首级报警阈值可为105℃，所以stage0不能排除95–105℃；默认37℃虽能通过PID1数字比较，却不是安全证据。仅跳过init还可能持续返回默认值。
4. 裸读ADC结果/EOC没有本轮通道、采样年龄和有效性契约；不能假定固件持续刷新。原始alarm状态可作补充诊断，但不能冒充pm8998-thermal的真实温度。

因此保持原23温区健康要求和失败即停；不启用PMIC路径、不改95℃阈值、不以其他温区/旧值代替。下一项不可由代码猜测消除的前提是：**为真实测温建立受限ADC写的明确授权、通道所有权、超时/恢复方案，或证明一个具备新鲜度/有效性契约的既存只读温度源。** 本轮没有这类硬件授权或恢复证据，故整包仍BLOCKED_SAFETY；USB、GENI电量通道和真实退出的旧阻塞也未消失。

无新增PMIC/存储写权限，provenance.allow未扩大；没有改HakiOS驱动注册或生成参数目录。camera仍missing，计划与本专项同步，未上手机、commit或push。

## 诊断DT/配置与最小RAM用户态实现（2026-11-14，软件组件已验证，整包受阻）

**已交付独立配置/DTB、静态AArch64 PID1、最小newc/gzip initramfs及离线帧解析/打包检查；没有生成可上机boot.img，也没有读取真实quirk。** 用户授权本轮诊断副本隔离及本地验证，不是手机启动或共享GCC/GDSC/RPMh驱动整改授权。工作区证据统一为 `work/smmu-ram-safe-20261114/`；camera仍missing，硬件仍BLOCKED_SAFETY。

### 本轮实际交付与验证层级

- `tools/fajita-smmu-ram-profile.py`：从固定Linux源码/旧诊断配置派生，经过真实olddefconfig和DT工具回验。最终 `profile/r6/` 禁用329节点、9个Camera fixed regulators、Camera-only RPMh ldo21/lvs1；保持共享LDO1/SMPS3/BOB及原GPIO/电压/时钟数值，memory/reserved-memory不变。781个原m先关闭，只有BQ27XXX/I2C两个恢复内建。MODULES/BLOCK/MTD/NET/RPMSG/WATCHDOG等关闭；USB_CONFIGFS=n但libcomposite所需CONFIGFS_FS=y如实保留。52项静态正/负检查通过，不是完整内核链接或硬件隔离验收。
- `tools/smmu-ram-init.c` / `smmu-ram-init-test.py`：PID1、机型、独立release和固定cmdline门控；仅一次读取A级JSON，严格schema和安全字段校验；健康采集缺失/错误拒绝，SOC低于20或温度达到95℃停止。23种必需thermal type按身份匹配而非编号。无shell/子进程/模块加载/块设备/持久挂载/网络/串口命令；只有固定RAM结果、console和ttyGS0输出。90秒用户态窗口不保证中断内核阻塞；只请求一次poweroff，返回即标未确认并隔离，不重启或重试。
- PID1最终 `pid1/r6/`：788 JSON、45参数、890实际C进程场景通过，ASan/UBSan及Python/zlib独立帧校验通过。r5静态AArch64 ELF复用前核对源码、测试及ELF哈希，再检查无PT_INTERP/PT_DYNAMIC及禁用的进程启动符号。源码级系统调用白名单不是seccomp或目标动态trace。
- `tools/smmu-ram-pack.py` / `smmu-ram-pack-test.py`：ELF包络、精确newc白名单与canonical字节回验、合成Android v0/4096格式、长度/ID/padding/边界/拒绝测试；5组测试通过。首轮恶意mode触发OverflowError，补显式范围拒绝后原测试通过；初始失败事实见 `pack-first-failure.txt`。CLI只有initramfs和check，没有boot/flash或绕过选项。v0函数只做离线格式原语，不证明ABL实际落点。
- `initramfs-r1/initramfs.cpio.gz` 只含5个目录、console字符节点及/init（加trailer），没有旧Nura脚本、模块或root UUID。gzip SHA256=`7b2dc009bd35e43b5fab518bd1357ab3cde78ebe6b616b69ace294d515c97abb`；init SHA256=`892ba1ead60f5e7c8f4d95468581b57bc56f362410493a1150773a8c12ee74d2`。
- `tools/smmu-ram-frames.py`：只解析已捕获文件，不开串口、不发命令。按长度/CRC32/结束标签校验，保留截断和损坏错误；解析host样本4帧成功。传输帧完整不等于A级schema、硬件功能或关机通过。
- **真实AArch64 PID1拒绝路径QEMU通过**：复用11-13旧诊断Image，在virt/GICv3/cortex-a72、无磁盘/网络/USB passthrough环境加载新initramfs，PID1输出BOARD_ERROR，虚拟PSCI关机，QEMU exit0，未输出A_INFO。完整命令/退出码见 `verification-r1/commands.json`，原日志 `qemu-reject.stdout.log:280–287`。不是新隔离配置内核启动、fajita成功路径或手机poweroff验收；r5 ELF文件名NOT-RUN仅代表产生时状态，本轮已在QEMU运行该文件。

### 打包闸门仍拒绝的具体原因

`gate-r1/result.json` 为BLOCKED_SAFETY、exit3。除旧Image与新profile的release/config/DT哈希本就不同外，profile保留以下源码或硬件缺口，不能通过改布尔字段清空：

1. **GCC Camera AHB/XO仍CLK_IS_CRITICAL**，即便CCI/CAMCC/CAMSS禁用，也可在共享时钟注册时prepare/enable。GCC probe另有MMSS/GPU GPLL0无条件写。三个ignore_unused参数不拦截初始化。
2. **共享GDSC/RPMh初始化仍有写入与影响范围未证明**；禁用叶节点不等于共享provider不写，也不能全关共享电源来掩盖问题。本轮没有修改这些驱动。
3. **集成时发现明确的健康集合冲突**：profile关闭QCOM_SPMI_TEMP_ALARM和pm8998-thermal节点，PID1仍要求该type，因此当前组合即使其他健康通道正常也会THERMAL_SET_ERROR。没有把23项要求降成22项来伪造通过，也没有未经核对启用PMIC写路径；这项须与PMIC观测方案一并解决。
4. 电量I2C根据固件GENI模式选择FIFO/GPI，GPI provider禁用时不能保证可读；真实USB ACM枚举/日志取得未验收。BQ驱动约5秒缓存不是瞬时健康证明。
5. 真实ABL内存放置、早期hang、可靠关机/恢复仍未证明。用户态deadline、主机timeout、虚拟机关机都不能替代手机硬件恢复。

**本轮停止在受阻组件交付，不把已知不合格profile再编成“可上机”包。** 后续范围决策是是否允许仅在独立诊断源码中审查并门控共享GCC/GDSC/RPMh及PMIC观测相关早期路径；不是恢复Camera全链路，也不是允许任何真实寄存器实验。普通fastboot确认仍不足以放行。

稳定HakiOS四产物与11-13归档哈希一致（不是本轮伪造的前后快照）；旧诊断Image/config/DT和Stage-A七文件未变。早期PID1 /tmp证据丢失如实记录，r5/r6持久证据保留；r5曾在~/hakios下新建本轮目录但未改既存文件，未清理。未连接手机、未刷写/切槽/软件重启，未commit/push。

## RAM启动打包与安全审查（2026-11-14，NO_GO / BLOCKED_SAFETY）

**当前镜像＋原DTB＋旧Nura ramdisk不能作为本专项的安全RAM启动包。** 不是再确认一次fastboot就能放行：已找到相机供电GPIO自动初始化和持久根文件系统启动路径；日志/健康/退出也未形成可验证闭环。本轮仅审查，未生成boot.img、修改内核/DTB/initramfs、连接手机或执行其中任何脚本。证据目录 `../work/smmu-ram-boot-review-20261113/`保留任务开始日期，审查收尾为11-14。

### 1. 打包格式有参考依据，但不是实际RAM放置或启动验收

对历史 `work/nura-boot/boot.img` 做有界离线解析：Android header **v0**、page **4096**；kernel段为gzip内核后附fajita DTB，ramdisk为 **Zstandard压缩的newc CPIO**，不是gzip、不是HKUB。v0 payload SHA1 ID校验吻合；它是完整性校验，不是签名验签或bootloader安全证明。

| 历史头字段 | 读取值 | 限定解释 |
|---|---|---|
| kernel_addr | 0x8000 | 仅头字段，不认定为实际物理落点 |
| ramdisk_addr | 0x01000000 | 同上，不直接用于内存重叠结论 |
| second_addr / second_size | 0x00f00000 / 0 | 无second payload，非零地址是历史格式事实 |
| tags_addr | 0x100 | 未验证ABL的解释/重定位行为 |
| kernel payload / ramdisk | 15299361 / 11302628字节 | ramdisk解压27927052字节 |
| 新诊断kernel payload | 14646782字节 | 不能原位替换后保留旧size、offset、ID |

新Image头effective_size=39321600，小于历史Image的48234496，但**更小不等于已证明内存放置安全**。这些低地址字段不能自行加RAM基址解释；必须确认实际ABL/U-Boot路径和RAM布局。历史boot.img来自Nura文件系统，并未直接证明其Android头与当前boot分区完全相同；此前运行kernel build ID匹配也不证明包装头/ramdisk的RAM启动行为。

候选包装规范可以按v0/4096建立：kernel用已核验的`Image.gz-dtb`，ramdisk必须另做专用RAM用户态，所有size/page padding/ID/整体SHA256重新计算并解包回验。`devices/fajita/prebuilt/mkbootimg.py:185-263,477-563,624-632`可作为格式参考，但不能直接用默认值：其默认base0x10000000/page2048与历史头不同，second缺省时会写地址0；这些差异必须显式处理。v0不写独立`--dtb`段，不能只传该参数却忘记附加DTB。该实现v0/v1/v2命令行分两段各带NUL，原始编码文本最大1534字节；仍须参数白名单，不能只靠长度检查。

以上是候选数据格式，不是获准执行的打包/boot命令；本轮没有产出新启动容器。

### 2. 不能复用HakiOS loader流程或其RAM-only承诺

`tools/mkubootimg.py:7-8,82-114`包装的是gzip U-Boot＋DTB和HKUB容器，HKUB中是loader.efi/XNUP，不是Linux initramfs。不能把`-u`伪装成Linux Image来复用整个流程。

`xnuloader/loader.c:2943-2946`明确拒绝非64-bit Mach-O内核。Linux ARM64 Image不是Mach-O，`xl run`、Apple设备树、loader_return以及`xl log`不能未经验证套用。`xnuloader/ramonly.h:1-4`也明确其不是任意内核沙箱；它限制loader路径，并不拦截Linux原生UFS/驱动MMIO。

XNU的`ufs=0`、`thermal_stop=95`、`battery_stop=20`、`loader_return_after`也不能当成Linux已实现的保护；必须核对新内核/专用PID1实际解析和执行的机制。

所以不能放宽Mach-O检查、改用普通loader或绕过`ram-only=1`校验。原厂ABL直接RAM启动v0 Linux容器可列为更短的候选路线，但它不继承XNULoader的块写拦截，必须独立建立并验证Linux安全配置。旧计划操作手册中以软件reboot轮换会话的历史文字不适用；新会话/物理冷启动以AGENTS.md的严格规则为准。

### 3. 旧Nura ramdisk不是RAM-only诊断用户态

解码后的脚本仅保存为脱敏文本，未执行。原cmdline含console以及pmos_boot_uuid、pmos_root_uuid，pmos_rootfsopts为defaults；不复制这些存储选择参数。CPIO包含`init_2nd.sh`，因此`init:38`经`init_functions.sh:310-316`直接进入第二阶段。

实际路径（相对`container-audit-r2/`的脱敏文本，行号保持）：

- `init_2nd.sh:14`先启动udev；`init_functions_2nd.sh:17-19`触发所有设备add事件。debug-shell判断在后面，**不是阻止早期probe/自动加载的门控**。
- `init_2nd.sh:47-53`进入根分区发现、清理/扩容、解锁、文件系统扩容、挂载；`init_functions.sh:515`有e2fsck自动修复，`init_functions_2nd.sh:113-124`有resize2fs/resize.f2fs路径，分区扩容函数还含有条件执行的parted。不能因为可能“无需扩容”就认为写入不可达。
- `init_functions.sh:675-704`明确构造读写根挂载；`init_2nd.sh:59`还可能读写挂载boot，最后100行switch_root进入完整系统。
- `init_functions.sh:1321-1327`失败路径导出日志、进入debug shell后无限循环，不是有界退出。
- 旧ramdisk仅含4个旧release模块（触觉/uinput/RMI），目录为6.14.0-rc5-sdm845；新内核release不同，不能混用，也不能把935个新模块全部灌入并允许udev自动加载来“补兼容”。

这些是可达代码路径，不表示本轮发生了分区写。结论是**禁止整体复用旧ramdisk、旧init脚本或直接switch_root到Nura**。只追加`ro`、`pmos.debug-shell`或`arm_smmu.sw_state=1`不能修复该边界；fsck/resize发生在挂载之前，且内建驱动在PID1之前已运行。

### 4. 当前内核/DT有独立于相机模块的副作用

当前config中CCI/CAMCC/CAMSS及IMX371/376等为m，但 `CONFIG_REGULATOR_FIXED_VOLTAGE=y`、PINCTRL_SDM845=y、REGULATOR_QCOM_RPMH=y。DT根节点的相机fixed-regulator未disabled：

- `/front-cam-vdig-regulator`：TLMM GPIO117、active-high、regulator-boot-on；
- `/front-cam-vana-regulator`：TLMM GPIO104、active-high、regulator-boot-on；
- 其他相机固定供电GPIO8/27/79/78/77/40/31也有自动初始化路径，无boot-on的初始逻辑值为低，**拉低同样是写入**。

固定commit `sdm845-oneplus-common.dtsi:242-337`、`drivers/regulator/fixed.c:195-196,299-321,393-397`证实：内建fixed-regulator注册不依赖CAMSS/sensor模块，满足provider依赖时会以GPIOD_OUT_HIGH/LOW获取并初始化GPIO；unused-regulator清理还可能改变状态。不能假设probe失败或延迟就安全，也不能把此源码反证说成已经真机测得电压变化。

CCI和CAMCC节点也可用；模块一旦加载，CAMCC probe配置PLL（camcc-sdm845.c:1714-1738），CCI probe启时钟、reset/init并写IRQ/timing寄存器（i2c-qcom-cci.c:588-619,249-288）。driver core还可能在probe函数前应用default pinctrl。因此“不加载Camera模块”或只在probe函数体里加门控不足以满足“不碰Camera”。

### 5. 存储、日志、健康与退出门槛

| 条件 | 当前审查结果 |
|---|---|
| 内核与DT输入完整性 | 已有离线证据，本轮再次核对；不代表安全启动 |
| 不碰Camera | **不满足**：内建fixed-regulator自动GPIO路径明确存在 |
| Linux侧分区写不可达 | **未建立**：UFS/PHY/SCSI/块磁盘内建且DT可用；旧ramdisk还具有明确持久FS操作 |
| 原生SMMU行为 | **非只读**：正常probe会写S2CR、条件CB以及全局初始化；A级export只读不改变这一点 |
| 日志取回 | 只有serial console/128KiB printk/4MiB RAM ramoops等基础声明，实际通道及早期故障取回未验证 |
| 95℃/20%保护 | **未建立**：TSENS内建，但DT critical为110℃（PM8998为125℃）；BQ27XXX电量驱动为模块，尚无已验的20%停止策略 |
| 有界退出/恢复 | **未建立**：QCOM_WDT=m，open timeout0可能无限等待/喂狗；PANIC_TIMEOUT=0；thermal强制关机备用延迟0不提供定时兜底；实际关机/复位链未验 |
| 本轮设备/冷启动/授权 | **待核**：本次没有访问手机，旧健康/解锁/会话信息不能当本轮确认 |

UFS原生初始化的SET_FLAG等设备/控制器写入不等于已写分区数据；不能混淆，但也不能据“没有mount命令”声称块写入口已封闭。Linux原生UFS不受XNULoader的BLOCK_OP过滤保护。

日志路径不能假定现有Nura Wi-Fi SSH在最小RAM用户态仍可用，也不能假定Linux能返回旧xnuloader供`xl log`读取。ramoops是RAM，不能保证物理断电后保留。主机超时只结束主机命令，不会停止已启动的手机内核。

看门狗驱动存在不等于已验证定时bite；open timeout0可让已运行的watchdog持续被内核喂狗，不能把30秒watchdog timeout当30秒会话上限。CONFIG_POWER_RESET_*也不证明实际绑定/退出成功；pshold匹配在此DT未找到，其他PSCI/固件路径仍待核，不能武断说完全没有退出路径。无法证明恢复时，不得强返loader或自动重试。

### 6. 后续软件整改范围（建议，未执行）

1. **专用诊断DT/配置隔离**：在复制的诊断输入中，逐项审核并禁止Camera根供电、CCI/CAMCC/CAMSS、sensor/actuator及相关pinctrl/assigned-clock自动路径；同时收紧存储/BSG/块设备可达性。共享供电/时钟不能一刀切关闭。原任务对Camera电源树改动有范围限制，必须作为明确授权的新诊断隔离任务，不能在本轮暗改稳定DTB或驱动。
2. **全新最小RAM initramfs/PID1**：不含旧root/boot UUID选择、fsck/resize、持久挂载、switch_root、任意hooks或udev/mdev全量触发；不提供任意命令/模块加载入口。仅允许经审计的健康与日志依赖、匹配release的最小模块白名单，以及一次性读取A级info；unknown健康/错误schema/boot ID变化/读取失败均不能报成功。用户态门控不能替代第1项的早期内建隔离。
3. **独立日志与失败方案**：先选择并验证实际可用的UART/USB RAM日志通道及其硬件依赖，再设计deadline、温度/电量策略和已验证的退出/恢复。需要人工关机才能兜底时不得称无人值守安全；冷启动确认只是必要条件，不是其余门槛的替代。
4. **主机包装验收**：参数白名单和重复项拒绝、明确v0字段/对齐、newc成员/权限/链接/模块ABI、无凭据和存储动作审计、解包逐字回验/哈希及内存放置依据。之后仍需Linux RAM启动路径的新一轮审查授权。若沿用原生Linux SMMU初始化，必须明确其硬件写入范围，不能把这轮称为“仅单个S2CR写读实验”。

**本轮审查完成，结论NO_GO / BLOCKED_SAFETY；没有执行整改或上机。** 原镜像/DTB/模块包不变，未commit/push，camera仍missing。不能仅补一个Android头或获得一次“已fastboot”确认就启动当前组合。

## 独立A级诊断内核镜像已构建（2026-11-13，仅离线验收）

**完整vmlinux/Image、fajita DTB及935个匹配模块已构建并离线核验；未上传、启动或替换手机内核。** 产物目录 `../work/smmu-diag-kernel-20261113/artifacts-r1/`，详细记录 `../work/smmu-diag-kernel-20261113/evidence.md`。这次不再只是组件可重定位链接，但仍不等于真机运行或Camera验收。

- 独立release：`6.14.0-rc5-sdm845-smmu-a-20261113`；新GNU build ID：**`ea3119d2e0959654c3123d854f38023ae8ed1cb5`**，与原Nura不同。
- `Image`：38664704字节；SHA256 `dcdac31f4bdb5bbde1df9e10b3ccb0d258d802af2c23745a0c8c496bd9f94a9b`。
- `Image.gz`：14528908字节；SHA256 **`f0c5a6155cc0fd1bb697aa12b8d3e670f2609edf6e817ac79b009760ae637874`**。
- `Image.gz-dtb`：14646782字节；SHA256 `e0139112d56db1d5fe7f008aa0b6675bed87d6ae145fe4f2e89ac83f2129255c`。这是gzip内核后附DTB的payload，**不是Android boot.img**。
- DTB：117874字节，model/compatible/Apps SMMU reg均核验，且与已归档Nura基线DTB逐字相同（e9bb10c6…78ea16f9）。
- `modules.tar.gz`：12077485字节，包含935个同release、AArch64/REL的未压缩.ko及depmod元数据；SHA256 `d0d28e9a568232eacd84626a66be55ecac54e9414cc79f699c3df534b6b0c366`。只安装到新的隔离打包目录，没有改主机/手机系统模块目录。
- 同目录保留`vmlinux`、`System.map`、`Module.symvers`、配置、A级补丁、`manifest.json`、`SHA256SUMS`和使用边界README。

### 构建输入、真实首错与修正

复用固定完整Git树及已验证A级补丁，未改任何Linux源文件。新独立WSL O=目录，从前轮LLVM解析后的y配置开始，仅明确更改LOCALVERSION及LOCALVERSION_AUTO，禁止混用原Nura模块；源码/配置在构建期间哈希不变。保持SW_STATE=y、QCOM_DEBUG关闭、CMDLINE/EXTRA_FIRMWARE/INITRAMFS_SOURCE为空，不把启用参数烘入镜像。

首次完整make退出2，真实首错是`undefined symbol: wcslen`，来自SMB `alloc_path_with_tree_prefix`内联的`fs/nls/nls_ucs2_utils.h:54 UniStrcat`循环，**不是A级导出代码**。保留旧对象/命令及原始日志，最小编译器复现证实Clang21会引入该内核不存在的库调用；添加`-fno-builtin-wcslen`会保留原循环。只对`smb2pdu.o`通过make变量`CFLAGS_smb2pdu.o=-fno-builtin-wcslen`施加编译选项，实际对象的该未解析引用消失。没有添加假wcslen实现、修改SMB源码或关闭SMB功能。随后增量Image/DTB/modules重链退出0，原失败不改写。

主机缺少zstd可执行文件，因此模块安装**仅在隔离打包阶段**用`CONFIG_MODULE_COMPRESS_ALL=`保留未压缩.ko，编译配置仍保持原模块压缩/解压支持；depmod确实运行，无unknown-symbol/skip警告。该选择及编译器兼容选项都在manifest/原始命令中记录，不能忽略后声称复现原Nura构建。

### 离线验收与未验收范围

- vmlinux为ELF64/AArch64/DYN（非REL组件），GNU build ID唯一；三个A级接口均在最终符号表中。
- 启用标志在ro_after_init范围，镜像初值为0；early setup记录在相应范围，没有运行期参数符号。**运行时内存只读保护仍未实测。**
- Image ARM64头有效，gzip完整解压逐字等于Image；内嵌IKCONFIG逐字等于最终配置。Image头记录text_offset=0x80000、effective_size=39321600、flags=0xa，这些是文件读数，不是已验证的bootloader装载行为。
- DTB结构/平台/地址及历史基线匹配；附加payload解压后的剩余部分严格等于该DTB。
- 935个模块逐个验证架构及vermagic，模块包路径/数量与staging一致；Windows导出文件全部重新计算哈希与WSL源一致。

没有打包Android boot.img，没有复用Nura ramdisk或提供定制启动用户态；CONFIG_INITRAMFS_SOURCE为空不等于否认内核默认极小initramfs存在。**保留了原Nura驱动选择，包括Camera模块；尚未证明启动过程排除Sensor/CCI/CSI/VFE操作，不能直接作为最小只读硬件实验运行。** 独立release需要匹配模块/启动环境，不能强制加载原Nura模块或覆盖其持久内核。Linux RAM引导链、启动参数、模块/ramdisk策略、健康/冷启动与恢复仍需另行审查和确认。

本轮只构建及检查主机文件，未QEMU/真机启动、未取得真实quirk值，未commit/push。SMMU硬件状态仍BLOCKED_SAFETY，camera仍missing；稳定HakiOS内核/.config/root/system未替换。

## A级软件状态导出已实现（2026-11-13，未部署手机）

**实现阶段已通过34项实际C主机模型测试及真实Linux AArch64组件n/y编译、内建归档和可重定位链接；后续完整vmlinux/Image构建与离线验收见上节，仍无真机读取结果。** 本轮没有连接手机、替换Nura内核、读取SMMU寄存器或启动Camera。`bypass_quirk`的本机真实值仍未取得，不能把测试fixture中的true/false当成手机结果。

### 补丁与真实接口

交付在主仓：[`tools/linux-smmu-sw-state-a.patch`](../tools/linux-smmu-sw-state-a.patch)、[`tools/linux-smmu-sw-state-a-test.py`](../tools/linux-smmu-sw-state-a-test.py)。补丁针对Linux fork commit `a4a685e21b3a97d5b2ee39ac612929c1a868fd20`，**不是应用到HakiOS/XNU源码的补丁**。只改Linux的7个文件：Kconfig、SMMU Makefile、core/qcom/private header，以及新增`arm-smmu-sw-state.c/.h`；未改原SMMU寄存器值、表分配策略或Camera驱动。

需要诊断Linux构建中`CONFIG_ARM_SMMU_SW_STATE=y`，同时启动期明确`arm_smmu.sw_state=1`，并满足fajita、Apps节点compatible、基址/架构/数量边界和QCOM implementation/data身份检查。配置默认n、运行开关默认false；`early_param`解析采用Linux布尔语义，变量标记`__ro_after_init`，**没有运行期可写module parameter**。没有自动启用QCOM_DEBUG。

未来在该诊断内核成功启动并通过部署验收后，路径为 `/sys/kernel/debug/arm_smmu_sw/apps/info`；当前手机原内核没有这个接口，不能现在把读取路径当即用命令。文件0400，open检查CAP_SYS_ADMIN并拒绝写打开，没有write/ioctl/mmap。能力检查发生在open，已授权的FD按Linux通常语义可dup/继承/转交，不声称每次read重新认证。

JSON schema1只含probe后固定的软件信息：

| 字段 | 含义 |
|---|---|
| reference_commit / producer / instance | 源码分析基线、实现版本及本次发布代号；不是正在运行内核的build ID证明 |
| linux_version / linux_model | **Linux驱动识别的SMMU架构/型号**（SMMUv2/MMU-500），不是uname内核版本 |
| linux_features、num_mapping_groups、num_context_banks、num_s2_context_banks、streamid_mask、smr_mask_mask | 正常probe已缓存的能力，不新增IDR/IIDR读取 |
| bypass_quirk / bypass_cbndx | 驱动的软件补偿选择；false时CB必须null，true时索引必须在Linux CB数量内 |
| coverage_scope=probe_metadata、dynamic_tables=not_exported | 不提供动态SMR/S2CR表、引用计数、CB bitmap或客户端关联 |
| hardware_readback_collected=false、firmware_ownership_proven=false、write_authorized=false | 固定边界，不能据此放行SMMU实验 |

### 数据与生命周期实现

正常probe的所有原路径成功后才生成不可变JSON，之后的open/read只复制/读取这份CPU文本；不再跟随smmu/qcom对象。QCOM helper在container_of之前检查专用impl，转换后检查data，拒绝错误实现及越界的条件CB。该impl/data在基线QCOM构造函数中于扩展对象分配后赋值（原QCOM源码599-629）；没有任意对象转换入口。

每次open使用GFP_NOWAIT|__GFP_NOWARN申请约2KiB私有快照，不直接回收或重试；最多4个**独立open快照**，不是进程FD整数句柄总数，dup共享同一快照。旧实例未关闭的快照仍占额度。short read/seek访问同一副本，release只使用file私有数据和全局原子配额，不碰inode->i_private。

采用标准debugfs proxy：remove/shutdown先标closing并摘除发布指针，锁外调用debugfs_remove等待活动访问，然后释放源文本；晚到的release仍安全。移除后的代理read可能报EIO/ENOENT，不保证读完。创建/复制OOM、debugfs失败、外来同名根目录、重复实例、计数/长度越界均拒绝或关闭诊断；不删除外来根目录，不改变原驱动probe返回值，不用硬件探测兜底。诊断失败通过warn/errno表达，不伪造成功文件。

### 本轮验证与明确盲区

- **Host实际C：34场景通过，ASan/UBSan和严格警告开启。** 测试编译实际新增C文件；QCOM helper从已应用源码提取，而非重写其逻辑。覆盖默认关闭、错误平台/能力/类型、quirk false/null与true/有效CB、权限/写打开拒绝、创建和open OOM、debugfs逐阶段失败、外来目录保护、重复创建、instance溢出、4-open配额、不可变数据/短读/seek、移除后的晚释放，以及确定性的open/remove交错与8线程有限读取。CONFIG-off空桩、JSON解析、集成位置/调用面检查通过。模型没有MMIO、动态表、clock/PM字段或相应API，不能据模型通过宣称真实debugfs/SMP/硬件验收。
- **真实Linux目标：** 完整固定Git树中用真实头文件和Kbuild构建n/y两档SMMU目录，olddefconfig、组件构建、内建归档及额外`ld.lld -r --whole-archive`均退出0；所有组件与合并对象为ELF64/AArch64/REL。n档5个对象、y档6个对象（多出导出对象；原配置的qcom_iommu.o也在目录归档中）。n档无sw_state符号，y档三个新接口已定义且无未解析的sw_state引用。
- **配置边界：** 从匹配Nura配置开始，使用LLVM21.1.8而非原GCC14.2；olddefconfig自动调整编译器能力、GCC plugins、BTI、RELR、compat VDSO等，差异全部保留。n/y两档之间仅SW_STATE一项不同，未人为关闭BTF/调试信息制造通过。**这是组件级验证，不是原Nura精确重建或vmlinux最终链接**；外部内核符号仍需整机链接。
- **对象审计：** 新对象中确有.init.setup和.data..ro_after_init，未出现运行期`__param_sw_state`；未解析外部符号中没有SMMU MMIO/SCM/PM/clock/regulator入口。实际运行时只读内存保护未验收。独立静态审查未发现已确认缺陷，不能代替运行期测试。
- 该实现阶段未执行真实kernel KUnit/lockdep/KCSAN、完整内核链接、QEMU或手机测试；后续完整Linux内核镜像已构建，见上节，其他运行期验证及本机quirk读取仍未完成。Linux RAM启动会执行原生硬件初始化，仍须单独核验/授权，不能以“导出只读”绕过部署门槛。

### 输入与产物完整性

本轮通过一次独立Git shallow fetch取得完整commit文件树，`git fsck --full --strict`通过，88032个tracked文件，tree=`f5f1926d45cee180347b5c8f17d134be314233e9`。**源码树完整性阻塞已解除**；这不等于之前tar.gz配方SHA512已验证，也不消除原dirty构建差异。

补丁生成首先发现旧raw下载的Kconfig只有13668字节、在行431中途截断；完整Git文件16874字节，旧文件是其前缀，其他4个基线输入一致。保留原输入，建立`baseline-git/`并仅恢复缺失尾部后生成补丁。之前已读的QCOM_DEBUG段仍与完整源码一致。复盘：HTTP200和自行计算的hash不能证明下载完整，必须对固定Git对象/预期校验值核实。此失败未被当作驱动测试失败或掩盖。

补丁SHA256：`0a731fc63457089943ea275fa3227c0437ba54a47c22ad5dba4204bcb5d6383c`。证据 `../work/smmu-sw-state-a-20261113/`：`host-r1/`、`target-build/`、`object-audit/`、`input-reconciliation.json`、`source-acquisition/`。目标产物101项复制哈希一致；最终7文件哈希与主机/目标验证快照核对。目标构建启动器初次Git Bash路径转换失败（脚本未运行）及修正记录保留。

新Linux完整源码/构建输出位于独立WSL目录，不使用或覆盖~/hakios及稳定HakiOS内核/root/system。补丁适用性已在干净固定commit检查；不要在已应用补丁的树重复应用。测试工具用`--linux-tree`指定已应用源码、`--out`指定新的独立输出目录，不操作手机。本轮未commit/push；camera仍missing，真实SMMU所有权/恢复仍BLOCKED_SAFETY，B级未实现。

## 只读软件状态导出方案（2026-11-13，A级已按上节实现；B级未实现）

**选择：在固定Linux源码中内建独立的软件状态导出，不向当前内核注入模块，不启用QCOM_DEBUG，不增加MMIO读写。分A/B两级实现：A导出探测后不变的信息；B在完整写者覆盖与生命周期验证后，导出一致的动态软件快照。** 以下保留原设计基线；A级已有上节的具体实现和验证，B级仍是设计，不是已存在的接口或上机命令。设计初稿轮仅查源码和记录方案；当前已实现范围、测试层级和未部署边界以上节为准。

### 1. 目标、身份与不可越过的范围

分析基线仍是Linux fork commit `a4a685e21b3a97d5b2ee39ac612929c1a868fd20`、已核对的包配置；当前原内核build ID为64dce034f4ea57b0728eecaeac143b5e26438fba。**未来加诊断代码的新内核必须有自己的新build ID/哈希**，不能冒充原ID或据原二进制偏移读取结构。

需要回答的是：这次Linux会话是否选择bypass quirk、逻辑SMR/S2CR如何分配、已知Linux客户端分别引用哪些slot、哪些CB分配位被置位。输出只证明**Linux软件状态**，永不授予SMMU写许可，也不能跨boot移交资源。

新增导出调用链禁止：MMIO/SCM、`arm_smmu_rpm_get`/runtime-PM、clock/regulator、TLB/ATS、fault ACK、probe/reset/attach/detach、设备bind/unbind、页表遍历、DMA分配、Camera路径。不得调用名字带read但实际访问寄存器的`arm_smmu_read*`/`*_read_context_fault_info`。读到数据缺失就报错，不能以读硬件补齐。RAM分配、复制、锁和VFS元数据操作不属于上述硬件操作。

### 2. 源码事实与锁缺口（SOURCE_VERIFIED）

下表行号对应固定commit。M=`arm-smmu.c`，H=`arm-smmu.h`，Q=`arm-smmu-qcom.c`；源码文件的本地路径及SHA256见 `../work/smmu-sw-export-design-20261113/evidence.md`。

| 对象/路径 | 已核实事实 | 导出设计约束 |
|---|---|---|
| `qcom_smmu.bypass_quirk/bypass_cbndx` | qcom头文件9-15；Q394-469在cfg_probe确定 | 由QCOM内部类型检查后复制；quirk=false时CB字段必须null，不能把默认0解释为预留CB0 |
| `smrs[]` | H282-287包含id/mask/valid/pinned | 全部是软件影子，不标成SMR原始读回；pinned不是TrustZone所有权证明 |
| `s2crs[]` | H274-280包含group指针、**有符号int count**、type/privcfg/cbndx | 不输出指针；count是引用次数，不一定等于设备数；逻辑type不能冒充quirk转换后的硬件值 |
| SME分配/释放 | M1073-1135使用stream_map_mutex，回滚也修改count/smendx | 覆盖成功与失败回滚，不能只在成功路径更新诊断 |
| attach/identity/blocked | M1137-1223的install_s2crs修改type/privcfg/cbndx，未取stream_map_mutex | **只拿stream_map_mutex不能取得一致的整张表**；READ_ONCE也不能让多字段更新原子化 |
| CB分配/释放 | M656-679/778/872/879-905；H466-476用find_next_zero_bit/test_and_set_bit | domain init_mutex不是SMMU全局锁，不能借它冻结所有CB；不解引用cbs[].cfg/pgtbl_ops |
| master生命周期 | M1421-1508分配/释放柔性smendx[]；H390-393 | 导出读者不遍历dev_iommu_priv_get的活动指针；提前复制关联记录，释放时删除 |
| 注册/注销 | M2220-2251、2274-2282；IOMMU core255-291 | register会探测既有总线设备，unregister会触发release；诊断记录必须提前准备，并覆盖注册失败 |
| debugfs生命周期 | fs/debugfs/file.c:426-489，inode.c:717-806 | 标准代理保护open/read与remove；**release不保证inode->i_private仍有效**，释放函数只能用FD私有对象 |

这也是不选“root模块查找arm_smmu指针、拿一把锁直接打印”的原因：既有锁不能覆盖全部目标字段，且有UAF与同槽混合代际风险。

### 3. 接入位置与默认关闭

拟新增独立 `CONFIG_ARM_SMMU_SW_STATE`（名字待实现时做全树冲突检查），依赖ARM_SMMU=y、ARM_SMMU_QCOM=y及DEBUG_FS，default n；**不依赖也不自动启用ARM_SMMU_QCOM_DEBUG**。再加仅启动期启用、运行期只读的拟议参数`arm_smmu.sw_state=1`，默认false，不能在运行中开启以拼接半程历史。

运行目标限定oneplus,fajita及Apps `qcom,sdm845-smmu-500`实例，按已有DT资源与选定implementation核对，不接触Adreno SMMU。禁用、错板、错实现、stream-indexing/不支持布局时不创建导出，不进行额外硬件访问。

未来修改范围仅Linux fork的SMMU目录、其私有头文件及Kconfig/Makefile：拟新增`arm-smmu-sw-state.c/.h`、少量既有状态写者记录点、QCOM内部纯内存信息复制函数。HakiOS camera、loader、Sensor/CCI/CSI/VFE和现有Nura镜像不在该补丁范围。不导出模块符号，不使用kprobe/eBPF、/proc/kcore、devmem、livepatch或私有结构偏移。

### 4. A级：先做不可变信息，先回答quirk是否被软件启用

只导出正常probe完成后固定的信息：schema/诊断版本、SMMU实例代号、DT标识、Linux采用的version/model/features、num_mapping_groups/num_context_banks/num_s2_context_banks、缓存的streamid_mask/smr_mask_mask，以及`bypass_quirk`、条件有效的`bypass_cbndx`。

信息由QCOM文件中**拟新增的纯内存helper**提供；先验证实现确为sdm845_smmu_500_impl，再访问qcom扩展结构。通用代码不得对任意arm_smmu_device盲目container_of。不得为了提供IDR/IIDR而新增寄存器读取；当前结构没有保存的原始IDR就不输出。

A级可以先于动态表独立验收。它**不包含动态context_map、slot9客户端或当前SMR表**，不得把初始化时的这些值包装为实时状态。成功读到quirk=true仅证明该新Linux会话选择了补偿分支，不能排除固件忽略写等硬件机制。

### 5. B级：维护独立的软件状态镜像，不让读者碰活动对象

仅在写者覆盖审计通过后增加动态接口。诊断上下文保存值类型数据：

- `linux_smrs[]`：id/mask/valid/pinned及初始化来源标记；不构造假`smr_raw`。
- `linux_s2crs[]`：逻辑type/privcfg/cbndx、signed refcount；不构造假`s2cr_readback`。
- `linux_context_allocated[]`：分配位；另外记录quirk预留索引（仅true时有效）。置位不等于CB已启用/硬件有效，清零不等于固件允许占用。
- 客户端关联：内部单调client_instance_id、复制的设备名称/OF路径、fwspec序号/SID/mask及smendx。一个设备可多次引用同一slot，必须保留每条引用，不能按设备去重后冒充refcount。
- 初始化基线的有效SMR、count及CB位可记录为`bootstrap_software_state`；它们没有已知Linux客户端时标`unattributed`，不能补成Camera所有权。IORT RMR引用与设备引用不能混算。

客户端边表示Linux IOMMU cfg的分配引用，不表示设备驱动已完成绑定、Camera已启动或DMA已静止；注册中的记录须带`probing/sme_allocated/attached/releasing/uncertain`等生命周期标签，不能把probe成功误当功能就绪。group分配失败后触发的release、native release在RPM get失败时提前返回（M1499-1501）也必须记录实际结果：只有native真的撤销引用时才删镜像边；不能在回调一进入就假设资源已释放。无法保持完整对应时使B级失效，不替原驱动做额外清理。

不输出domain/group/设备指针、内核地址、TTBR、页表内容、IOVA/PA映射或任意内存。group ID不是第一版必需字段：客户端身份直接关联slot即可；如主机同时读sysfs group，只标为另次相关观测，不声称与快照原子一致。这样避免为打印group而解引用可能释放的group指针。

**初始化时序：** 在normal cfg_probe及QCOM对象重分配完成后、`platform_set_drvdata`发布供应者指针前，准备诊断对象并复制初始软件值；自此启用初始化/分配/释放记录。正常RMR安装、SMR mask测试、IOMMU register期间仍保持`ready=false`；只从这些路径既有计算结果更新缓存。register可同步触发客户端probe/attach，不能等register返回后才开始记录。正常probe全部成功后才发布接口；任何probe失败路径都要撤销诊断对象。不得在客户端已经开始变化后无锁重抄全表。

### 6. 动态一致性协议与必须覆盖的写者

新增短临界区`diag_lock`仅保护CPU镜像/计数器，设计采用`raw_spinlock_t`及irqsave/trylock接口，保证锁内无睡眠；仍须审计全部调用上下文并验证关中断时延。**不更换既有锁，不持此锁调用原来的MMIO/PM/分配/打印/设备枚举函数。** 原锁顺序可到diag_lock，反向禁止；导出读者只拿diag_lock，不拿stream_map_mutex、domain init_mutex或group mutex，因此不形成反向锁链。

每个相关软件状态操作在首次修改前标记`state_mutations_inflight++`，在成功或失败回滚全部结束后递减并更新generation。计数为0不表示DMA停了，只表示没有被记录的软件分配事务在中途。多写者用计数而不是单一bool；嵌套路径可计数嵌套，但每条返回分支必须配平。

对每次相关**纯RAM更新**，将原字段更新及其镜像更新置于同一短diag_lock临界区，保留原更新语义；随后立即解锁，再执行原有硬件操作。不允许等操作结束时再无锁读取活动结构重建镜像，也不只记录“成功事件”而漏掉中途失败。

必须形成逐字段写者清单并覆盖：

| 路径 | 记录义务 |
|---|---|
| cfg_probe/初始数组、QCOM保留及RMR | 发布前初始状态/来源；不把firmware导入值算作客户端租约 |
| master_alloc_smes/free_sme/free_smes | SMR字段、count、smendx边及所有失败回滚 |
| master_install_s2crs | 普通TRANS、identity/BYPASS、blocked/FAULT三种逻辑更新，保留现有MMIO顺序 |
| init_domain_context、out_clear_smmu、destroy_domain_context | CB位的分配/失败归还/释放；不得追随被释放的cfg或页表指针 |
| probe_device/release_device及错误路径 | 值类型客户端记录建立/撤销，kfree前停止引用；诊断失效不得改写原驱动返回值 |
| register/unregister、suspend/resume/reset生命周期 | ready/closing及事务代际；读取本身不得触发这些路径。reset若仅重放硬件不伪造软件变化或硬件一致性 |

对于目标Apps实例，不能假设其他实现的override都受相同覆盖；未来增加实现或字段写者必须重新审计，未覆盖时只允许A级。`smendx=-1`、负refcount、越界CB、保留位状态矛盾等使B级标记为不完整/异常，绝不能折成合法索引或空闲。

原生数据更新不得因诊断缓冲满、内存不足、枚举名称过长或记录失败而失败；只使诊断`coverage_complete=false`并停止给出B级成功快照。**这种失效只关闭观测能力，不是容忍硬件错误或修改原驱动恢复策略。**

### 7. 接口、快照与生命周期

拟议路径（尚不存在）：`/sys/kernel/debug/arm_smmu_sw/apps/info`（A级）和`.../snapshot`（B级），均0400；使用标准`debugfs_create_file`代理，禁止unsafe变体和替换proxy fops。open要求initial-user-namespace的CAP_SYS_ADMIN，同时拒绝FMODE_WRITE；不提供write/ioctl/mmap/触发器/地址参数。

每次open只捕获一次：

1. 获取全局诊断FD配额，在锁外用失败即退策略分配有界CPU快照/输出缓冲；初版采用`kmalloc`类的`GFP_NOWAIT | __GFP_NOWARN`，不得使用NOFAIL、直接回收/I/O、vmalloc慢路径或循环重试。内存不足就返回ENOMEM并归还配额，不能为提高成功率触发设备唤醒。高阶分配可用性必须在测试中验证，不保证每次读取都能成功。
2. 在debugfs保护的open生命周期内，对diag_lock做一次trylock；失败返回EAGAIN，不等待原驱动锁、不忙循环。
3. 检查ready、closing、coverage、容量以及state_mutations_inflight。非零返回EAGAIN；初始化/移除返回ENODEV；不完整/越界返回明确错误，不能输出半张“成功表”。
4. 持锁复制一份值类型镜像及generation，立即解锁。锁内不分配、不格式化、不copy_to_user、不访问硬件。
5. 在锁外把私有快照完整序列化成有长度上限的JSON；成功后才让open完成。read和seek只访问该FD的固定字节缓冲，不重新采样，不查live对象；release只释放FD私有数据并归还配额。

初版软件容量上限建议：SMR不超过128（本目标QCOM probe限制范围）、CB不超过ARM_SMMU_MAX_CBS=128、客户端最多256、引用边最多1024；值镜像最多64KiB、序列化结果最多256KiB，同时打开/构建中的独立open快照总数最多4（不是进程FD句柄数，dup/继承共享同一快照）。这些是**诊断软件容量限制，不是推测的设备寄存器值**；实现需用checked arithmetic/结构大小断言验证。超限时不截断为“全部输出”，也不改变native资源分配。

移除/shutdown先在diag_lock内标closing并撤销ready，**解锁后**移除debugfs，利用标准proxy等待活动open/read结束；不能持diag_lock调用debugfs_remove，避免与open互等。保留记录上下文直到原生IOMMU unregister/release收尾结束，再断开并释放；FD已持有的数据不得再包含该上下文指针。`release`只用file->private_data，绝不再取inode->i_private。固定源码的proxy在remove后可能让read/seek返回EIO/ENOENT，采集器必须将其视为失败；不能保证已打开FD在移除后还能读完。global FD配额放在内建诊断代码的静态生命周期中，避免release为归还配额访问已释放的SMMU对象。

### 8. 输出语义与拒绝误用

首版JSON必须包含schema_version、诊断代码版本、instance/generation、`source=linux_software_state`、`coverage_scope`及`coverage_complete`，B级另含软件更新在途计数。A级scope只能是`probe_metadata`，不能借complete声称动态表完整；B级scope为`tracked_linux_allocations`。两级都必须带固定的：`hardware_readback_collected=false`、`firmware_ownership_proven=false`、`write_authorized=false`。A级声明`dynamic_tables=not_exported`；B级才有smr/s2cr/CB位和客户端边。

必须区分null/未提供与0。quirk=false时reserved CB=null；FAULT/BYPASS下的CBNDX仅是逻辑字段，不据ff声称使用CB255。SMR valid、pinned、refcount0、CB位0均不构成可写授权。即使B级完整，最多能说“这次Linux实例的软件分配记录将槽9关联给某客户端”，不能说固件没有其他所有者、硬件与软件一致或下次XNU可接管。

主机采集器另附：前后boot_id、实际诊断内核build ID/镜像与补丁哈希、配置摘要、捕获输出SHA256；前后boot变化、接口schema不符、错误/短读/输出超限均拒绝。一个FD内多次read/seek必须是同一快照；不同open的generation可以不同，不拼成一张表。不支持自动刷新、自动重绑或失败后硬件探测。

### 9. 分阶段实现与验收门槛（原设计清单，A级已执行项见上）

- **A阶段：** 默认关闭/目标门控、纯内存QCOM信息复制、只读info接口、错误清理和移除安全。只解决quirk软件选择及静态能力观测，不假称动态归属已可见。
- **B阶段：** 完成逐字段写者覆盖、值镜像和客户端边、事务计数及不可变FD快照后才开放snapshot。若覆盖不能证明，保留A级，不以弱一致表替代。
- **静态/构建：** 固定完整构建输入、保存dirty补丁/诊断diff与配置；代码调用图禁止export调用MMIO/SCM/PM等；新Linux配置分别off/on编译链接。新build ID/镜像哈希单独记录，不覆盖稳定内核。
- **实际代码测试：** KUnit/主机适配测试应覆盖默认关闭、非fajita/非Apps、quirk false/true+CB范围、refcount多引用、alloc失败回滚、并发attach/type切换、CB分配/归还、device释放与名称复制、初始化注册回调、active计数配平、覆盖缺失/溢出、trylock繁忙、OOM、四FD限额、短读/seek、移除与open/read/release竞态、代理移除后的错误、重复close防护、JSON转义及完整长度。mock MMIO/SCM/PM入口对**导出调用链**一律报错；正常writer的既有硬件调用轨迹另做单线程/受控交错前后对照，不能要求运行OS所有其他CPU都无硬件活动。
- **并发/时延：** 对实际代码跑lockdep、KASAN/KCSAN及故障注入；度量最大锁持有/关中断时间与失败退出界限，未测不得声称低扰动已验收。64KiB容量是界限，不是已证明的实时延迟保证。
- **部署边界：** 诊断只读承诺只覆盖新增导出路径。**新Linux内核启动仍会正常probe并改写硬件**，不能因此称整次启动“只读”。必须独立核实Linux RAM引导链、镜像/配置/物理冷启动与健康条件，并取得新的用户确认；HakiOS RAM-only loader已有验收不能自动套给Linux。禁止安装/刷写/切槽或替换Nura持久内核。

### 10. 本轮交付与结论

设计已给出推荐架构、字段来源、写者覆盖、锁顺序、FD/移除生命周期、错误行为与测试/部署门槛。设计初稿轮只做源码阅读、参考文件SHA256核对和文档差异检查；**后来A级已完成补丁、主机及组件级目标验证，B级及完整运行期/部署验收尚未完成，见上节**。固定commit完整Git源树现已取得；旧归档SHA512和dirty构建输入问题仍按原证据保留，不混为源码树缺失。

证据 `../work/smmu-sw-export-design-20261113/evidence.md`；固定版本新增参考包括SMMU私有结构、IOMMU core和debugfs生命周期实现。camera仍missing，硬件状态BLOCKED_SAFETY，未commit/push。后续实现必须按A再B分阶段，不能用“只读文件”外观代替并发与无新增硬件访问证明。

## 当前运行内核与公开分发包身份匹配（2026-11-13）

用户告知SSH恢复后，仅使用普通user密钥和既有主机密钥严格校验，在192.168.70.24完成一次只读采集，exit0、stderr为空、boot_id前后一致。没有root提权、密码输入、SMMU MMIO、Camera调用、驱动重绑/复位或配置写入；本轮不把旧健康样本当新测量。

- 当前 `/sys/kernel/notes` 长度84字节，按ELF note结构有界解析得到GNU build ID **`64dce034f4ea57b0728eecaeac143b5e26438fba`**。完整84字节notes块在上轮公开APK的解压内核Image中恰好出现一次，偏移31136172。不是仅搜索20字节ID字符串，也没有凭候选顺序猜哪个是运行内核ID。
- 当前 `/proc/config.gz` 解压内容SHA256 **`0b3411333bfed7c9c934fb5a6f930ed687d4adc1070a0f766f1942081907ee4f`**，与公开包内嵌IKCONFIG和固定配方配置一致。
- 本轮重读的安装包C:Q1、版本6.14.0_rc5-r2、builddate1749342966、commit标识17a3e6f…-dirty与公开包一致；当前内核banner也与公开包一致。
- 在比对之前重新核验本地公开包内核gzip/Image哈希，与上轮归档一致；notes解析器1个正常和6个畸形输入场景通过。

**已补齐的是“当前运行内核构建身份→已归档公开分发包”的联系**，可继续以此前固定的Linux commit `a4a685e21b3a97d5b2ee39ac612929c1a868fd20`、配方配置和唯一包层LG UART补丁作为可核验源码分析基线。这不是整个运行内存的逐字校验或安全启动证明，亦不等于恢复了dirty构建差异/完成可复现构建。完整源码归档SHA512、dirty diff/构建日志、APK RSA验签等未完成项保持原边界；本轮没有重试大归档下载或扩大到诊断内核实现。

证据 `../work/nura-runtime-link-20261113/run-01/`含脚本、命令/退出码和原始输出；`verification/result.json`含notes结构、唯一匹配、配置/包记录比较和7个解析器用例结果，完整说明见该目录上级`evidence.md`。旧SSH超时记录保持不变，不改成成功。

**SMMU硬件结论没有升级：** 没有读到slot9租约、bypass_quirk运行值或CB bitmap，资源所有权/异常恢复仍未证明。camera保持missing，写实验仍BLOCKED_SAFETY。生产代码/配置/镜像未改，未commit/push。

## Nura 内核源码与补丁溯源（2026-11-12，运行身份已于11-13补齐）

**已锁定已安装包及历史Nura引导镜像的公开分发基线；尚未完成“当前运行内核→完整可复现源码”的最后闭环。** 不再把上游v6.14或本地v7.1-rc1参考文件当成当前源码。证据集中在 `../work/nura-kernel-provenance-20261112/`；没有执行下载的APKBUILD、构建/安装Linux或进行SMMU硬件操作。

### 固定输入与包层补丁

- 包：`linux-postmarketos-qcom-sdm845 6.14.0_rc5-r2`。
- pmaports包目录基线：`17a3e6f15cede05523f450cb346bd73f0b1af4d8`。从[公开镜像的固定提交APKBUILD](https://raw.githubusercontent.com/external-mirrors/pmaports/17a3e6f15cede05523f450cb346bd73f0b1af4d8/device/community/linux-postmarketos-qcom-sdm845/APKBUILD)实际读取，pkgver=6.14.0_rc5、pkgrel=2。
- Linux源仓：sdm845-mainline/linux；tag `sdm845-6.14-rc5-r2`，GitLab tag API解析为[commit a4a685e21b3a97d5b2ee39ac612929c1a868fd20](https://gitlab.com/sdm845-mainline/linux/-/commit/a4a685e21b3a97d5b2ee39ac612929c1a868fd20)。SMMU核心/QCOM/debug文件分别按tag和此commit取回，逐字一致；之后分析使用commit固定文件。
- 配置：`config-postmarketos-qcom-sdm845.aarch64`，SHA512与配方一致；SHA256=`0b3411333bfed7c9c934fb5a6f930ed687d4adc1070a0f766f1942081907ee4f`。
- **包层额外补丁只有 `0001-enable-judy-uart.patch`**，SHA512与配方一致；仅改LG的 `arch/arm64/boot/dts/qcom/sdm845-lg-common.dtsi`，不改fajita或SMMU。固定commit的该文件通过`git apply --check`（仅检查，没有应用）。**这不等于整个Linux fork只有一个补丁**：SDM845分支已有改动由完整commit树固定，不能从torvalds v6.14-rc5只加这个UART补丁重建。
- APKBUILD的prepare先`default_prepare`应用补丁，再复制上述配置为.config；build设置`KBUILD_BUILD_VERSION=(pkgrel+1)-postmarketos-qcom-sdm845`，与日志的`#3-postmarketos-qcom-sdm845`一致。Linux完整归档期望SHA512及实际获取/校验状态保存在本轮证据，不把未完成的下载当成完整构建树。

### 二进制与配置关联，已做实际比较

从[公开v25.06包镜像](https://mirror.nju.edu.cn/postmarketos/v25.06/aarch64/)取得同版本APK，SHA256=`0eb9fc733eda5205d2b90ca864e605b450af8e6e5831d3007b19b357e601e688`。隔离目录内用有界解析器读取，不执行安装脚本、不全量解包。

1. 控制gzip member的SHA1编码后与此前SSH采集的installed `C:Q1Uf7U14gvM07KPoGO+iAXMJaE7no=`完全匹配；.PKGINFO的版本、构建时间、commit标识也相同。
2. 包数据gzip member的SHA256与控制区`datahash=c701e97caf0aa64af759aebea45cc6d1a0cbb9b40c31f401d523ffc2833e0eee`匹配。这是控制身份与负载的完整性联系；**未进行APK RSA签名验证**，不冒称签名验签通过。
3. 公开包`boot/vmlinuz`与此前保存的`work/nura-boot/boot.img`中的gzip内核**逐字相同**，SHA256=`a801b9e7ec7834e2264258e11cdfb120e5822f1e8b6ebfe4c28a80277181267f`。解压Image也相同，SHA256=`05d3836769d72c4620b5218a1073b21d55a7aa5472b1283c7463c9c3681ffdac`。
4. 历史boot.img后附117874字节fajita DTB与公开包对应DTB逐字相同，SHA256=`e9bb10c66b9593d22007e47e0875c6e1f448e8e7b7d0550e96d33ace78ea16f9`。
5. 从公开包内核实际提取IKCONFIG，与固定配方配置**逐字相同，配置符号差异0**。不是仅比较版本字符串。

结果见 `apk-analysis/result.json`、`local-comparison/result.json`、`link-verification/result.json`。上述boot.img是历史采集文件，不是本轮新读手机分区。11-12的实时build ID读取尝试因192.168.70.24 SSH连接超时退出255，未认证/运行远端脚本，没有反复连接或扫描其他IP；该失败原件保留。**11-13在新的独立取证目录补齐运行构建身份、完整notes和配置匹配，见上节**，不将历史失败改写为成功。

### `-dirty` 的准确含义与剩余来源边界

.PKGINFO注明abuild3.15.0-r0；实际读取[abuild3.15.0源码](https://github.com/alpinelinux/abuild/blob/3.15.0/abuild.in)。`git_last_commit()`用`git rev-list -n 1 HEAD -- "$startdir"`，`git_dirty()`检查`git status -s -- "$startdir"`，startdir是APKBUILD所在目录；`prepare_metafiles()`保存`commit`，且可被预设ABUILD_LAST_COMMIT覆盖。**不是Linux仓库commit，也不是全仓git describe结果。** 默认生成路径下，其他无关包目录的修改不能解释这个dirty；但未跟踪文件、包目录局部修改或元数据覆盖的具体情况仍未知。

公开包本身就带同一个dirty标识，因此它不是只能在用户设备上出现的标记；但没有恢复当次dirty diff/完整构建日志，也未重现构建。配置和历史内核一致不能数学上证明编译时所有源文件都等于公开commit。因此结论是**可核验分发基线和补丁清单已定位**，不是宣称完整构建环境/源码与当前运行内核绝对一一对应。

### 与本专项直接有关的新源码结论

固定commit的 `arm-smmu.c:2066-2111`显示`preserved 0 boot mappings`来自 `arm_smmu_rmr_install_bypass_smr()`：计数的是IORT RMR列表中成功建立的SID条目，不是扫描全部固件SMR/CB后的空闲证明。函数还会写全局CLIENTPD，属于Linux正常初始化，不是可重复调用的只读取证接口。

固定commit的 `arm-smmu-qcom.c:394-469`仍有BYPASS探测/条件预留末尾CB逻辑；对于76槽/45CB能力，代码上的探测索引为75、条件预留CB为44。**这只是源代码计算，不证明本机bypass_quirk=true，不授权使用75/44。** `arm-smmu-qcom.h:9-15`确认所需quirk值是驱动内存中的bool和u8字段。

还明确排除一个错误方向：**开启CONFIG_ARM_SMMU_QCOM_DEBUG并不会自动提供本任务所需的只读分配表接口。** Kconfig:390-402描述实现相关故障/超时诊断；Makefile:6编入qcom-debug对象，源文件包含TBU halt、事务触发和CB写入，而非debugfs软件表导出。SDM845匹配数据QCOM源码:657-664还明确没有debug configuration。不能把“开启debug”当成无硬件副作用的解决方案。

本轮只更新事实文档及独立work证据；HakiOS生产驱动/配置/镜像不变，未commit/push。SMMU写实验仍BLOCKED_SAFETY，Camera仍missing，不自动进入第2步诊断实现或Camera开发。

## Nura root目录取证（2026-11-12，权限阻塞解除，写实验仍受阻）

用户提供更新后的SSH地址并授权root只读取证；先前直接root密钥认证失败、Claude命令窗口的隐藏输入等待均保留，等待任务已停止。随后独立控制台安全输入，使用既有user密钥登录再su，严格校验既有主机密钥；认证对话不归档，密码不进入脚本/命令/证据文件。`../work/smmu-nura-root-20261112/su-attempt-20261112-220452/result.json`确认su_authenticated=true、exit0，`metadata.log:2-4`实际观测UID0、OnePlus6T、6.14.0-rc5-sdm845。

- **本轮独立启动：** root采集前后boot_id一致，但不同于上一节普通用户取证。已用user密钥补查本轮配置/分组/已有日志，`current-user-01/stdout.log`前后boot_id与root采集相同；没有混用两轮状态，也不据新boot_id声称物理断电过程已证明。
- **健康门控：** 电量100%；23个可读温区均低于95℃，最高观测41.4℃，电池对应温区25.3℃。identity/数值缺失、低电或超温都会在列诊断目录前退出；本轮检查通过，不是连续监测或保护动作触发验收。
- **权限问题已消除：** root可列既有debugfs根目录；它已经挂载，本轮没有mount。`metadata.log:102-105`明确 `/sys/kernel/debug/iommu`、`arm-smmu`、`15000000.iommu`、`qcom_smmu` 四个候选路径 **No such file or directory**。根目录清单也没有这些SMMU入口。这次可以确认所查目录不存在，不再只是Permission denied；不扩大为“所有可能接口均不存在”。没有打开其他未知debugfs文件，尤其没有读取regmap等可能触发MMIO的内容。
- **同轮配置复核：** ARM_SMMU=y、ARM_SMMU_QCOM=y，ARM_SMMU_QCOM_DEBUG仍关闭；内核6.14.0-rc5-sdm845，安装包6.14.0_rc5-r2及dirty构建标识与前轮一致。已有Apps日志本次仍报告76匹配组/45CB；Camera当前group12、Wi-Fi group10。仍不能把包构建标识当唯一Linux源commit。
- **未获得的关键状态：** 没有取得bypass_quirk变量、slot9分配/引用计数、CB bitmap或特殊保留CB编号。日志`preserved 0 boot mappings`仍不证明槽9空闲或固件交出了权限。取得root并不能创造驱动未导出的状态，更不能赋予硬件写入安全性。

**结果：root认证/目录访问障碍已解除；所查SMMU诊断目录缺失，槽位所有权和安全恢复仍未证明。** 不能用devmem、/proc/kcore、临时模块、驱动重绑/重probe或开启未知调试开关替代。后续软件工作的必要输入是该运行fork的准确源码/补丁集及经过审计的只读状态导出方案，而不是再换一个SMR槽试写。本轮不修改/部署系统内核。

证据总表 `../work/smmu-nura-root-20261112/evidence.md`、`result.json`保存成功及失败边界、同轮核验和哈希；仅更新事实记录，生产C/header/旧测试与先前已测快照一致。无SMMU寄存器访问、Camera初始化、驱动重置或分区写命令，未commit/push；camera仍missing，最终BLOCKED_SAFETY。

## Nura 当前会话只读取证（2026-11-12，前一boot历史）

用户提供当前SSH地址后，使用既有专用密钥和严格HostKeyAlias校验完成3次只读SSH采集，三次boot_id及各次前后boot_id一致。原始脚本、命令/退出码、stdout/stderr、哈希与记录在 `../work/smmu-nura-readonly-20261112/`。**确认当前Nura正常运行，不等于已经确认物理断电过程，也不是新的RAM写实验授权。**

- **当前系统/健康观测：** OnePlus 6T / oneplus,fajita / qcom,sdm845，postmarketOS v25.06，aarch64，运行内核 `6.14.0-rc5-sdm845`、`#3-postmarketos-qcom-sdm845`。首轮采集时电量100%、电池23.4℃，最高已读温区29℃。这是该采样时刻，不是连续健康监控或保护动作验收。
- **内核包来源边界：** 安装包 `linux-postmarketos-qcom-sdm845 6.14.0_rc5-r2`，来源URL为sdm845-mainline/linux，包构建记录 `c:17a3e6f15cede05523f450cb346bd73f0b1af4d8-dirty`。这是包构建记录，不是已证明的Linux源commit；安装包与运行内核同rc5系列也不证明二进制逐字匹配。运行日志有`preserved 0 boot mappings`，不能直接套上游v6.14/v7.1-rc1源码解释其含义，仍需确切fork源码/补丁集。
- **当前Apps SMMU：** 已有dmesg明确 `arm-smmu 15000000.iommu`、SMMUv2、76 matching groups、45 context banks（0 stage-2-only），与历史能力一致。这是Linux本次probe日志，不是本轮主动MMIO读取。GPU 5040000仍单独报告5槽/5CB，未混用。`preserved 0 boot mappings`不证明当前槽9空闲，也不证明不存在固件保留。
- **当前DT及驱动：** Apps节点compatible为qcom,sdm845-smmu-500/arm,mmu-500，范围15000000+80000、phandle32、#iommu-cells=2，绑定arm-smmu。CAMSS状态okay，tuples为808/0、810/8、c08/0、c10/8；Wi-Fi状态okay，40/1。全部来自本次可读的运行DT属性，没有访问设备寄存器。
- **当前分组：** CAMSS `acb3000.camss`绑定qcom-camss，**group12/DMA，仅该成员**；Wi-Fi `18800000.wifi`绑定ath10k_snoc，**group10/DMA**；group11现在是video-codec。旧注释/历史记录的Camera group11不能再当当前事实。group编号不是SMR索引或CB编号，也不说明槽9归属。Apps同时服务显示、UFS、USB、音频/DSP等客户端，不能为了相机实验全局复位/接管。
- **配置与quirk边界：** 运行配置ARM_SMMU=y、ARM_SMMU_QCOM=y、ARM_SMMU_DISABLE_BYPASS_BY_DEFAULT=y；ARM_SMMU_QCOM_DEBUG未启用。只读模块参数disable_bypass=Y、force_stage=0。**disable_bypass是默认bypass策略，不是bypass_quirk标志**，不能据此确认S2CR转换。没有取得quirk运行值、slot9分配/引用计数、CB bitmap或reserved CB实际编号。
- **权限/失败原样记录：** /sys/firmware/fdt为root只读，未读取整份raw FDT；已读取公开运行DT属性。debugfs根目录700，普通用户无法查看候选诊断目录；只尝试一次非交互doas列目录，返回`Authentication required`，root-metadata-exit=1，未输入/读取密码、未改权限或继续提权。SSH整体exit0不代表这些子步骤成功。不能因为Permission denied宣称目录不存在。IOMMU tracepoint只列名称，未启用trace/dynamic debug、未读取未知回调的诊断文件。

本轮没有SMMU MMIO访问、SMR/S2CR/CB写入、driver bind/unbind/probe/reset、Camera调用、分区或启动配置写命令。只读SSH仍可能引起操作系统正常日志/网络活动，不能称手机存储绝对零写入。

**已解除：** 当前SSH身份/连接、当前系统/健康样本、运行DT与驱动路径、Linux本次能力、当前IOMMU分组这些信息缺口。**未解除：** 槽9/固件资源所有权、当前独占租约、quirk与保留CB运行值、完整寄存器/隐藏状态与异常恢复证明、确切运行fork源码。只读权限不足与缺少安全导出都不能通过devmem/重新probe补齐。若进一步查询root诊断目录，需要用户在设备上授权或提供受审的只读输出；root本身不保证有安全导出，更不授予SMMU写许可。

**最终仍BLOCKED_SAFETY，写实验不具备条件。** Camera保持missing；生产源码/配置/启动参数未改，未构建新内核、未QEMU、未commit/push。证据入口：`../work/smmu-nura-readonly-20261112/evidence.md`。

## 最小 SMMU 实验准入复核（2026-11-12，仍 BLOCKED_SAFETY）

复用上一轮 `../work/smmu-convergence-20261112/evidence.md`，本轮没有重跑旧386/1457/25项回归或重做完整Linux审计；当前C/header及旧测试哈希与上一轮已测快照一致。新增证据、主机工具和24项测试在 `../work/smmu-admission-20261112/`。**没有操作手机，没有启用真实SMMU探测入口，不恢复Camera全链路。**

### 槽位归属：未证明，而且不能固定槽9

- **新增历史硬件证据：** `logs/144235-run.log:658,667-668`（2026-11-08）明确访问Apps SMMU 15000000，SCR0=2f0406、IDR0=4c017e4c、IDR1=5000002d；该次可见 **76个匹配槽、45个CB、9个有效匹配**。这是历史会话能力/状态，不是r4或下一会话完整快照。不能从附近GPU的5个CB日志取数。按这份能力，槽127越界；Linux在不超过128组时选最后组75，但75也不是经授权的实验槽。
- **槽9复用反例：** `logs/151229-run.log:3300-3303`（2026-11-08）明确将原SMR0/S2CR200ff的槽9用于Wi-Fi SID40/mask1、CB44，读回SMR80010040/S2CR2c。r4槽9又是SMR0/S2CR200ff。这证明槽号不是Camera专属身份，不证明两个会话间的固件移交，也不能把旧Wi-Fi使用44解释成当前CB44空闲。
- **DT只能证明SID拓扑：** 运行树参考 `../work/camss-functional-reference.zD3MU1C3/running.dts:5426-5434` 描述同一Apps SMMU及phandle32；CAMSS tuples在4541，Wi-Fi40/1在5921，其他客户端也引用同一phandle。TBU的SID范围800–bff、c00–fff见5452-5465，属于Stream ID空间，不是SMR槽位租约。Apps节点没有提供槽9/CB的运行期保留或移交表；reserved-memory是物理内存描述，不能替代SMMU条目所有权。
- **Linux软件所有权仅属于其管理期：** `arm-smmu.c:1031-1120`在stream_map_mutex内从软件SMR表分配、引用计数并绑定master；这不是跨Linux→loader→XNU会话的租约。`arm-smmu-qcom.c:461-518`说明某些固件代理寄存器、quirk探测及最后CB预留，但不提供给HakiOS的固件保留清单。针对msm8998/sdm630的CB限制（Q449-459/529-532）不能套给SDM845；没有SDM845限制分支也不能证明全体CB可占用。
- Wi-Fi源码 `hakios.wcn3990.c:3911` 的 `qcom,skip-init` 是现存源码注释；上述运行DT Apps节点并无该属性。**不把注释升级为本机固件所有权证明，也不主动读取/解析TZ、HYP等私有固件。**

缺少的必要证据是：与当前boot chain/固件版本相符的非安全世界槽位权限/保留契约、当前会话内被所有潜在写者共同遵守的独占租约及生命周期、完整同轮寄存器快照。只有多次读到invalid或让用户填一个“owner_proven=true”都不能补齐这些证据。

### 单寄存器实验不需要编程 Context Bank

拟议操作仅在**已确证独占且持续invalid**的槽上写S2CR BYPASS+ff，观察TYPE，然后恢复原始S2CR；不启SMR，不建立TRANS、不配页表、不做TLBI/TLBSYNC，不选择/禁用/恢复CB。该情形无需CB7或CB44参与，也不需要Linux用于模拟BYPASS的特殊disabled CB。CBNDX=ff在这个BYPASS请求里不是申请CB255。若要实现完整quirk的BYPASS仿真，才需要独立证明预留CB安全；那不属于本次单寄存器实验。

### 恢复前置条件：上一轮软件修复不能直接充当探针恢复许可

新 `smmu_restore_owned()` 在SMR未尝试时，先核对旧SMR、恢复旧S2CR、再核对SMR；CB未尝试时不访问CB。这是受测的软件阶段约束，但硬件准入仍需要：

1. 非EXID模式、目标SMR在整个窗口持续invalid，且没有隐藏的有效匹配方式；不能仅根据SMR一次读0判断。
2. 持有覆盖整个窗口的真实独占租约，固件/其他CPU不能在两次读之间取走槽；`hakios_smmu_lock`仅约束合作的HakiOS代码，前后快照不能检测发生过又恢复原值的短暂占用。
3. 实际请求/返回路径不会影响其他条目、全局配置或产生未处理异常；“没有新DMA”不等于“没有继承事务”。需要当前所有者的静止/移交契约，不以Camera VFE idle读数代替。
4. 恢复旧S2CR、SMR不变及其他有效表项/全局fault不变的检查都成功；读回等于旧值只能证明可见快照，不证明写本身执行、隐藏状态或在途事务已恢复。
5. 对读写异常/访问陷阱/挂起已有受测退出机制。若仍可能靠人工冷启动恢复，就不能称无人值守安全。隔离日志/dirty标记并不是恢复机制。

**不能直接复用camera bind/restore入口当单槽探针**：bind会选择六槽/CB并做映射；它的provider前置阶段还会电源/CCI/sensor操作。独立探针也不能伪造`quiet=1`来调用现有恢复函数，更不能在恢复失败后改用BYPASS/TRANS重试。

### 修订唯一假设的可判定范围

在原值200ff的槽写100ff，读回200ff时有至少两个不可区分的模型：①请求被转成FAULT；②请求完全被忽略、旧值保持。因此前一节旧方案的“支持转换”只能理解为**相容证据，不是转换证明**。

| 一次100ff请求的读回 | 可得结论 | 不可得结论 |
|---|---|---|
| 100ff | 若访问与租约可信，本次未转为FAULT，排除本次转换假设 | 全固件/所有时刻都没有quirk；恢复已经成功 |
| 200ff（等于原值） | 与转换或忽略均相容，结论不确定 | 确证转换、自动启quirk |
| 其他值/访问失败 | 不符合预定规则，停止且保持未知 | 临时改掩码/换TYPE继续试 |

只读读取Linux的`bypass_quirk`标志也只证明Linux选了补偿分支，不自动排除忽略全部写的模型。若必须正向证实转换，需要可靠固件实现/追踪证据，或在**既有、已获授权的Linux管理生命周期**中观测一项原值不等于FAULT的现有BYPASS写入，并证明该写后变为FAULT；这不能通过本轮额外预写TRANS/选择新CB来制造。没有这种证据时，允许保持“无法区分”，不为一个只能排除、不能确证的实验增加风险。

### 独立入口设计及替代取证

**设计而非已经可运行的命令：** 独立配置/初始化符号，默认关闭；拟议`cam_smmu=1`仅作有界只读survey，要求`cam=0`，不调用任何Camera初始化或停止回调。参数解析必须先于MMIO映射；接口只暴露read，不带write函数；只读全局ID/模式/fault和能力范围内SMR/S2CR，不ACK fault，不复位，不触碰Sensor/CCI/CSIPHY/CSID/VFE/DMA/CB。记录版本、会话标识、参数、输入hash、每次read错误和有限次数，地址/数量校验失败就停止。独立入口尚未实现或链接，**不能把本段参数直接用于手机**。

写阶段不作为`cam_smmu=1`的隐藏升级；在所有权、异常恢复和新一轮人工安全确认齐备前，不加入可调用硬件写路径。目标槽不得固定9/75/127，也不得仅扫描invalid来分配。未来合格实验日志需包含原始/请求/读回/字段解码、槽位租约引用、前后表项一致性、primary/restore独立错误和是否允许退出；没有新增可区分观测时不执行。

优先替代方案：在用户正常启动的现有Nura会话中，先取**无需新MMIO写的既有数据**：确切内核release/build/source、实际DT、IOMMU group/device归属、已有启动日志；若匹配的驱动已有受支持的只读状态导出，再取SMR软件分配/引用计数、CB bitmap和quirk状态。它们可以查明该Linux会话软件归属，不能证明下一次XNU会话的权限。不要用`devmem`、debugfs任意寄存器写、重绑/卸载驱动、重跑cfg_probe、复位或扫描安全银行来补缺。若没有导出接口，只设计对应内核的只读诊断，不猜私有结构偏移，不立即改系统内核/持久启动配置。

### 本轮主机交付、已解除和未解除项

新增 `tools/smmu-snapshot-check.py`：只接收单会话、有界JSON并生成离线清单，无USB/网络/MMIO/命令执行接口；区分缺数据与读0，拒绝重复/越界/全1/未知字段，EXID时不套SMR31有效规则，FAULT的ff不误算CB255引用，展示SID重叠/有效TRANS引用。**所有输出始终write_authorized=false，exit0仅代表生成报告成功**，不是安全准入器；不接受owner_proven/force等布尔授权字段。三份历史观察分别保存，绝不拼成“当前完整快照”。

`tools/smmu-snapshot-check-test.py` **24项主机测试通过**，包括转换与忽略同读回的反例、伪造授权字段拒绝、历史与当前区分、单会话结构、EXID/CB/slot边界、SID mask、输入大小/重复JSON键等。两个Python文件字节码编译通过，源码/输出/命令/退出码已归档。未修改生产C、配置或boot-arg；上一轮对象编译证据复用，未重复链接新内核或跑QEMU，也没有生成可部署手机镜像。旧hardware缺口不能用这些host测试解除。

- **已解除的软件/设计缺口：** 找到历史76槽/45CB能力证据；明确槽9跨设备复用；去掉本次实验对CB编程的依赖；识别正向结果的观测歧义；完成离线格式/边界/判定工具与测试及独立入口设计。
- **仍阻塞真实实验：** 当前槽位/固件所有权与会话租约、当前完整快照、真实异常恢复/在途事务契约、r4后物理冷启动和健康确认；另无可执行的独立survey内核入口。不能声称已经解除硬件写入阻塞。
- **最少人工操作：** 纯软件阶段无需操作手机。若手机还停在r4隔离状态，先物理关机；若要继续替代取证，用户确认冷启动后正常进入现有Nura并提供当前可用的只读连接方式/取证授权即可，不刷写、不切槽、不改持久启动配置。若将来转回RAM诊断，再单独确认该轮冷启动/原厂fastboot/健康状态；仅说“已fastboot”不能授权写SMMU。普通用户无法通过一次确认替代固件资源契约。

**结论：槽9所有权未证明，最小写实验仍不具备执行条件，最终BLOCKED_SAFETY。** camera保持missing，未commit/push，没有手机写入或Camera全链路开发。

## SMMU 根因收敛专项（2026-11-12，BLOCKED_SAFETY）

**暂停 Camera 全链路。本轮只确认并修复了恢复 journal 缺陷；r4 首次 S2CR 写入不一致的硬件机制仍未证明。没有运行手机、探测 quirk 或修改 S2CR 比较掩码。** 证据目录：`../work/smmu-convergence-20261112/`；修改前完整审计 `audit-before.md`，冻结旧/新源码分别在 `before/source/`、`iteration-1/source/`。下文函数名定位当前源码，旧行号以该冻结审计为准。

### 1. 已证明的事实

- **SOURCE_VERIFIED，写入意图：** `hakios.camera_imx371_capture.c:fajita_camera_one_frame` 的 ARM 阶段调用 `hakios.camera_imx371_hw.c:physical_arm`；后者在 idle 检查及 `hakios_smmu_lock` 内调用 `fajita_smmu_bind(&hw.smmu,&camera_io,kvtophys(hw.tables))`。`hakios.camera_camss845.c:smmu_bind_owned` 明确先建立 FAULT，再写 SMR，再初始化 CB/同步，最后切 TRANS。首写 `put(s,0xc00+4*i,2u<<16)`：TYPE=2，CBNDX=0、PRIVCFG=0；不是请求 BYPASS，也不是请求绑定 CB0。CB7只用于后面的 TRANS。
- **SOURCE_VERIFIED，槽位：** 扫描所有 SMR/S2CR，取前六个 SMR.VALID=0 的槽；r4 的9–14不是设备树固定索引。SID由 DT CAMSS tuples `808/0,810/8,c08/0,c10/8` 精确展开为 `808,810,818,c08,c10,c18`，有效槽按mask检查重叠。覆盖CAMSS整体，不证明哪个SID专属于VFE0，也没有固件所有权交接证明。不能因为invalid就写槽9。
- **SOURCE_VERIFIED，Context Bank：** 由IDR1读NUMCB/NUMS2CB，跳过有效TRANS引用的CB，再选SCTLR.M=0且FSR=0的首个候选。没有TrustZone/固件reserved bitmap。r4选CB7、CB偏移47000、GR1=1000；r4未打印全部IDR/CB原值，当前数量、其他已用CB及精确硬件revision仍【待核】。此前Wi-Fi CB44不是本轮状态证明。页表为19个4K页表页、39位VA/40位PA、固定IOVA20000000及单buffer范围，未扩大映射。
- **HARDWARE_VERIFIED（历史r4，非本轮）：** `../work/imx371-r4-phone-20261112/run-01/logs/003845-run.log.live.10:3411-3420` 记录原SMR0/S2CR200ff、bind/restore的20000→200ff及primary=-5/restore=-9；`logs/003845-run.log:8999`记录禁止返回loader。旧控制流在第一个S2CR读回即退出，未写SMR/CB、未TLB同步/stream-on。先前电源/CCI等事务已发生，不能称没有任何硬件改动。
- **错误来源：** `put`→`smmu_failure` 的READBACK返回FC_IO=-5；bind/physical_arm透传，事务保存primary。旧 `smmu_restore_owned` 先再次写FAULT20000，失败后返回FC_CLEANUP=-9；尚未执行原快照200ff写回。r4已保留primary，本轮没有把r3的修复再算一次。

### 2. 已确认的代码错误及修复

旧恢复逻辑只知道整体dirty，不知道哪项资源曾被尝试修改；即使第一个S2CR写失败、SMR/CB从未被写，也重新要求六个S2CR达到新FAULT20000，并准备操作未触碰的CB。**这是恢复阶段/目标错误，不是已经证明FAULT字段比较应忽略CBNDX。**

`fajita_smmu`新增S2CR/SMR尝试位图和CB尝试标记；写回调之前设置，失败回调可能已经改变硬件。`smmu_restore_owned`只对可能发布过的SMR先做FAULT隔离，只在尝试过CB时执行CB禁用/同步/恢复；未写SMR的项先严格确认SMR仍等于原invalid快照，再恢复被尝试过的S2CR原值，末尾重查SMR。其他槽和未编程CB不写。真正快照写回不一致、SMR变化/读取失败或未知quiescence仍隔离；restore_failed仍不可重试。primary、restore首错记录独立保留，不清零掩盖错误。

同一个无quirk补偿的“忽略FAULT”模型：旧代码回归退出1，`bind=-5 restore=-9 dirty=1 last_write=20000 snapshot_equal=1`；新代码退出0，`bind=-5 restore=0 dirty=0 last_write=200ff snapshot_equal=1`。实际代码比较见 `before/regression/` 与 `iteration-1/regression/`。这仅证明软件误入恢复失败分支可修复；不能证明该写被手机接受或已清空在途事务。首错仍拒绝绑定，绝不继续Camera。

### 3. Linux 对照与字段语义

实际读取的本地参考 `../work/camss-functional-reference.zD3MU1C3/arm-smmu{,-qcom}.{c,h}` 内容经对照等同公开Linux **v7.1-rc1**（不是宣称原下载履历）；另核读公开v6.14实现。以Q=arm-smmu-qcom.c、C=arm-smmu.c、H=arm-smmu.h定位。

两份现存DT均为 `qcom,sdm845-smmu-500`, `arm,mmu-500`、基址15000000/长度80000：旧参考 `running.dts:5426-5433`，包树 `../work/bt-dt-reference.IOeKfM/fajita.dts:5573-5579`。Linux选择ARM_SMMU_V2/ARM_MMU500（C1953/1962）；SDM845平台实现包含cfg_probe/write_s2cr（Q620-630/711-718/744），还需相应内核配置与SCM可用。这不是Adreno路径，也不是精确硬件revision/固件行为证明。

| 审计项目 | Linux | 修改前HakiOS | 本轮处理 |
|---|---|---|---|
| FAULT | quirk开时写BYPASS+CBNDXff，关时直接写（Q537-570） | 直接20000+严格读回 | 不改值/掩码，不启quirk |
| BYPASS | quirk开时写TRANS+预留disabled CB | 本专项不请求BYPASS | 不新增生产路径 |
| TRANS | 保留TYPE/CBNDX/PRIVCFG | PRIVCFG3+实际候选CB | 不改 |
| CBNDX校验 | write_s2cr无逐次读回/返回错误 | 整字读回 | 保守拒绝不等于证明硬件翻译失败 |
| SMR | 导入有效SMR，但软件S2CR设BYPASS/ff；按引用计数复用/冲突管理（Q505-518、C1031-1115） | 前六invalid槽、精确SID交叠检查 | 所有权不足仍阻塞硬件 |
| Context Bank | quirk后预留最后CB、context_map置位、SCTLR0、CBAR1<<16（Q489-497） | 首个disabled/无fault/无引用候选 | 不随意占用特殊CB |
| Quirk探测 | 主动写100ff后仅比较TYPE!=BYPASS才启用（Q477-503） | 无探测 | r4不满足启用条件，不移植 |
| Restore | reset/free/resume重放Linux软件状态，不恢复固件原快照（C1073-1082/1134-1144/1661-1681/2292-2303） | 无细粒度journal，先六槽FAULT | 仅修复实际尝试资源的恢复 |

Linux补偿目标FAULT时使用BYPASS+ff，让其所述固件转为FAULT；目标BYPASS则经专门保留的disabled CB模拟，目标TRANS仍用真实CB。预留CB不设页表，不可直接取任意disabled CB替代。cfg_probe有写入与全局驱动接管前提，没有本项目的“临时测试后完整还给loader”契约。v6.14先限128组再探测；v7.1-rc1先选可靠127号组，quirk成立才限128。不能复制这些写入而忽略资源与恢复条件。

H105-120定义：`20000/200ff` 的TYPE[17:16]均2/FAULT、PRIVCFG[25:24]均0/DEFAULT、EXIDVALID[10]均0；CBNDX[7:0]为0/255。TRANS时CBNDX决定目标银行；FAULT意图本身不请求地址转换，但该实现中CBNDX精确读写/保留规则不能由Linux宏证明。非EXID模式的VALID在SMR31；HakiOS拒绝CR0.EXIDENABLE，不能把此逻辑用于扩展模式。Linux未列出的位不直接宣称RES0/可忽略。未找到本地ARM架构规范/MMU-500 TRM原文，**完整保留位、实现相关位及FAULT低字节读回规则仍【待核】**；没有据此改成ffffff00或宣称整字不同必然非法。TYPE、TRANS目标CB、PRIVCFG、valid和匹配ID/mask异常继续拒绝。

### 4. 尚未证明的推测与错误分类

- **HYPOTHESIS：** 固件忽略FAULT；FAULT低字节归一化/固定；其他固件访问代理。两种不同host模型均可复现r4，不能选一个当根因。Linux机制存在不等于本机quirk成立。
- **SOFTWARE_EXPECTATION_MISMATCH：已证实。** r4有效读回与软件整字期望不符。
- **RESTORE_VERIFICATION_FAILURE：已证实但范围有限。** r4验证失败发生在重复FAULT准备步骤，不是原快照恢复读回。
- **FIRMWARE_REWRITE_OR_IGNORE：未区分。** 没有新观测能区别忽略与归一化。
- **STREAM_MAPPING_FAILURE：未证实。** 首错在SMR发布/TRANS之前，不是翻译测试失败。
- **RESTORE_HARDWARE_FAILURE：未证实。** r4没有尝试原快照恢复；不能宣称实际已恢复，也不能称硬件不可恢复。
- **UNKNOWN_HARDWARE_STATE：仍成立。** 有历史隔离/无安全返回，缺r4后物理冷启动、当前所有权和完整恢复证据。

### 5. 实际代码修改范围

设备层仅 `hakios.camera_camss845.c/.h`（journal及恢复）、`hakios.camera_imx371_hw.c:smmu_report`（输出尝试位图和DIRTY_NEEDS_COLD_BOOT）；主仓更新 `tools/camera-camss845-test.py`、`tools/camera-imx371-hw-test.py`，新增 `tools/camera-smmu-recovery-test.py`。没有修改sensor/CCI/CSIPHY/CSID/VFE、页表映射、供电、loader或boot-arg，没有其他机型路径变更。新增状态字符串是诊断，不是硬件恢复机制。`NO_PENDING_SMMU_RESTORE`也不等于整机安全返回。

### 6. 测试及验收边界

WSL独立冻结目录运行，严格编译+ASan/UBSan：CAMSS **386**（原380，新增6个恢复读取故障点），provider **1457**（1244访问故障点），SMMU专项 **25** 场景通过。provider生产AArch64 MMIO/cache/barrier分支编译通过，但XNU接口为声明桩，**本轮未链接新内核、未跑QEMU、未真机写读/恢复/返回loader**。既有provider模型包含模拟DMA，纯主机内存行为不是本轮硬件Camera测试。稳定产物未替换。

| 需求场景 | 软件证据/边界 |
|---|---|
| 1 FAULT正常、2 CBNDX不同 | 正常严格通过；CBNDX不同仍拒绝绑定 |
| 3 BYPASS正常、4 TRANS绑定 | helper精确读回/真实bind CB正确；不意味着生产已实现BYPASS |
| 5 TYPE错误、6 CB错误 | 拒绝并保留首错 |
| 7 SMR valid错误、8 SID错误 | 拒绝；恢复前对可能已发布项先FAULT |
| 9 改写、10 忽略S2CR | 两种模型复现同一首错，均不得自动启quirk |
| 11 bind失败/restore成功 | 原快照严格恢复，primary仍-5，未继续stream |
| 12 两者失败、14 双错误 | 真正snapshot不一致仍dirty/restore_failed，无重试 |
| 13 bind成功/后续失败 | FSR/完整provider故障回归恢复路径 |
| 15 quirk未启用 | 默认无补偿，模拟BYPASS转FAULT仍报错，不添加硬件写入 |
| 16 quirk开启但reserved CB不可用 | **未实现quirk-enable API，不能伪造通过；仍受阻** |
| 17 所有权无法确认 | 新SMR owner/读失败时拒绝恢复；invalid槽的固件租约来源仍缺失，不能称所有权全覆盖 |
| 18 无法确认恢复安全 | quiet=0无MMIO、真实恢复失败隔离；在途事务/固件副作用需硬件证明 |

另覆盖回调已写硬件却返回失败、部分SMR发布、中途失败不得触碰未尝试CB/槽、恢复成功后不因旧dirty永久阻塞。完整日志在 `iteration-1/host/*.log`；原始旧回归失败 `before/regression/run.exit=1` 保留，非此次生产修复测试失败。另将5个AArch64对象、ELF格式核对、编译命令/退出码及源码/对象SHA256保存至 `iteration-1/cross-objects/`，仍不构成内核链接。drivers/device/boot-args/docs检查均退出0，生成器仅更新设备页。全仓provenance退出1：`tools/mkdatavol.py:7`和`tools/sparse-split.py:8`两处既有flash示例文本，相关文件及scanner与HEAD无差异；没有执行这些命令、扩大白名单或掩盖失败。输出与每项退出码见 `checks/`；来源扫描只覆盖主仓tracked文件，不冒充设备未跟踪源码的完整审查。

### 7. 下一次唯一硬件假设（设计，未实现/未授权执行）

**H1：在确证归属且SMR保持invalid的单个槽，对BYPASS+CBNDXff（100ff）的写入是否被本机固件转换为FAULT。** r4仅写FAULT，忽略与归一化都返回200ff，不能验证H1。新增观测是这一种写入的TYPE，绝不同时测试FAULT/BYPASS/TRANS的多轮转换。

- 入口：建议独立 `cam_smmu=1`，但当前根本没有该boot-arg入口，**本轮未新增**。cam=1不读SMMU；cam=2先上电并访问sensor/CCI，禁止代用。
- 前置只读核验：IDR/IIDR、CR0模式、全部SMR/S2CR重叠、相关CB/固件保留/所有权交接。只读寄存器也不能单独证明独占租约。所有权不能证明就停止，不能固定选9或Linux的127。
- 预先判定：TYPE=FAULT仅支持“BYPASS被转FAULT”这一半机制；TYPE=BYPASS排除该转换假设；其他TYPE/字段异常、读写错误一律未知并停止。不要把Linux的“非BYPASS都启quirk”直接当安全准入。即使支持H1也不自动启用完整quirk。
- 恢复：严格核对原SMR、恢复旧S2CR并读回、确认无新增fault/有效stream/危险在途事务；不改CB、不做DMA。必须在实验前已有可证明的异常恢复路径，不能用本轮host恢复通过代替。
- 安全退出：以上全部证明成立才允许返回；否则保留诊断/隔离、DIRTY_NEEDS_COLD_BOOT、不自动重试。这个隔离仍可能需要人工关机，所以**目前不满足无人值守写入条件，设计不是可执行runbook**。

### 8. 最终状态及人工操作

**BLOCKED_SAFETY。** 软件阶段完成：恢复journal错误有源码与回归证据；真实首写机制仍缺可区分观测。r4后冷启动未确认，槽位/CB所有权、其他stream无影响、无人干预恢复路径均未证明。不进行新硬件实验，也不自动恢复Camera全链路开发。

在任何未来手机实验前，需要用户完成并确认r4后的物理冷启动/原厂fastboot与健康状态；这只解除冷启动门槛，不能代替所有权及恢复证明。本轮纯软件工作不需要用户立即操作。两仓原有修改保留；本轮不提交、不推送，使用逐文件基线快照及任务patch避免把原本未跟踪的整套camera实现混入提交。

## 最新原生捕获状态

**第四轮r4（2026-11-12）：诊断取得真实首错，采集仍失败。** 新用户冷启动/健康确认后，原厂fastboot核验sdm845/解锁/槽b/4299mV；一次已验证RAM-only boot确认idle，system上传2365MiB/76秒后再次确认ram-only=1/idle，仅一次120秒run。`logs/003845-run.log`结果hung 1310720 0，退出2；live.10:3411-3420记录phase6/primary=-5/restore=-9，bind与restore首错均为readback，offset=c24、mask=ffffffff、expected=20000、observed=200ff、observed_valid=1。

- **确定的失效点：** Apps SMMU基址0x15000000，S2CR9偏移0xc24，即物理0x15000c24。候选槽9–14原SMR0/S2CR200ff，选择context7、CB47000/GR11000。冻结源码在首个S2CR写后读回即返回，尚未写该槽SMR或编程context、TLB同步、stream-on；因此本轮不是TLB-sync超时。bind原始-5未被清理-9覆盖，r4诊断在真机上有效。
- **不能扩大结论：** TYPE bits17:16在两值中均为FAULT，差异仅CBNDX bits7:0（0与255）。读回保持旧值与Linux所述忽略FAULT写行为相符，但不能排除字段归一化等机制；不据此直接改掩码、试BYPASS或宣称恢复安全。不是相机出帧/ID原值/Camera.app验收。
- **退出与安全：** 主日志8999行明确MEDIA QUIESCENCE UNCONFIRMED、camera0x59、RAM retained/no loader return。没有RWCAM001导出；31份日志无kernel panic标记，不代表正常退出。最高已记录芯片41.4℃、SOC100%、电池30.5–30.9℃，不是隔离后的实时状态。已提示物理关机，**本轮运行后关机确认尚未收到**；无重跑、软件重启或分区写入。
- **完整性与监视边界：** 实际379字符参数、kernel/root载荷哈希、8项稳定输入及工具前后哈希核对；全部31份主/live日志已归档。主机只读监视器v1因语法错误未启动，原件保留；新v2语法检查后从xl保存日志发出通知。xl采集不受该主机错误影响，但不能称全程在线监视。证据：`../work/imx371-r4-phone-20261112/run-01/evidence.md`、`result.json`、`key-lines.txt`、`logs.sha256`。本轮没有修改生产驱动或构建新内核。

### 历史r3轮次

**第三轮r3真机结果（2026-11-11）：失败，无RAW；用户随后确认已物理关机。** 用户重新明确物理冷启动、电量≥20%、温度正常后，原厂fastboot核验sdm845/解锁/槽b/4292mV；单次已核验RAM-only boot确认idle，system上传2365MiB/76s，只执行一次120秒run。`logs/231831-run.log`结果hung 1310720 0，run退出2；`logs/231831-run.log.live.5:3413`记录`phase=6 primary=-9 cleanup stop=0 reset=0 dma=0 cci=0 restore=-9`。最终日志8991行明确`MEDIA QUIESCENCE UNCONFIRMED: audio=0 camera=0x59; RAM retained, no loader return; physical cold power-off required`。用户已明确确认运行后的物理关机；随后仅进行本地排查，未重跑、软件重启或写分区。

- **推断范围：** phase6为ARM，冻结事务代码只会在prepare、CCI open、传感器ID校验/模式配置及分配返回成功后进入该阶段。这不是独立ID原值日志，也不是stream-on或出帧证明。ARM primary=-9及dma=0按源码收窄到SMMU bind失败后的回滚失败；`physical_arm()`以FC_CLEANUP覆盖原bind错误，SMMU `put()`/sync仍缺精确失败日志，故具体首个寄存器和回滚点【待核】。不得靠放宽读回/退出条件处理。
- **已观察的保护行为：** 0x59表示baseline/context/cleanup/buffer保留，最终隔离原因本轮已在live和主日志可见；没有RWCAM001导出。stop=0不代表执行了stream-stop（ARM失败尚未stream-on）。31份主/live日志未见kernel panic标记，不能称正常返回。SOC100%、电池31.2–31.5℃、最高已记录芯片41.4℃；不代表挂起后温度或保护触发验收。
- **完整性：** 实际载荷kernel/root哈希与选定文件一致，实际boot-args379字符；冻结源码、31份日志及稳定内核/.config/root/system前后哈希全部核对。未改驱动或新建内核。证据：`../work/imx371-r3-phone-20261111/evidence.md`、`result.json`、`key-lines.txt`、`logs.sha256`。
- **前次预检与复盘：** 本轮之前曾因fastboot无SOC/温度读数而停止，用户补齐新确认后才运行。记录保留于`../work/imx371-r3-phone-precheck-20261111/`。摄像头上电没有有效健康样本同步门控，20秒延迟/异步监控仍不能代替准入。WSL与Windows system原有哈希不同，已明确区分，未同步覆盖。日志分析只认精确正向`RWCAM001 exported`，不能让`no new recording published`匹配为成功；Windows生成SHA清单须使用LF以免Git Bash把CR当路径字符。

- 已实现默认关闭的 `CAMERA_IMX371` 后端：CCI/IMX371、CSIPHY2→CSID0→VFE0/RDI0、受限SMMU映射、事务清理与RAW导出。必须显式提供 `cam=2 cam_power=1 cam_raw=1 cam_baseline=1 cam_isolated=1 ddr=0`；这些参数不是新的真机授权，也不能用于重跑已使用的loader会话。
- 首轮 `logs/092938-run.log` 在TITAN供电阶段失败并返回。第二轮根据固定Linux源码与Nura基线加入GCC_CAMERA_XO门控，但 `logs/101307-run.log` 仍以清理失败-9结束，结果为hung而非returned；用户已确认物理关机。六次RPMh ACK不等于电压实测，也不证明传感器或DMA工作。具体主失败寄存器尚未定位。
- 诊断版r3独立产物：`../work/imx371-capture-20261111-r3/hakios-kernel-camera`，SHA256 `191cedef7d2474567559f78f3bddde411c7f8cae264111a1882b3ce3ba175220`。新增主失败阶段与独立stream-stop/reset/quiesce/CCI-close/restore结果、精确masked读回错误；保持既有电源值和安全判定。隔离停机日志保留live-ring布局并清理缓存，不允许带未确认资源返回loader。
- 事务扩展回归3154项、physical provider1455项（1244个访问故障点）通过；QEMU错机型在MMIO前拒绝，hello启动并返回，hello退出导致预期initproc panic。这些是r3上机前已有的本地验证，不是相机实机成功或完整Darwin无panic验收；本轮真机失败结果见上。
- RAW导出合同仍为RWCAM001，payload偏移4096、4656×3456 packed RAW10/BGGR、stride5824。Nura的4656×3496/SRGGB元数据不能代替这条本地实现的实测图像。当前没有可交付RAW或Camera.app支持。

详细证据：`../work/imx371-capture-20261111-r2/evidence.md`、`../work/imx371-capture-20261111-r3/evidence.md`。

## r4 构建与上机前准备记录（2026-11-12，历史）

**当时的准备状态（后续单次实测见上）：** `../work/imx371-r4-phone-20261112/`保存环境、输入/工具哈希、本地预检载荷及`runbook.md`。保持r3同参数120秒/20秒采集延迟，仅换r4内核；8项输入哈希/载荷kernel与root、8个环境拒绝变体、保存的loader策略115项主机断言通过，估算379/607字符。没有查询手机，当前原厂fastboot/健康/新idle均未核实。真正上机仍需本轮新冷启动/电量温度及主动相机操作确认；基线投票保留至冷启动，异常必须停止并物理关机，不重跑或软件重启。本地预检载荷不上传，正式xl run重新生成epoch/载荷并核对实际参数。

已补齐SMMU绑定与恢复各自的第一条底层失败记录，并保留原始bind错误；没有修改寄存器写值、轮询次数、映射范围或隔离判定，没有新增boot-arg，也没有执行quirk探测/补偿。

- `bind_failure`和`restore_failure`分别只记录第一次read/write/readback/sync/quiescence失败。offset相对Apps SMMU基址，包含code、mask、expected、observed、observed_valid。回调失败时observed_valid=0，不能将打印的0当测量；成功回调读到全1仍拒绝，并标记该次读值存在。普通读取mask=0不表示相等判定。op=none只代表没有底层失败记录，不能覆盖bind_result中的策略拒绝。
- `physical_arm()`不再让rollback错误覆盖bind错误；外层事务仍独立执行清理，清理失败最终返回FC_CLEANUP=-9，资源隔离和失败恢复禁止重试保持不变。诊断赋值不增加MMIO，不在持有SMMU锁时打印；事务结束后输出context/CB/GR1、候选槽及原SMR/S2CR、bind/restore首错。
- 已扩展主机测试：CAMSS380项；physical provider1457项/1244个原物理访问故障点，独立RAW格式解析和AArch64对象编译通过。忽略FAULT模型现在得到primary=-5/readback，TLB-sync超时模型得到primary=-6/sync；两者仍restore=-9/state0x59且不stream、不导出、不释放、不再次MMIO恢复。read/write/all1/未知观测、完整sync状态、persistent FSR及恢复各访问故障点均覆盖。模型不是已确认的真机根因。
- **目标构建与产物：** `../work/imx371-capture-20261111-r4/hakios-kernel-camera`，SHA256 `49efc5b5e4e667ad5824bbe5d2b1730523aa4ff276fba405e8c366145b337613`。新对象编译及内核重新链接完成；raw make退出2，仅Libkern/IOKit/Private symbolset及check_all_exports/父目标失败，项目judge通过，不称全目标无错误。产物包含新诊断格式串和SMMU/camera符号，输入快照/哈希均核对。
- **验证范围：** 除上列380/1457项外，协议3154项、只读/分发93项、停止门控108项及GIC49项均通过。原305项组件回归在r3/r4上的160887个MMIO/读回/延迟事件摘要相同（FNV64 4f712712893def20），仅证明受测模型路径操作不变。QEMU两次独立启动均使用导出的同一内核：cam=2错机型在MMIO前拒绝，cam=0不启动摄像头；均到hello并返回，均有预期hello退出initproc panic，不是完整Darwin无panic验收。
- **证据与边界：** 任务起始11-11、完成11-12，目录保留起始日期。`../work/imx371-capture-20261111-r4/evidence.md`/`validation.json`记录产物验证；`../work/imx371-diagnostics-r4-20261111/`保存编排、配置检查和trace对比。首次测试辅助断言失败及临时原日志不可用的边界如实记录，最终测试均重新运行并持久保存。Windows/WSL稳定内核、默认.config、root/system哈希不变，生成驱动选择已恢复默认。未改loader或操作手机，r4未上机，camera仍missing；没有宣称硬件根因已修复。全仓provenance退出1，仍有mkdatavol.py/sparse-split.py两项既有fastboot flash文本问题（文件/scanner与HEAD一致，旧/新规则均无对应例外），未扩大白名单；扫描仅覆盖主仓tracked路径，不代替设备驱动审查。

## r3 后本地排查：SMMU 同码故障复现（2026-11-11）

用户确认物理关机后，仅做源码/公开资料核查和WSL独立主机复现，未改生产驱动或启动手机。

- **r3已确认的诊断缺口（r4已修复诊断，不代表硬件故障已修复）：** r3冻结源码`hakios.camera_imx371_hw.c:498-504`在bind失败且回滚失败时将原始错误覆盖为FC_CLEANUP，外层`report.primary`因此并非总是首错。SMMU `put()`及sync路径又没有保存首个操作/offset/expected/readback，现有`primary=-9`不足以定根因。
- **有来源的候选：** [Linux v6.14 qcom SMMU实现](https://raw.githubusercontent.com/torvalds/linux/v6.14/drivers/iommu/arm/arm-smmu/arm-smmu-qcom.c)的`qcom_smmu_cfg_probe()`/`qcom_smmu_write_s2cr()`说明某些固件忽略FAULT写入、将BYPASS写入转为FAULT，并通过探测才启用quirk。当前camera绑定及回滚都直接写S2CR=0x20000并做整字读回；若旧值0x200ff且写入被忽略，两处均失败。2026-11-08本机Apps-SMMU日志`logs/151229-run.log:3300`确有空闲槽0x200ff，但不能代替r3当前槽的实测，也不能将quirk当作全SDM845通性；未执行BYPASS探测或扩大映射。
- **当时的真实C代码主机复现：** 该轮camera C/header与r3冻结快照逐字相同，复制到WSL独立目录后仅扩展MMIO测试模型。①忽略FAULT写入；②持续TLB同步超时；两者均复现`phase6/primary=-9/restore=-9/state0x59`，stop/reset/dma/cci均0，未stream-on/导出/释放，且再次restore不访问MMIO。模型首地址和值仅是fixture，不是真机寄存器结论。
- **验证：** CAMSS基线305项、provider原1455项加两个新场景共1457项通过，ASan/UBSan和严格编译开启。无新目标内核链接、QEMU或真机验收。证据`../work/imx371-smmu-investigation-20261111/`含源码快照/哈希、生成harness、编译命令和日志。
- **复盘约束：** 可复现相同症状不等于唯一根因；RAM字典式MMIO模型漏掉固件写入语义。保留原bind错误与首个bind/rollback操作、offset、期望/读回或sync status才可区分；不得直接屏蔽读回位、猜测旧值或放开资源隔离。摄像头仍missing，没有宣称已修复。

## 历史只读预检（2026-11-10）

下文只描述最初的cam=1实现，不代表原生cam=2的当前实现范围。

`logs/230617-run.log`：联合90秒RAM-only会话正常返回，完整读出11个CAMCC寄存器及18个GPIO，出现`snapshot complete (read-only)`。没有传感器供电、CCI事务或DMA。最高已记录芯片温度70.4℃，BQ274xx SOC100%；但battguard读数-1%和退出GPU SMMU恢复失败仍未解决，不能称整体验收全绿。联合内核SHA256 `d8d9b82c36ac43d3877878bc67da98f094061d647fcd2aa57ebdc5e7475cc65b`，证据见`../work/three-preflight-20261110/evidence.md`。下方本地验证/未操作手机描述为首版开发时的历史记录。
相机 App 不能因此视为可用；`device.conf` 的 camera 保持 `missing`。

## 实现范围

- `drivers/camera/hakios.camera.c` 在内存分配、线程启动及 Redwood 硬件初始化之前拦截 SDM845。
  Qualcomm Kryo 385 的 MIDR 或 fajita 帧缓冲标识任一命中，都不准进入 Redwood 路径；未编译新后端时明确拒绝。
- `devices/fajita/drivers/camera/hakios.camera_sdm845.c` 是设备层只读后端（含 fajita 专属引脚，不能套用其他 SDM845 手机）。
  必须同时匹配 Kryo 385 MIDR 和 framebuffer `0x9d400000`；这些标识用于防止误路由，不是密码学身份认证。
- 仅接受 `cam=1`，默认等 20 秒，`cam_after` 严格限制为 0–120 秒。
  `cam=2..UINT32_MAX`、非零 `cam_fake` 和身份不符均在映射寄存器之前拒绝。
- 一次读取 11 个 CAMCC 寄存器、18 个 GPIO 的配置与电平状态；GPIO 分别映射到 EAST/NORTH/SOUTH tile。
  映射失败或读到全 1 立即停止。读到全 0 仅记为原始状态，绝不宣称传感器存在或时钟可用。
- 不读 CCI/CSID/CSIPHY/VFE/SMMU；不做 I2C 事务、时钟/复位/电源写入、RPMh/SPMI 请求、DMA、传感器 ID 探测、存储访问。
  不创建 `/dev/hakios-camera`，不产出假帧，不占用 `camera-mem`。无须新增 PMIC/存储写入白名单。
- `CONFIG_HAKIOS_CAMERA_SDM845` 默认关闭，依赖 `CAMERA`；默认 fajita 配置仍关闭摄像头。
  显式实验片段为 `devices/fajita/configs/fajita-camera.config`。没有新增 boot-arg 名称。

## 硬件证据与差异

直接解析两份本地二进制设备树，而不是只看旧反编译文本：

| 本地文件 | 来源 | SHA-256 |
|---|---|---|
| `../work/fajita-running.dtb` | 运行过的 Nura 6.14 | `198357ea48e4c394b26d6b500ddb8c0ba8447791956bdbf6ed88e682563be1ce` |
| `../work/fajita.dtb` | `linux-postmarketos-qcom-sdm845-7.1_rc1-r4.apk` | `b387a7cb4801f58324dfbf886ee9eb6dd81acc3955974e5a380cb177e5714dfd` |

复查脚本及解析记录：`../work/camera-dt-evidence.py`、`../work/camera-dt-evidence.json`。
节点路径以 `/soc@0/` 开始。phandle 是各 DT 内部编号，不能跨树直接比较。

| 传感器节点 | 7-bit CCI 地址 | Reset | MCLK 引脚 | 设备树覆盖 |
|---|---|---|---|---|
| IMX371（front 引脚组） | bus0 `0x10` | GPIO9，低有效 | GPIO14 | 两份都有 |
| IMX519（main 引脚组） | bus0 `0x1a` | GPIO28，低有效 | GPIO13 | 仅新包 DT 有 |
| IMX376K（sub 引脚组） | bus1 `0x10` | GPIO23，低有效 | GPIO15 | 两份都有 |

三者 DT 均要求 24 MHz。旧树的 IMX371/IMX376K 是四条 D-PHY lane；新树 IMX519 的
`bus-type=1`、`data-lanes=<1 2 3>` 描述 C-PHY 三 trio，不能拿四 lane D-PHY 配置直接复用。
节点存在、`status=okay`、orientation/rotation 都不是读到芯片 ID 或出帧的证明。

- CAMCC：`0x0ad00000 + 0x10000`。
- CCI：`0x0ac4a000 + 0x4000`；bus0 GPIO17/18，bus1 GPIO19/20。
- CSID0/1/2：`0x0acb3000 / 0x0acba000 / 0x0acc8000`。
- CSIPHY0/1/2/3：`0x0ac65000 / 0x0ac66000 / 0x0ac67000 / 0x0ac68000`。
- VFE0/1/lite：`0x0acaf000 / 0x0acb6000 / 0x0acc4000`。
- 旧树 SMMU SID/mask：`0x808/0, 0x810/8, 0xc08/0, 0xc10/8`。本次不分配或修改 SMMU context。
- LC898217XC：旧树 sub actuator `bus1:0x74`；新树另有 main actuator `bus0:0x72`。
  不能复用 Redwood 的 DW9800 对焦写入。

### 已取得的 IMX371 实现参考（2026-11-10）

已从公开 SDM845 Linux 固定提交 `85f1df2a4ec71d7a91dd95a7a49f889d1595ffa8` 下载真实 [drivers/media/i2c/imx371.c](https://gitlab.com/sdm845-mainline/linux/-/blob/85f1df2a4ec71d7a91dd95a7a49f889d1595ffa8/drivers/media/i2c/imx371.c)，只读核查，未执行或合入其GPL实现。保存于 `../work/imx371-reference.9gKsU1/imx371.c`。此前“没有定位到传感器模式表”的资料缺口已缩小，不能继续将它说成必须由用户提供的阻塞。

核实事实：芯片ID地址0x0016、16-bit期望0x0371；24MHz外部时钟、四lane D-PHY、654MHz link frequency（每lane1308Mbps）；存在4656×3496模式表、行长6032、默认帧长3552，以及stream on/off。电源代码依次执行bulk regulators enable、400–600us等待、释放reset、使能外部时钟、1000–1200us等待；掉电关闭时钟、拉回reset、禁用电源。具体GPIO极性与电压仍以板级DT及regulator语义核实，不能把该驱动中“vcore 1.2V”的通用注释替代本机DT的1.05V。

**这只是可追溯实现依据，不是相机已经可用。** XNU仍缺SDM845传感器控制、CSIPHY/CSID/VFE与SMMU真实RAW写回和用户态集成。首个采集目标优先IMX371，可避开IMX376K的供电命名矛盾和IMX519的C-PHY差异。

### 上电流程的阻塞点

两份 DT 都保留同一供电命名矛盾：IMX376K 的 `vana-supply` 指向 **GPIO79 / 1.05 V**，
`vcore-supply` 指向 **GPIO78 / 2.8 V**；pinctrl 却把 GPIO78 叫模拟电源、GPIO79 叫数字电源。
本次原样记录，GPIO78/79 日志不使用 VANA/VDIG 标签，**不猜测交换、不开启这些电源**。

IMX371 是 GPIO104 / 2.8 V 和 GPIO117 / 1.05 V；IMX519 是 GPIO27 / 2.8 V 和 GPIO8 / 1.05 V。
共享 VIO 是 PM8998 LVS1 / 1.8 V。主/副对焦电源开关分别为 GPIO31/77。
这些只是 DT 声明，供电顺序、共享所有权、掉电还原和传感器寄存器表仍须核实。

### 寄存器和 GPIO tile 来源

读取 Linux v6.6 的下列文件，仅提取地址/布局事实，没有运行下载的代码：

- [camcc-sdm845.c](https://github.com/torvalds/linux/blob/v6.6/drivers/clk/qcom/camcc-sdm845.c)：
  TITAN_TOP GDSCR `0xb134`、SOC_AHB CBCR `0xb13c`、CCI CBCR `0xb0f0`；
  MCLK0–3 CMD `0x4004/4024/4044/4064`、CBCR `0x401c/403c/405c/407c`。
- [pinctrl-sdm845.c](https://github.com/torvalds/linux/blob/v6.6/drivers/pinctrl/qcom/pinctrl-sdm845.c)：
  TLMM `0x03400000` 加 EAST `0x100000`、NORTH `0x500000`、SOUTH `0x900000`；
  GPIO CFG 为 `tile + pin*0x1000`，IO 为 CFG+4。
  本次 EAST 为 GPIO8/9/27/28/77/78，NORTH 为 GPIO31/79/104/117，SOUTH 为 GPIO13/14/15/17/18/19/20/23。

## 本地验证

```sh
python3 tools/camera-sdm845-test.py
python3 tools/drivers-check.py
python3 tools/hakios-device.py check fajita
python3 tools/boot-args.py --check
```

- 70 项实际 C 代码主机测试通过：只读后端 24 项，公共入口在后端编入/未编入时各 23 项。
- clang `-Wall -Wextra -Werror`，AddressSanitizer / UndefinedBehaviorSanitizer。
  模拟 MMIO 用 `mprotect(PROT_READ)`；错误地址/大小会断言失败，写寄存器会触发保护。
  用不同值验证 18 个 GPIO 的 tile/offset；覆盖无参数/0、非法模式、fake、身份不符、延时边界、映射/线程失败、全 1 读数。
- 49 个 common 驱动文件检查、fajita 设备仓检查、364 个 boot-arg 检查通过。
- 构建脚本为 `../work/build-camera-preflight.sh`，使用独立 `.config` 和输出目录，
  不覆盖 `hakios-kernel`、默认 `.config`、`root.apfs`、`system.apfs`，并在构建后复核哈希。
  WSL 使用既有已修改构建树；这不是从干净上游重建。只复制本任务的摄像头源文件/实验配置。
  XNU 原始 make 的 symbol-set 检查失败必须单列，只有编译/链接通过且文件本轮重新生成才接收候选产物。

最终构建：WSL `~/hakios-camera-preflight.XzxftU`；已导出到
`../work/camera-preflight-20261110/hakios-kernel-camera-preflight`，SHA-256
`1c96f274b93ead4da7f33f79fdcf371cc22b1df70526ccc9d742e1de1df420bb`。
同目录有 `kernel-build.log`、`camera.config`、`outputs.sha256`、`stable.sha256`、`restore-config.log`。
原始 make 返回 2，仅 `Libkern/Private/IOKit.symbolset` 和 `check_all_exports` 及其父目标失败；
本轮两摄像头文件重新编译、内核重新链接，`llvm-nm` 确认 `_hakios_camera_init` 和
`_hakios_camera_sdm845_init` 均存在。稳定内核/默认配置/root/system 哈希复核一致，驱动选择已恢复默认。

主机测试及链接不证明硬件访问成功。没有运行真机或 QEMU 摄像头采集。

## 上机边界及后续验收

本次未执行 fastboot、SSH、重启或刷写，未修改 loader 策略。实验配置不是现有 loader 的即用运行命令：
它仍继承 fajita 的其他参数，必须单独核查 RAM-only profile 和镜像组合；不可自动改用会写 logdump 的普通 loader。
后续上机须用户重新确认物理冷启动和电量/温度，电量低于 20% 或温度超过 95℃停止。

预检验收只认 `camera-sdm845: snapshot complete (read-only)` 和完整寄存器日志，不认相机枚举、假帧或桌面出现。
其后仍需分别验证：传感器/供电依据 → 有界上电及 ID 读回/还原 → CAMSS 测试图案 DMA → 单传感器 RAW →
曝光/对焦 → 软件 ISP 与 FigCapture。已有用户态桥接和四摄编号是 Redwood 专属，未替换之前不得宣称 iOS 相机可用。
