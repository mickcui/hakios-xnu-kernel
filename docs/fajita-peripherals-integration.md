# Fajita 蓝牙、滑块与手电适配记录

日期：2026-11-11。**受控滑块首轮已识别silent/vibrate/ring三种状态，恢复原始上下拉并正常75秒返回；基础GPIO链路通过，完整系统功能未完成。** `device.conf` 中 slider为`partial`，bluetooth/torch仍为`missing`，默认设备配置保持关闭。未写分区、改 loader、提交或推送代码。

## 最新实测：受控配置首轮基础通过

`logs/223652-run.log`：用户在获知临时GPIO配置/恢复测试后确认新fastboot。核对解锁/槽b/4282mV，单次禁写loader boot、确认idle后运行18驱动滑块内核b7d98bdf…f713295；只给slider_configure=1及健康监测等参数，没有BT/torch/GPU/无线电参数。

三根GPIO原始CTL均为0x1；临时bias-disable初始化通过精确读回，随后报告：

| 内核运行时间戳（秒） | 状态 |
|---|---|
| 180.841619 | silent |
| 240.184207 | vibrate |
| 240.332943 | ring |
| 240.779067 | 采样结束，继承pull配置已恢复并读回 |

以上是内核运行时间戳，不是会话持续时长；采样窗口约60秒。后两种状态在末尾才被确认，事件间隔不证明每档连续稳定3秒，也不证明反复往返稳定性。此次静态hello没有运行用户态输入桥或SpringBoard，所以不代表系统静音／振动策略已生效。

75秒定时结束，返回21166字节，15份保存日志无panic、无恢复失败或隔离。SOC100%、电池27.8–28.1℃，芯片最高已记录37.1℃。稳定内核/.config/root/system哈希不变，没有点灯、启射频、写分区或当前会话重跑。证据`work/slider-phone-20261111/`：`slider_basic_test_pass=true`，完整系统`functional_pass=false`。设备状态升级为partial，默认关闭不变。

## 受控滑块引脚配置实现

用户随后要求继续适配三段滑块。现已实现独立授权的 `slider=1 slider_configure=1` 路径：先检查三根引脚均为GPIO输入且IRQ未启用，只清除CTL pull[1:0]，保持mux/OE/驱动强度/其他位，逐次写入后精确读回。原只读模式及默认关闭行为不变。

配置前保存全部原值、写入前标记待恢复位；初始化失败、轮询错误、到期和正常退出均尝试恢复。CPU停驻后的panic路径不取滑块mutex、不等待回调、不释放映射，按原值补做恢复；任何未确认的恢复位阻止交还loader，保留RAM并明确要求物理冷关机。它不是忽略未知GPIO状态或任意pinmux编程接口。

主机回归在4KiB/16KiB VM页下各177场景、loader恢复/隔离门控108场景、3项旧错误负向回归通过。独立审查未发现已确认的遗漏，但保留“检查不能排除非协作TLMM写者”“现有日志函数有有界spin尝试”“MMIO与实际CPU停驻仍需真机验收”等限制。

新片段 `devices/fajita/configs/fajita-slider-configure.config` 单独启用该写路径，旧 `fajita-slider.config` 仍只读。共享头/空桩、参数目录、provenance及loader门控已集成。实现阶段只做本地验证；后续单独确认的首次真机测试见上节，没有复用旧会话。 原生iOS静音／仅振动策略仍未实现。完整机制与硬件依据见 [滑块文档](fajita-slider-bringup.md)。

独立产物已导出至`work/slider-configure-20261111/`：`hakios-kernel-slider` SHA256 `b7d98bdf421e0217306be91a599354484c1b1f8725c48ca74e4706cd8f713295`。18驱动滑块配置及17驱动默认配置均重新编译链接（原始构建仅既有kext符号集检查失败）。QEMU四种门控/默认场景均到hello并定时返回，无panic；不是物理GPIO写入验收。稳定镜像哈希不变，源码快照、主机/构建/QEMU日志、哈希和未来独立session.env均已保存；session.env在主机策略检查后，已用于上述单独确认的新真机会话；构建时的源码快照保留原样，后续状态注释和验收记录另行更新。

## 历史第三轮：只读会话正常结束，滑块被安全门控拒绝

`logs/212547-run.log`：用户再次确认新的fastboot，核对解锁/槽b/4275mV；单次同一禁写loader boot并确认idle后，运行r3内核（dba9189c…92221172）。到达hello，75秒定时结束并返回`21038`字节日志；主日志及保留的14份日志文件未见panic。稳定内核/.config/root/system哈希未变，未重跑、点灯、启射频或写分区。

- 蓝牙四引脚快照及释放成功；function均0，不代表UART控制器已启动。
- 闪光模块observer十寄存器快照再次成功；模块/通道使能为0、STATUS3仍c0；保守点灯门控没有被放宽。
- 滑块报告`CTL at 0x357e000=0x1 rejected: mux=0 pull=1 oe=0`：GPIO126已是GPIO输入，但内部下拉仍开启，不符合两份DT的bias-disable。它在首次扫描便停止，没有档位事件；随后映射释放和定时退出均未panic。受测的是失败清理，不是三档采样成功。
- 本轮SOC100%，电池30.8–30.9℃；芯片最高已记录样本40.4℃，之后约38.4–39.1℃。未触发保护阈值，不等于验证了温度/低电量熔断动作。

pull1=下拉、pull0=bias-disable由本机U-Boot `drivers/pinctrl/qcom/pinctrl-qcom.c:38,47-51,181-188`核对（参数值写入TLMM[1:0]）；没有将不匹配值直接忽略，也未编写/执行GPIO配置写入。本轮确认仅用于这次只读会话，不延伸为后续配置寄存器写入许可。

证据：`work/peripherals-phone-20261111-r3/`，含result.json、14份日志及哈希。会话正常结束/映射清理子项通过；完整三项预检和功能验收仍为false。当前已使用loader会话不能再次运行内核，且重复同一只读配置不会使滑块通过。

## 第二轮记录：页边界清理失败

`logs/210256-run.log`：用户重新确认fastboot后，核对解锁、槽b、4271mV；单次启动同一已验证禁写loader，确认idle后执行一次r2内核（5841368c…ee669b81e）75秒上限的只读预检。该轮panic后返回25641字节日志，并非正常跑满75秒。

- **蓝牙引脚快照完成**：GPIO45–48读出并出现完成标志，永久映射清理panic未重现；function仍为0，无UART/射频/固件活动。
- **闪光模块只读快照完成**：SID3:d300、APID252、EE0、type18/subtype03；十寄存器读取完成，MODULE/CHANNEL为0。STATUS3=d30a=c0，当前保守健康门控会拒绝点灯；没有解释为“已知故障”或绕过它，也没有PMIC数据写入。
- 电池SOC100%、4275mV、28.7℃；日志最高芯片温度样本38.4℃。仅证明本轮已有健康样本，不证明长时间保护动作已验证。
- **滑块失败**：首次轮询因继承CTL状态或读值不被接受而停止，未发布任何档位；随后`ml_io_unmap`触发`write_pte_fast: PTE write is unaligned`。尚未到hello，未触发75秒结束标志。

实际r2符号定位`poll_slider+0x120` → `ml_io_unmap+0x2c` → `pmap_remove_options`。XNU的`io_map()`以VM页取整，并返回带物理页内偏移的寄存器视图；`write_pte_fast`在16KiB VM页/4KiB硬件页时要求四个PTE一组对齐。GPIO126地址0x0357e000处于16KiB页内偏移0x2000，旧代码错误地直接用该视图与0x1000长度释放。

r3分别保存VM页对齐的分配base/span与寄存器视图，按原分配释放；新增拒绝CTL/IO的物理地址、数值和mux/pull/OE诊断，不放宽任何引脚保护。主机测试在4KiB/16KiB页各跑56场景，并通过三个负向变异测试（永久映射误用、偏移视图释放等）。该轮证据在`work/peripherals-phone-20261111-r2/`，稳定镜像哈希未变；当前loader会话没有重跑。r3已独立编译链接并通过QEMU三门控回归（原始构建仍仅既有kext符号集失败），产物`work/peripherals-20261111-r3/`，内核SHA256 `dba9189c9e6ecdeabba2bb1adc575e76b9b60da8b3f3a12feb0db74192221172`；随后已在第三轮验证失败清理及定时退出，见本文最新结果。

## 首轮记录：永久映射清理失败

`logs/204726-run.log`：已核对原厂fastboot、解锁、槽b、4272mV；fastboot无法提供SOC和温度。单次启动已验证RAM-only镜像，确认`ram-only=1`和`result=idle`后，只执行一次75秒上限的轻量预检，未启GPU／射频／LED，也未上传系统镜像。

蓝牙读出GPIO45–48后，在完成标志之前panic：`Attempting to remove permanent VM map entry`。回溯由实际内核符号确认 `_bt_fajita_init+0x224` → `kmem_free_guard` → `vm_map_delete`。XNU `arm/io_map.c` 中普通 `ml_io_map()` 使用永久 `io_submap`，而 `ml_io_unmap()` 从 `kernel_map` 释放；不能把二者配对。蓝牙及滑块同类映射改为 `ml_io_map_unmappable(..., VM_WIMG_IO)`，没有删除清理或放宽平台保护。主机测试补上两种映射语义，并用旧API变异代码确认两项测试确实会失败。

该轮返回loader，但**不是正常完成75秒测试**：未到hello，未启动滑块／闪光模块，未获得电池／温度样本。蓝牙引脚均为function0，而非qup6；这只是继承状态，不是控制器已就绪。没有重跑。手机会话已消耗，任何下一轮都需重新物理冷启动确认。原始日志、结果JSON、参数与稳定文件哈希记录在`work/peripherals-phone-20261111/`；稳定内核/.config/root/system哈希未变。

映射修正版已重新编译链接，独立产物`work/peripherals-20261111-r2/hakios-kernel-peripherals`，SHA256 `5841368c0f07851056bc37825cd89aa867f7602840fd7c23dc6ee09ee669b81e`。蓝牙35+33平台/10018协议断言、滑块56场景及两个旧API负向回归通过；QEMU默认关闭/错机型/错误模式三轮通过。原始构建仍只有既有kext符号集失败。该r2内核随后已执行第二轮真机验证：蓝牙清理通过，滑块暴露另一处页边界错误，见本文最新结果。

以下保留首次代码集成及其产物记录；这些旧产物不能替代映射修正版。

## 实现范围

| 功能 | 已实现 | 尚未实现／验证 |
|---|---|---|
| 蓝牙 | WCN3990 GPIO45–48 只读快照；有总超时和次数上限的 H4/QCA 编解码、TLV 检查；阻止误入 Redwood 驱动 | GENI 时钟／电源与共享 LDO 所有权、固件下载、IBS、运行期 HCI、Darwin 控制器桥、扫描／配对／音频 |
| 三段滑块 | 三 GPIO 只读采样、双扫描、三样本／40ms 去抖；独立绝对状态事件；sysctl 与用户态通知；退出停止 | 真机继承引脚配置与物理档位对应关系、原生静音横幅／响铃／仅振动策略 |
| 手电 | PMI8998 三通道布局中的通道0；只读预检；显式授权后的低电流限时控制；白名单、逐写读回、健康检查、故障关闭 | 实际发光／电流／故障保护、控制中心、第二路LED／色温混合、生产安全验收 |
| 相机闪光 | 独立权限检查与明确拒绝 | 高电流闪光、BOB 电源预算／降额、曝光同步；授权后仍返回 ENOTSUP |

具体硬件证据及限制：

- [蓝牙](fajita-bluetooth-bringup.md)
- [三段滑块](fajita-slider-bringup.md)
- [手电／闪光](fajita-torch-bringup.md)

**更正旧计划：** GPIO24 在 SOUTH tile，CTL=`0x03d18000`，不是 NORTH。两个 Nura DT 的蓝牙 NVM 路径不同，不能静默替换；补丁文件后缀应由控制器 ROM 版本决定。`0xd300` 是闪光模块基址，不是使能寄存器。

## 配置与集成

设备仓新增独立片段：`fajita-bluetooth.config`、`fajita-slider.config`、`fajita-torch.config`。蓝牙／手电片段默认只读；滑块片段默认只读轮询60秒。共享配置表、设备状态、参数目录和驱动文档已更新。

- `BT_FAJITA` 独立 STARTUP；未获 `bt=1` 授权不读寄存器。没有原生蓝牙可用性注册。
- `SLIDER_FAJITA` 从输入队列 hub 启动；公共头和用户态头共享 type6 状态记录，不复用音量键。默认未编译时有空桩；正常退出排空回调，panic 路径只做原子禁止。
- `inject.c` 单独处理三档状态，读取启动快照并过滤旧事件，发布 `com.hakios.slider.position`。**这不是系统响铃策略 API。** 动态库已独立编译，但未装入现有 RAM root 镜像。
- `TORCH_PMI8998` 依赖 TORCH/BATTERY/THERMAL，PMIC 写权限已登记 `tools/provenance.allow`。公共入口不会误用 PM8350C 地址。
- 工具新增独立 slider 状态字段；修正文档生成器的 Windows/WSL 路径分隔符差异，两个平台检查一致。

这些片段及产物中的 `args.txt` **不是已经批准的上机命令**。没有修改现有 RAM-only loader 的参数白名单，也没有生成或安装新的 root/system 镜像。

## 验证结果

### 主机

11组测试／检查最终全部退出0，日志与测试源码哈希在项目根目录旁 `work/peripherals-20261111/host-tests/`：

- 蓝牙：35 + 33 平台断言，10,018 协议断言；实际 C、ASan/UBSan。
- 滑块：56 实际 C 场景，ASan/UBSan；用户态通知编译测试覆盖三档、非法输入、去重、失败重试及头文件一致性。
- 手电：1,448 场景，ASan/UBSan，覆盖全部电流档位、写入／读回失败、故障、期限／重启门控及退出。
- 独立片段、默认关闭、依赖拒绝、输入／退出连接、boot-args、设备工具、驱动表与生成文档检查通过。

### 全仓检查例外（未宣称全绿）

- `provenance-check.py` 退出1：`tools/mkdatavol.py:7`、`tools/sparse-split.py:8` 的已有 `fastboot flash` 示例未被允许。已用 `git diff --exit-code HEAD -- <这两个文件>` 确认二者未修改；没有执行示例、扩大白名单或顺手修改无关脚本。
- 来源检查仅扫描主仓 tracked 文件，设备仓的显式 PMIC 许可记录因此仍提示“不匹配 tracked 文件”。该工具不等于对新增设备后端进行了电气安全认证。
- 全仓 `git diff --check` 报生成的 `configs/symbols.tsv` 空末列制表符为尾部空白（包括本轮新增参数行）；保留生成器定义的七列格式，没有手改生成文件。排除这一生成 TSV 后的全仓格式检查退出0。
- 原始输出及退出码保存于产物目录的 `repository-checks.json` 和对应日志。上述例外与11组专项测试的结果分别记录。

### 目标构建

冻结脚本在 WSL `~/hakios-peripherals.YWyxIR` 构建：

1. 启用三项后端的独立内核：21个驱动编入，重新编译／链接通过。
2. 原默认配置内核：17个驱动编入，重新链接通过，验证滑块空桩及关闭组合。
3. 含用户态状态桥的 arm64 `libhakios.dylib`：交叉编译／链接通过。

**完整构建命令并非零错误：** 两次 `xnu-build.sh` 原始退出码均为2，保留既有 `check_all_exports`、`IOKit.symbolset`、`Libkern.symbolset`、`Private.symbolset` 检查失败。项目 `make-kernel.sh --judge` 确认只有这些符号集检查失败，且新内核链接产物时间晚于构建开始；没有忽略新增编译／链接错误。完整日志随产物保存。

首轮脚本尾部错误已用冻结脚本重跑解决；QEMU 校验脚本括号错误已修正并重跑；文档跨平台分隔符差异已修正并双平台复检。最终报告不使用这些失败轮次代替成功证据。

### QEMU

最终内核三轮轻量 `hello` 验证通过：

- 未传外设参数：无三项驱动启动日志。
- `bt=1 slider=1 torch=3`：三项均拒绝错误机型，未进入硬件访问路径。
- `bt=2 slider=2 torch=4`：不支持的模式不进入硬件路径。

三轮均看到 `Hello from user space on Darwin!` 并返回 loader。`hello` 退出导致的 `initproc failed to start` panic 是此轻量负载的预期结果，**不能描述为完整 Darwin 无 panic，也不是蓝牙／GPIO／LED 硬件测试**。

## 产物与完整性

本地导出：`work/peripherals-20261111/`（位于主仓旁）。

| 文件 | SHA-256 |
|---|---|
| `hakios-kernel-peripherals` | `c79e60b37b9b16254a2a2816406fc47eea3b27aa666316e93cef4318fe16210d` |
| `hakios-kernel-baseline` | `3412ae78d726bdc429ff3e92aeb2a7fa87b8904f4c9a78488797a7c0ec86f1b3` |
| `libhakios.dylib` | `b1bfa3993199946b9fad13970b2c038025b76a781b7c0cf1ab81d07d158c1a7e` |

同目录有 `source/` 构建输入快照、`integration-tools/`、独立配置、构建日志、三轮 QEMU 日志、`host-tests/` 和哈希清单。打包前逐文件确认全部冻结构建输入与当前工作树相同。WSL 稳定 `hakios-kernel`、`.config`、`root.apfs`、`system.apfs` 的构建前后哈希一致；未替换现有稳定镜像。

## 验收阻塞与安全边界

- 蓝牙和原生静音策略尚有实质性软件缺口，不能仅通过一轮上机把它们宣称完成。
- 手电仅为低电流 bring-up：100mA 上限、2秒软件期限、2秒休息、归零后重新授权。软件期限不保证 CPU 卡死时自动熄灭，遥测接口尚无新鲜度时间戳，不能无人值守或视为量产保护。
- 高电流相机闪光保持禁用；不依据 DT 的1.5A上限直接试灯。
- 物理验证仍须用户逐次确认冷启动、可操作手机，并遵守 RAM-first、禁写分区、低电量／高温停止及有限时长要求。每轮均单独获得新的确认；前两轮panic返回，第三轮只读会话及后续受控滑块会话正常定时返回。最新会话已使用，不可复用。
