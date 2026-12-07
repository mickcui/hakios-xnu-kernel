# Fajita tearing：T01–T05 实验记录

日期：2026-11-09。设备 OnePlus 6T / SDM845 / Adreno 630。

本轮仅实现 T01–T03 的观测和 T04/T05 的设计前置条件。**不写 TE、Autorefresh、CTL/IRQ 寄存器，不改 Shader、GPU Recovery、显示节拍或稳定镜像，不写手机分区。** 所有上机须独立 RAM-only loader + fastboot boot，并在每一轮前由用户确认物理冷启动、电量≥20%、温度正常；温控95℃、电量20%的停机门控保留。

## 基线与不能省略的限定

`logs/221106-run.log` 核实 CTL0→LM0→PP0→DSI0，command mode；10份配置一致：tear=0、sync=0x80088（counter=1、external TE=0）、autorefresh=0x80000001（enable=1、配置frame_count=1）。窗口3087帧中435次是 **layer复制前未完成引用fence的观测**，不是435次数据损坏。已回收日志中的活动五秒窗口约32–51 FPS，既有用户反馈为约60 FPS；这两种口径不能合并成通过验收。

GPU完成、CPU复制函数返回、CPU写入对设备可见、DPU取数结束、DSI链路结束、面板显示完成是不同事件。没有对应观测的列必须标unknown，不补造时间。

## T01：对象身份、generation与实际等待目标

### 新增观测

- 每次创建IOSurface分配64位、单次启动内单调递增的 `object_id`。SID会复用，不能独立充当身份；用户共享的registryID仍保持原ABI。
- 在GPU提交桥已有GPU锁保护下维护：
  - `ref_generation`：该对象又被一次成功submission引用；同一submission的BO别名去重。
  - `write_generation`：submission的BO权限含 `MSM_SUBMIT_BO_WRITE=0x2`；同一对象/提交仅计一次。
  - `write_fence`：最后一次声明写权限的submission。
- **这些是观测/声明generation，不是“像素实际写过”的硬件版本号**。读写权限都设置的驱动可能保守声明写；CPU无锁写、其他对象别名仍可能不被这些计数覆盖。
- `WAIT_BEGIN/END.target`记录 `MiniIOSurfaceDrawn()` 原来实际选择并传给gpuWait的fence，保持原有选择位置和等待逻辑，不能用等待前的另一次快照代替。
- 记录enqueue、GPU引用、每个CPU复制线程的行区间begin/end，以及settle补绘、settle跳过、底层清黑和原始show入口。
- CPU seed事件只是已有非只读lock/unlock路径的通知，不建立新锁，也不证明实际字节被修改。

### 对应关系

用 `(object_id, exact_wait_target_fence, fault_epoch)` 查到当时的generation，再与copy-start比较。纯READ引用前进而write_generation不变，要与新WRITE声明区分。

应分别报告：

1. 等待目标generation未知／等待发生在窗口之前。
2. wait被跳过、GPU状态未知、fault epoch改变。
3. 相同声明write generation，可能有新的READ引用。
4. 等待与复制前已是不同声明write generation。
5. copy期间又提交了声明WRITE的工作。
6. copy前最后write_fence仍未完成。

**观察到generation相同不能证明复制期间不可修改。** T04需要真正的source lease/生产者释放协议，不能把这里的计数器当作互斥锁。先不修 `MiniIOSurfaceDrawn` 的旧fence选择，也不改其500ms失败后仍显示的既有行为。

## T02：Linux Autorefresh原则与只读DSI观测

### 用户指定的历史补丁

https://lkml.iu.edu/hypermail/linux/kernel/2101.1/01148.html

2021-01-09，`[PATCH 5/9] drm/msm/dpu: Disable autorefresh in command mode`：bootloader可能为了splash留下autorefresh，而当时Linux没有相应管理。新增prepare_commit在master检测到autorefresh开启时：断开external TE → 写autorefresh=0 → 等待正在进行的PP传输 → 重连TE。

其中 `is_ongoing_pptx()` 用 `0 < wr_ptr_line_count < vdisplay`；补丁的get_vsync_info只是调用既有实现，不能从补丁自行推算寄存器。该版本每次poll前udelay(2000)，超时只是报错后重连TE，**不能直接作为本实验的超时/回滚策略**。

Linux v6.6已把相关逻辑移至 `dpu_hw_pp_disable_autorefresh()` 等位置。现机tearcheck关闭且既往WR line始终0；不能据此套用该predicate宣称无传输，更不能直接复制写寄存器顺序。

### 新增只读采样

默认1ms一次，独立普通优先级线程，不改变显示线程的固定延时/beat。实际采样间隔和间隙由时间线给出；不是硬实时保证。

- PP0 INT_COUNT、LINE_COUNT、tearcheck、vsync、autorefresh。
- 两组MDP IRQ STATUS/ENABLE、CTL0 START。
- 对已经核实的CTL0/LM0/VIG0路由，读VIG0 SRC0_ADDR、stride、format、op；路由不匹配即标未知，不猜当前pipe。
- 读DSI0版本，只有已核对的6G major=3、minor=0x20020001才读STATUS0/INTR_CTRL；其他版本不继续读这些状态寄存器。
- MMIO测量前后仅加CPU读序屏障以界定采样区间，不清IRQ、不改变显示cache/寄存器配置。

**4字节偏移不能漏掉**：Linux v6.6 `dsi_cfg.h` 的 `DSI_6G_REG_SHIFT=4`；`dsi_host.c` 把它加到ctrl_base。DSI0 DT基址0x0ae94000，因此STATUS0为基址+4+0x004，INTR_CTRL为基址+4+0x10c；不是直接+0x004/+0x10c。CMD_MODE_MDP_BUSY=0x4，CMD_MDP_DONE状态位=0x100（mask位为0x200）。只读，不复用会写回清状态的Linux IRQ函数。

### 时间语义

- DSI busy的0→1或1→0只给出相邻采样之间的**转换区间**，不产生精确传输开始/结束时刻。短传输可能完全漏采。
- PP/DSI Frame Done锁存位不清除；连续为1不能计成多个完成事件，不能配对到当前swap。
- GPU completion word前进也是软件观察到的状态，不是精确GPU signal时刻。
- 只读阶段无法提供真实逐帧PP FRAME_DONE时间戳。若后续接管IRQ，需要单独授权且按唯一kickoff token计数。

## T03：同一缓冲区竞争证据

每个复制helper记录独立copy operation ID、目标行区间、源/目标VA、source object/generations/fence状态。BEGIN的GPU快照结束之后才进入复制；END在复制循环结束、后续GPU快照之前取时。

**COPY_END只表示CPU复制循环已返回，不表示写合并缓冲已排空或DPU已看到所有字节。** 本轮不额外对目标framebuffer执行cache clean或写屏障来修复显示。

硬件记录同时带console提供的boot framebuffer PA、SSPP编程地址和DSI busy。分析器统计复制区间内完整落入的busy采样，以及地址数值相等的采样。SSPP值是device address；在没有核对DPU地址转换/旁路状态前，不把数值相等自动写成物理别名已证明。也不把busy期间处于CPU复制循环就等价为同一像素已经撕裂。

## 二进制RAM时间线

`fb_pp_diag=1 fb_timeline=1` 开启。沿用 `fb_pp_start/fb_pp_secs` 窗口。

- `fb_trace_mb=64`：8–128MiB；固定128字节事件、256字节头，不覆盖旧记录。
- `fb_trace_us=1000`：1000–100000us；只是诊断线程的采样频率。
- 每条记录有reserve序号、实际观察begin/end、类型/flags和payload；sequence最后以release发布。
- 多生产者不持全局spinlock；停机时若有未提交slot，解码器报告hole，不能冒充完整事件。
- 超出容量记录dropped/full；transport_complete=false，不继续宣称完整时间线。
- 停止记录后缓冲区保留至loader取回；返回时只清理**诊断RAM缓冲**的cache以交付USB，不改变渲染内存cache策略。
- loader通过新增、向后兼容的XNULIVE3字段取得缓冲区，检查内核RAM窗口、长度/溢出、magic/版本/record size/frozen状态后才允许导出；运行中拒绝导出。
- 新loader仍用LOADER_RAM_ONLY=1构建，原稳定loader/内核/root/system不覆盖。

导出与解码（仅在用户确认的RAM-only会话结束后）：

```sh
XL_RAM_ONLY=1 ./xl displaytrace logs/T01-before.bin
python -I tools/display-timeline.py logs/T01-before.bin --out logs/T01-before-decoded
# 若另有内置源surface录制，可加 --recording logs/T01-before-recording.raw
```

输出：

- `timeline.csv`：所有已提交事件，按观察时间排序，保留原reserve序号。
- `buffer-states.csv`：surface状态观测，不是已经实施的ownership状态机。
- `copy-intervals.csv`：每段CPU复制的generation对应、声明写提交、DSI busy及地址匹配采样。
- `dsi-busy-intervals.csv`：转换时间区间，精确Frame Done时间明确不可用。
- `summary.json`：完整性、丢失、采样间隙、所有限定；无自动“验收通过”。

时间线含内核VA/物理地址，只在本地保留；外发前应按需要脱敏。

## T04：独立双缓冲对照设计（未执行）

前置条件：先取得可解释的T01–T03数据；确认source写入者、DPU地址转换/地址位宽、原pipe格式/stride及当前传输完成判据。

源surface和scanout缓冲是两个独立生命周期，不能只改scanout地址：

1. 取得对应source generation的不可变lease；等待它的确切GPU fence。仅retain对象、等待旧fence或二次读取generation都不构成lease。
2. Buffer A归DPU/旧画面所有；Buffer B处于FREE→PREPARING。B必须是驱动拥有、对DPU可寻址的DMA内存，不是任意CPU VA，也不能随意占用bootloader保留区。
3. CPU只写B；完成复制后依据实际cache属性/SMMU/IOMMU布局执行已核对的cache maintenance及屏障，B→READY。
4. 停止新的autorefresh触发并可靠排空当前传输；发生超时立即停止实验，不盲目复位GPU或继续切地址。
5. 在确认合法的command-mode边界设置B的plane地址/flush并kickoff，分配唯一提交token，B→INFLIGHT；不凭旧sticky DONE释放A。
6. 收到属于该token的新PP FRAME_DONE后，B→当前画面，才释放旧A及相应lease，允许下一帧复用A。
7. 丢帧/超时不得把正在读的缓冲转成FREE；测试失败保留证据并物理冷重启恢复基线。

SDM845 SSPP编程地址不等同物理地址，尤其不能把可能高于4GiB的XNU分配地址截成32位。实验前必须确认DMA mask/IOMMU映射；本轮没有分配或切换scanout A/B。

## T05：Autorefresh接管设计（未执行）

按Linux的同步原则分开处理“禁止新传输”和“等待已有传输结束”，再做明确CTL kickoff和新Frame Done跟踪。外部TE需先核对panel DCS状态、pinmux、路由/极性及输入活动；不能直接设置bit20。

必须建立受控的IRQ确认/新事件判据，避免把bootloader遗留pending位当新提交完成。当前WR line=0且tearcheck关闭，不能把Linux旧predicate孤立当可靠idle条件。必要时结合DSI MDP busy，但它也不是每个SSPP内存读的逐拍跟踪。

## 录像与验收

现有 `rec_secs` 保存的是源IOSurface，且在CPU显示复制之后另行读取；它既不等同面板的物理输出，也可能跨越源surface的再次更新。不能用它证明扫描撕裂消失。要验收黑带/斜切，应由另一设备录物理屏幕并记录操作时刻；源录制可作辅助，借其mach时间与timeline对齐。

修复尚未实施，所以**不存在可提供的修复后录像或日志**。目前先保存基线；每个后续实验须记录kernel/loader/root/system哈希、完整boot args、时间线完整性和视频来源。

最终验收仍需一次连续300秒左右滑动：无横带/斜切、近60FPS、fence无错误、受控DPU buffer无重叠写入、0 panic/0 GPU Hang。重诊断日志/采样开启时的FPS不替代关闭重诊断后的性能复测。状态只有真机验证后才能标完成。

## 235410轮实测结果（2026-11-10分析）

本轮240秒正常返回，337380条RAM记录完整回收，0 dropped、0未提交slot、12723段copy全配对。完整输出位于 `logs/235410-timeline/`，细节与逐事件样本见其中的 `evidence.md`，按正常swap归组的统计另存 `frame-summary.json`。

- T01：2373/4234个正常swap至少一段helper的声明write generation与实际等待fence不匹配；代表swap249等待447/gen123，却复制449/gen124，且复制结束后的GPU采样仍未完成449。**同步契约缺口已经实测，不再只是从旧435次采样推测。** 不将这些数值计为损坏帧数。
- T02：DSI major3/minor0x20020001符合只读白名单。147441条HW记录中127585条DSI MDP busy，但Linux旧WR-line active predicate一次也没有成立；本机当前配置下WR=0不能单独判idle。PP_DONE一直锁存为1；不提供伪造的完成时间。
- T03：CPU PA和VIG0 SRC0_ADDR原始32位值均0x9d400000、stride均4320；12184段copy内采到MDP busy且地址值相等。记录到活动重叠，但地址转换与逐拍取数仍有限定，需受控实验区分两种竞争的视觉贡献。
- 物理录像已收到并隔离保留：46.33秒、720×1280、HEVC、30fps，无creation_time。10.5s/25.5s原尺寸帧可见图标和壁纸的水平内容缺口/几何断裂。不能把它们强行对应某个swap；相机和重编码影响仍需保留限定。
- 最大HW采样间隙78.238ms；记录传输完整不等于物理事件无漏采。GPU fault有效快照均0，最高记录70.7℃，SOC100%，未见panic/GPU Hang。没有实施修复或五分钟验收。

后续优先隔离source ownership：真正的lease及GPU完成后的CPU可见性，再做独立scanout双缓冲/受控autorefresh对照。源像素的CPU cache处理也必须按实际映射属性核对，不能盲目clean陈旧CPU cache覆盖GPU新数据。

## 来源

- 用户指定补丁：https://lkml.iu.edu/hypermail/linux/kernel/2101.1/01148.html
- Linux v6.6 `drivers/gpu/drm/msm/disp/dpu1/dpu_encoder_phys_cmd.c`
- Linux v6.6 `drivers/gpu/drm/msm/disp/dpu1/dpu_hw_pingpong.c`
- Linux v6.6 `drivers/gpu/drm/msm/disp/dpu1/dpu_hw_sspp.c`（VIG0 catalog base=MDP+0x4000，SRC0_ADDR=+0x14）
- Linux v6.6 `drivers/gpu/drm/msm/dsi/dsi_cfg.h`、`dsi_cfg.c`、`dsi_host.c`、`dsi.xml.h`
- 既有实测：`logs/215449-run.log`、`logs/221106-run.log`
