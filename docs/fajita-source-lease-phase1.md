# Fajita Phase 1：Source Surface Lease

2026-11-10。仅处理源surface的发布、持有、准确fence和生产者复用；不进入DPU双scanout。不改DPU/TE/autorefresh、目标framebuffer地址/stride、shader或GPU recovery。

## 实验范围与限制

开关 `fb_source_lease=1` 同时启用内核协议和独立CA插件的真实提交屏障；默认关闭。必须配套使用本轮内核和小root镜像，不能只开内核开关却沿用旧的deferred发布行为。

支持当前已观测到的native Metal、kernel-owned IOSurface输出路径：

- 相同物理4K页集合的完整别名共用backing状态；不同对象/SID不能绕过。
- 部分重叠且涉及kernel-owned backing、或userptr与kernel backing混合别名明确拒绝。普通external/external重叠可继续作为输入使用，但不能取得显示读取lease。
- wrapped/client-owned surface及曾经走CPU写锁的surface不被当成GPU-only源。对已纳管的源，CPU写锁返回unsupported；CA的IOSurface replaceRegion也检查这条路径。既有shadow copy-back本来就检查IOSurfaceLock结果。
- **这是合作式所有权协议，不是VM安全沙箱。现存原始可写映射上的任意越权store没有被全局write-protect。不能宣称任意CPU生产者均已受保护。**
- 当前插件对尚未满足的CPU事件依赖、同一deferred队列里的重入commit明确报错，而非等待可能由后续commit才会触发的事件造成死锁。这些路径需要pending-generation token等进一步支持；若实机触发，兼容性验收失败，不能忽略日志后称修复完成。

## 为什么同时修生产者发布

旧 `hakios_metal_cb_commit()` 在deferred模式下只是把真正commit排队便返回，CA随即交付scheduled通知，waitUntilScheduled也不等实际提交。旧时间线在多数同对象enqueue区间里观察到一次后到的WRITE，但仅凭这一点无法断言它是下一帧还是该swap自己的迟到提交。

实验插件使用 `hakios_metal_cb_commit_scheduled()`：等待该CB的CPU编码/commit任务真正返回、内核submission fence已经建立（或明确失败），再发布scheduled；**不等GPU完成，不做global idle**。完成回调在scheduled回调之后才开放，防止同步失败回调提前释放C handle或在deferrer工作未退场时死锁。旧API和关闭开关的行为保留。

## 本阶段修改文件

- `drivers/gpu/hakios.gpu.cpp`：backing注册表、lease取得/等待/验证/释放、producer阻塞与BO serial重查、诊断。
- `xnu/files/iokit/Kernel/MiniIOSurface.h`、`MiniIOSurface.cpp`：lease接口与GPU-owned源的CPU写协议门控。
- `xnu/files/iokit/Kernel/MiniIOMobileFramebuffer.cpp`：队列lease所有权移动、正常复制/settle/丢帧清理。
- `xnu/files/bsd/sys/hakios.surface_lease.h`：可直接测试的状态机与物理页集合操作。
- `xnu/files/bsd/sys/hakios.display_trace.h`、`drivers/core/hakios.stubs.cpp`：事件扩展与未编译GPU时的桩。
- `hakios-metal/src/c_api.cpp`、`include/hakios-metal/hakios_metal.h`：真实提交屏障与回调gate。
- `userland/src/HakiosMetalCA.m`：实验scheduled语义、事件循环等待拒绝、CPU replaceRegion检查。
- `hakios-metal/tests/submission_barrier.cpp`、`submission-barrier.sh`、`c_api_test.cpp`：提交/完成时序测试。
- `tools/source-lease-test.py`、`source-lease-audit.py`、`source-lease-root.py`、`display-timeline.py`：压力测试、审计与独立镜像打包。
- `configs/boot-args.lst`、`configs/symbols.tsv`、`docs/boot-args.md`：实验开关目录；`FAJITA-PLAN.md`和本文件记录进展。

工作树中其他A630/驱动改动来自此前阶段，不表示本阶段又改了Shader或Recovery。

## 生命周期图

```text
Producer / GPU submission                 Display consumer
─────────────────────────                 ────────────────
检查被命名BO的backing readers
  readers > 0 ──等待CV（释放GPU锁）──┐
  readers = 0                      │
  在GPU锁下维护cache、提交          │
  发布 (backing ID, gen, fence,     │
        write fault epoch)         │
  返回真实 scheduled               │
                 │                 │
                 └── SwapEnd ──────┼── Acquire（同一GPU锁下原子绑定）
                                   │     retain surface + storage
                                   │     readers++，冻结ticket
                                   │           │
已有GPU工作继续执行 ────────────────┼── Wait exact write fence
                                   │     等待时释放GPU锁
                                   │           │
                                   │     检查object/gen/backing/epoch
                                   │     invalidate源CPU旧缓存
                                   │     [仅压力开关：延迟Copy]
                                   │           │
                                   │     CPU Copy（不持GPU全局锁）
                                   │           │
                                   │     再次验证generation/identity
                                   │           │
                                   └──── Release readers--
                                         释放引用、唤醒生产者
下一代写入才可获准
```

真实GPU写入可以在读取lease等待其既有fence期间完成；禁止的是后续generation的重新提交/复用。已完成write fence较早、但其他不相关GPU工作仍在运行时，可以开始CPU Copy，不等待最后一个全局fence。

## 内核实现

- backing注册表记录不可复用的64位identity、物理页集合、保留的IOMemoryDescriptor、引用计数、generation、write fence、write fault epoch和reader数。
- GPU提交、读取lease取得/验证/释放使用同一短时GPU状态锁串行化；producer在任何cache维护或ring写入之前检查reader数。
- 当前保守地阻塞被lease覆盖backing的所有BO引用，包括READ，因为现有submit会维护共享缓存；不阻塞完全无关的backing，不增加GPU idle命令。
- producer睡眠后重新查找所有BO并核对64位handle serial，防止关闭/复用同一handle后的ABA。超时/中断在公共清理路径释放临时数组，不提交命令。
- enqueue取得lease，presenter移动其所有权并清空队列slot；等待正确fence、beat等待、所有helper复制和源录制期间均持有lease。成功、等待失败、验证失败、settle跳过等路径都释放。
- settle另取新lease，并再次核对原shownDrawn，堵住旧“检查后又被重用”的窗口。
- 未完成/无fence/错误epoch不会按旧策略“仍显示”：本轮丢弃该swap，保留旧画面。
- reset可能人为推进completion word，故write generation在提交时保存fault epoch；不能在reset之后把旧generation当作新完成证明。没有改变recovery操作本身。
- 等待确切fence后，对独占kernel-owned源的CPU映射做invalidate-only，不把陈旧CPU像素clean回GPU结果；不对目标framebuffer改cache策略。

## 诊断

沿用独立RAM时间线，增加：

- LEASE_ACQUIRE / LEASE_READY / LEASE_RELEASE / LEASE_INVALID
- LEASE_WRITE_SUBMIT（软件提交观察，不是精确物理写入起点）
- REUSE_BLOCKED / REUSE_ALLOWED
- COPY_BEGIN/END增加LEASED_COPY标志，直接携带lease ID、backing ID、绑定与实际generation/fence。

lease事件的source_va字段表示backing ID、destination_va表示lease ID；leased-copy中source_va表示lease ID、destination_va表示backing ID。它们不是裸地址。记录格式大小仍是128字节，旧loader传输不需要改动，新解码器识别类型。

`sourcelease:`每五秒报告累计acquired/released/active/invalid/failed/blocked/allowed/timeouts/aborted/alias_refused/backings。报告时仍有排队或正在复制的lease是正常的；应检查 `acquired-released == active` 且数量有界，不把一个非零瞬时active值自动当泄漏。

```sh
python -I tools/display-timeline.py logs/RUN.bin --out logs/RUN-decoded
python -I tools/source-lease-audit.py logs/RUN-decoded --out logs/RUN-lease-audit.json
```

审计检查：复制必须处于READY且未释放的lease内、准确fence完成、对象/代际/backing/fault epoch相符；reader存在时不能有新WRITE_SUBMIT。窗口边缘会明确标出部分生命周期。无transport完整性或无有效copy，不会给出source契约成立的结果；也不会据此宣布DPU问题已解决。

## 本地测试

- `tools/source-lease-test.py`：直接抽取生产backing注册表，模拟IOMemoryDescriptor；测试精确/部分/外部别名、反向导入顺序、retains及重新分配的新identity。
- 同一生产状态机配异步GPU模拟器：5000次读取/释放，GPU写入同时快速连续提交，CPU copy前人为延迟；代际/测试像素错误0。最近一轮556次producer阻塞，1917次无关提交在lease期间进入；不是全局idle。ASan/UBSan无错误，元数据分配归零。
- 回归覆盖fence wrap、无fence拒绝、fault epoch改变、旧reset代际拒绝、无效generation后的释放。
- `hakios-metal/tests/submission-barrier.sh`：真实C API +可控FakeGpu，强制GPU fence不完成但CPU提交屏障可返回；正常/deferred/拒绝提交/同步完成回调/回调自释放通过。ASan/UBSan下3项通过。
- C API回归16项0失败；不带Mesa的主机配置明确跳过AIR/实际shader相关分支，不能称为实机shader验证。
- `tools/source-lease-audit.py --self-test`：8项通过；原时间线12项测试仍通过。

这些是主机测试，不是物理设备验收。完整IOKit/内核调度和CA事件路径仍需独立上机。

## 独立镜像与回滚

**本地清理（2026-11-15）：** 用户授权释放磁盘空间后，Windows工作区的 `userland/root-sourcelease-20261110-r1.apfs` 至 `r4.apfs` 均已删除；原始测试日志和哈希记录保留，不能再直接使用下述历史root路径启动。`logs/103656-sourcelease/`、`logs/111121-sourcelease/` 的衍生CSV也已清理，但原始BIN、报告、摘要和生成工具保留；查看CSV须重新生成。重做实验须重新构建并核对产物；`root-metalca.apfs` / `system-metalca.apfs` 回退基线未删。删除清单：`work/test-image-cleanup-20261115/manifest.json` 及 `work/priority-cleanup-20261115/manifest.json`（相对工作区）。

- `work/build-display-timeline.sh`按显式新输出名构建实验内核，不替换`hakios-kernel`。
- `work/build-sourcelease-root.sh`从既有Metal archive提取对象，仅重编c_api调度桥接；render/compiler/compute等原对象SHA256不变。
- `tools/source-lease-root.py`从固定SHA256的root-metalca.apfs读取树，在新工作目录重建，只替换`/lib/HakiosMetal.bundle/HakiosMetal`。全部492个逻辑条目逐项校验，仅该文件变动；稳定system-metalca.apfs不变。
- 最终测试文件名/哈希和上机结果以FAJITA-PLAN.md为准。r1–r3为中间构建，不自动启动。
- 回滚：停止当前RAM会话并物理冷重启；选择原`hakios-kernel`或`hakios-kernel-recover`与`root-metalca.apfs`/`system-metalca.apfs`。没有刷写分区，无需恢复手机分区。也可用同实验版本的`fb_source_lease=0`作关闭对照，但首选已核验稳定镜像。

## 已完成的短压力实测

`logs/103656-run.log`及`logs/103656-sourcelease/`：240秒正常返回，hold=10ms。107003条事件完整，10731段CPU复制全部通过lease/fence/object/generation/backing/epoch审计；1938次producer阻塞与获准复用，0契约违规。内核invalid/failed/timeout/abort/alias拒绝均0；所有报告acquired-released=active，active≤2、backings 2–4，无持续增长。1个窗口前的lease和1个窗口末端的排队lease明确标边界，不是漏释放结论。

真实例子lease557/backing4：fence758/gen277完成后复制；copy期间复用被阻塞；释放后才允许gen278/fence760。producer屏障标记在早期live日志确认，最高65.5℃、SOC100%，未见panic/GPU Hang。具体时间线见该目录evidence.md。

无延迟长轮 `logs/111121-run.log` 已完成420秒运行：180407条记录完整，15765段copy全部通过source契约审计，0违规，85次阻塞/获准，末端open lease/copy均0；最高63.9℃、SOC100%，未见panic/GPU Hang。DPU配置/地址/stride未变。

用户随后明确确认只滑动了一段时间，报告大黑带、明显斜切和卡顿未见、滑动流畅，但设置页竖向滚动时偶发小块撕裂。没有本轮物理录像；日志的明显活动约一分钟，单个60FPS统计窗口不代表持续近60FPS。**连续300秒、完整视觉/性能验收未完成**，也没有把残余撕裂直接归因DPU。具体见 `logs/111121-sourcelease/evidence.md`。

## 实机顺序

1. 用户确认冷启动、电量≥20%、正常温度；校验独立内核/root哈希及RAM-only loader能力。
2. 短压力轮：`fb_source_lease=1 fb_lease_hold_ms=10`，快速提交/滑动，记录阻塞与释放、generation/fence/backing不变量；人为延迟下FPS不是性能验收。
3. 只有短轮无契约错误/死锁/异常引用增长且producer屏障确实启用，才做另一轮：`fb_lease_hold_ms=0`，连续滑动300秒，录像记录黑带/斜切与异常次数。
4. 任一unsupported事件依赖、CPU写拒绝、alias拒绝或错误计数都要解释，不得忽略后宣布兼容性通过。
5. 本轮不操作TE bit20、autorefresh、CTL或DPU scanout地址；残余扫描竞争留给后续阶段。
