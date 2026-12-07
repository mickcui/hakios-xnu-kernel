# Fajita Phase 2：目标复制与残余小块撕裂

状态：目标复制观测与A/B路径的实现、本地验证及独立内核构建已完成。A01已上机，内核返回但loader拒绝导出有效冻结时间线，因此尚无有效A/B对照；B未运行。Source Lease协议不改，T2.1的逐帧Frame Done归属仍有下述缺口；不将本地完成视为T2.1/T2.2实机验收完成，T2.3尚未进入。

## 已核实的前提

- Phase 1两轮合计26496段helper复制通过source lease审计，主要黑带/斜切/卡顿在用户已操作区间内未再看到。
- 残余是设置页竖向滚动偶发小块撕裂，尚无定位视频或精确计数。
- 上次420秒会话并未连续操作300秒，不能当五分钟验收。
- 当前驱动只读取layer的source/destination矩形；没有独立CoreAnimation Damage Rect解析路径。因此不能先把残余归因为“现有damage实现错误”。

## 单变量A/B

`fb_target_copy=0`保留原直接写入路径。

两个实验模式共用完全相同的流程：

```text
Native Metal → 已验证Source Lease → 原缩放/裁剪/合成代码
                                       ↓
                               CPU-only暂存画面
                                       ↓
                         与上一软件画面逐像素精确比较
                                       ↓
                  A: 全帧目标写入 / B: 包围damage矩形目标写入
                                       ↓
                            相同的全帧history更新
```

- A：`fb_target_copy=1`，每次把全部活动面板像素写入现有目标。
- B：`fb_target_copy=2`，在**合成后的面板像素坐标**里找所有变化像素的包围矩形；仅写该矩形，完全不变则跳过目标写入。
- A也执行相同的差分扫描和history更新，以减少额外变量。两者只在最终目标写范围上不同。
- 暂存区与history各约10.1MB，普通CPU内存，**不提供给DPU、不写SSPP地址，不是第二块scanout**。
- B的damage来自实际输出像素，不是猜测私有swap ABI字段。源层的裁剪/缩放不因damage而重新计算，因此不会把局部ROI原点误当完整图层原点。
- 初帧或已知外部写入导致history不可信时强制全帧；外部写入会标记A/B证据受污染，不能当正常对照。
- 与Phase 1原直接路径相比，两组都增加了CPU暂存和单一最终目标写入步骤；若A/B都改善，不能把改善单独归因于damage。

## T2.1 目标时间线

保持HDTRACE1的128字节记录，扩展TARGET事件：

- TARGET_BEGIN / END / SKIP / INVALID。
- TARGET_LAYER：原始输入几何和实际应用的规范化源矩形、逻辑目标矩形、面板裁剪矩形，含source stride、目标stride、source尺寸及filter/unscaled标志。
- TARGET_EXTERNAL_BEGIN / END：已知原始show入口的直接目标写入，标记history失效。

目标记录含：present ID、CPU写代际、swap ID、目标PA、起始offset、span、实际copied bytes、x0/y0/x1/y1、stride、每行字节和行数、策略及原因。

**span包含每行之间的未写间隙；实际写入是逐行的区间集合，不是整个span连续覆盖。** CPU暂存复制有STAGING标志，原分析器不再把它与DSI busy相关联；目标分析器只使用实际TARGET写入事件。

CPU End仅表示写入循环返回，不证明写合并缓冲排空或DPU可见。DSI MDP busy仍为采样线索，不能证明正在读取哪一行。

### Frame Done归属边界

本轮保持autorefresh开启，不清IRQ、不接管kickoff。锁存PP_DONE不能配对到某个软件present ID；一次传输还可能横跨CPU多代写入。因此所有目标写入的`frame_done_us`明确为空、transfer_owner为unknown。

**本轮不能提供可归属到具体软件帧的可靠Frame Done事件。** 不把DSI busy下降沿包装为Frame Done；若后续需要它，属于T2.3的提交/中断所有权设计，而不是本轮只读状态分析可完成的事项。

## T2.2 范围与几何校验

- 新公共helper在64位中计算stride、offset、span和字节范围；空矩形不写，越界或重叠scratch指针拒绝。
- 差分比较实际像素，不用哈希或稀疏采样作相等证明；仅比较活动像素，行padding保持不动。
- 对规范化源矩形增加64位边界计算，避免极值非法参数的有符号加法溢出。这是输入边界加固，**不是已确认的小块撕裂根因**。
- 实际drawRows代码在主机上与独立逐通道采样参考比较，覆盖最近邻、双线性、源子矩形、负目标原点、屏幕裁剪、padding stride和三个helper分区的不同完成顺序。
- runtime分析核对输入规范化与应用结果、投影/裁剪、stride、target begin/end范围一致性及越界。

## 本地测试与构建

- `tools/target-copy-test.py`（ASan/UBSan）：5000组全帧/局部复制等价及边界测试；3000组抽样几何中2248组可见区域实际drawRows对照通过，752组完全裁掉/屏幕外。guards完整。
- `tools/target-copy-analyze.py --self-test`：9项，包括stride间隙、越界、负坐标投影、全帧策略约束、缺少硬件样本不冒充idle、busy不冒充Frame Done。
- `tools/display-timeline.py --self-test`：14项，含目标记录ABI和staging不得计为scanout写入。
- 原Source Lease审计8项通过。协议源码及Phase 1 r4镜像由 `work/phase2-source-baseline.sha256` 固定，均校验不变。
- 编译链接成功；原始make仍有已知symbol-set检查失败，由项目judge区分，不称原始make零错误。
- 稳定内核/root/system/loader不覆盖。A/B使用同一个新实验内核、同一r4 root和同一system，只改`fb_target_copy`。
- 独立内核：`hakios-kernel-targetcopy-20261110-r3`；SHA256：`91761a1592e8df10c63e16238ad8f6aff84e672bc4149196e8b1003d2fc66f3c`。构建日志：WSL `~/hakios-timeline-backup.FTPYMoSg/build.log`。
- 2026-11-10收尾复验：目标分析9项、时间线解码14项、Source Lease审计8项全部通过；`work/phase2-source-baseline.sha256`与`work/display-diag-stable-20261109.sha256`全部匹配，r3内核哈希匹配。`git diff --check`通过，仅有既存CRLF转LF提示。
- A01实测（2026-11-10）：用户确认本轮物理冷启动、电量≥20%、温度正常，明确无法录像。唯一一次RAM-only run后，`logs/141631-run.log`已保存，result为`returned 1441823 0`；时间线导出失败，loader原始错误为`no valid frozen display trace`。缺少二进制证据，不能判定A通过或转入B。具体原因尚未定位；没有放宽loader校验或重跑内核。文本计数、安全指标和限制见父目录 `work/phase2-A01-evidence.md`。任何下一轮仍需新的物理冷启动确认。

## 分析输出

```sh
python -I tools/display-timeline.py logs/RUN.bin --out logs/RUN-decoded
python -I tools/source-lease-audit.py logs/RUN-decoded --out logs/RUN-lease.json
python -I tools/target-copy-analyze.py logs/RUN-decoded --policy 1 --out logs/RUN-target
# B改成 --policy 2；有独立场景标记时可选 --start/--end，单位为trace开始后的秒
```

- `target-writes.csv`：实际目标写范围、耗时、区间内硬件样本和busy线索。
- `fps-windows.csv`：每5秒的软件present计数（包括B的不变跳过，不把它当作实际目标写入次数）。
- `target-summary.json`：范围/几何验证、目标字节数、P95/P99写耗时及软件帧间隔、无样本区间、未应用几何示例、所有限定。
- 默认整体FPS/P95/P99包含静态阶段，不能直接当持续手势性能。场景窗口需由操作记录/录像确认，不能按结果挑选好看的区间。

## 实机计划与判停

首次A/B各自单次RAM-only引导，并逐轮由用户确认冷启动。两轮保持Native Metal、Source Lease、相同分辨率/filter/线程数/刷新节拍，**明确`gpu_recover=0`**；不写TE/autorefresh/CTL/SSPP寄存器。

每轮记录静止桌面、水平翻页、设置竖滚；随后在已核对方案上覆盖Home动画和应用打开/返回，要求实际连续操作五分钟并保留物理视频。若用户只操作片段，不以会话时长冒充验收。

验收须同时满足：transport完整、Lease零违规、目标范围/几何无错误、无GPU Hang/Kernel Panic、温度安全；再结合视频统计小块次数/位置/形状和持续FPS/P95/P99。电量<20%或温度>95℃停止，未知DPU状态不写寄存器修正。

## T2.3门控

只有T2.1/T2.2数据齐全后再研究真实第二scanout的DMA地址位宽/映射、地址切换、command-mode合法边界、停autorefresh/显式kickoff、fresh Frame Done及旧buffer释放。当前没有实现或尝试这些操作。

## 回滚

物理冷重启，使用Phase 1 r4内核与r4 root，或更早的稳定内核/root；system和RAM-only loader不变。新内核的`fb_target_copy=0`也可关闭CPU暂存实验，但优先选已验证的r4二进制。未写任何手机分区，不需要恢复分区。
