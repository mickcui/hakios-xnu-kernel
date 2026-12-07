# fajita Wi-Fi 收尾与验收

## 持久化 r7

2026-12-06，用户确认 Wi-Fi 可打开、能看到信号，点选标为 WPA 的网络后立即提示失败。尚无这次点击对应的关联请求、结果码或 AP 的安全套件记录。

r7 内核可检出拒绝非 CCMP 组播密码套件、WPA3-only/企业认证和强制管理帧保护的诊断文本。[station_join 与 protection](../wifi/lx/src/lx_80211.c)要求 WPA2-Personal PSK、单播和组播 CCMP，且不强制 PMF。纯 WPA1/TKIP 在此能力范围外；界面只写 WPA 时，实际协商参数【待核】。当前 [Apple80211 能力上报](../drivers/wifi/hakios.apple80211.c)还包含 TKIP/MIC 位，上层接受选网后，底层仍可能拒绝组播 TKIP。

对照可用独立的 WPA2-Personal、AES/CCMP、PMF 可选测试热点，不改原网络。若仍立即失败，采集同次点选的 wifid 错误、Apple80211 请求 20/结果 21、station 安全套件拒绝原因或四次握手阶段，确认关联成功后再检查 DHCP。记录不含网络名、地址和密钥。持久化版设置页入网仍待验收。

## 只读 loader 历史轮次

**最新实测（2026-11-10，16:28）**：r2只读loader与配套内核完成单次240秒运行并返回。预设AP未找到；36个状态样本中前8个未连接FAIL、随后28个关联/主路由/DNS配置PASS。截图确认Settings网络列表及桌面Wi-Fi图标，但未拍到连接后的Settings勾选；POWERSAVE查询仍EINVAL、退出有GPU SMMU恢复告警。未作30分钟、吞吐或本轮HTTPS验收，仍为partial。完整证据在`work/wifi-readonly-20261110-r2/short-evidence.md`。

**后续更新（2026-11-10）**：用户已明确授权制作Wi-Fi专用只读loader。审查、SMEM/GLINK边界补强、独立loader和配套内核构建及本地测试已完成，最终产物为 `work/wifi-readonly-20261110-r2/`，见 `docs/fajita-wifi-readonly-loader.md`。本次未操作手机；下述首次拒绝记录作为历史保留，不能继续使用旧显示loader重试，也不能沿用旧内核代替新配套内核。

状态：2026-11-10，**首次上机受阻，内核未启动**。代码、本地回归与独立构建已准备，但现有显示诊断RAM-only loader拒绝Wi-Fi/基带/UFS参数；未放宽门控，不能计为Wi-Fi真机通过。

首轮记录：`logs/152720-run.log`、项目根目录 `work/wifi-closeout-20261110/short-evidence.md`。用户确认冷启动/电量/温度后，完成一次RAM-only boot、system上传及单次run；loader返回`not-started 0 0`，原文为`kernel request REFUSED: storage/root/remoteproc arguments or ambiguous whitespace`。哈希校验通过，但准备时漏查了策略兼容性。没有换用普通可写loader或重跑。xl已修复not-started误报shell成功的问题，5项生产函数mock回归通过。

阻塞原因：`xnuloader/ramonly.h`仅允许ufs=0，拒绝其他ufs前缀及mi8rp/wifi/rmtfs/modem前缀，甚至ufs_write=0。必须另行明确Wi-Fi只读测试的授权范围和完整写入边界，不能绕过当前保护。**不是 Wi-Fi 全功能完成声明。**

## 已有真机基线

`FAJITA-PLAN.md` 的 2026-11-08 19:06 记录：`wifi_station=1` 下 WPA2 关联、DHCP、系统 DNS、NSURLSession HTTPS 已通过。旧 `device.conf` 把这部分仍写为待测，现已更正；UI 和长时稳定性仍为 partial。

旧日志还记录 `SCAN_REQ` 3/3 接受、`SCAN_RESULT` 20 次请求返回 17 个结果（末尾 EIO 是枚举结束），并有 Preferences 的 scan-results 事件。因此不能把“Settings 扫描未实现”或“所有拒绝的 IOCTL 都必须假装成功”当作根因。

当前 `wifi/lx/src/lx_80211.c` 的实际 station_join 只接受 WPA2-PSK，CCMP 由 protection() 校验。不要将内部 OPEN 枚举误读为开放网络已经实现。WPA3、企业认证、漫游、省电和 40 MHz 以上带宽不在本次已验证能力内。

## 本轮修改

- Apple80211 的驱动/硬件描述不再把所有设备都冒认为 ath11k/WCN6750，使用共享 station 描述。
- `GET POWERSAVE` 按公开布局返回 version=1、disabled=0，检查最小缓冲区和空指针。实际 station 没有启用省电，能力位也不再宣称支持省电。未实现开启省电，不把此项标为功耗优化。
- 扫描请求拒绝超长 SSID、超过 ABI 容量的信道/名称数；返回网络信息前验证 BSS 的 SSID/IE 长度，防止越界。合法的原有扫描/关联路径不变。
- SMMU context FSR 用 `0xc00001fe` 故障位掩码分类；`0x400` 不再打印成 FAULT 或把 FAR 当作有效故障地址。原始 FSR 状态仍保留，真实故障不屏蔽。不写 SMMU 寄存器、不改映射。
- 新增 `wifi_check`：读取 en0 的关联、电源、SSID 长度、RSSI、认证类型及系统 IPv4 主接口/DNS；不打印 SSID 内容、BSSID、密码或 URL。检测失败退出非零。
- 未经独立契约核实的 RATE、PHY_MODE、MCS、RSSI_BOUNDS、SET383 等仍明确拒绝，不填造速率、噪声或信号边界。公开 macOS 头文件不能代替 iOS 16.5 私有接口的端到端验证。

ABI 参考（仅用于有明确布局的字段，不据此推断未知接口）：
- https://raw.githubusercontent.com/OpenIntelWireless/itlwm/master/include/Airport/apple80211_ioctl.h
- https://raw.githubusercontent.com/OpenIntelWireless/itlwm/master/include/Airport/apple80211_var.h

## 本地验证

- `python3 -I tools/wifi-interface-test.py`：编译实际 Apple80211 C 文件及实际 SMMU observer，模拟内核和 station/MMIO；ASan+UBSan 下 33+14 项通过。覆盖关联前 ENXIO、关联后状态、扫描边界、空指针、分配失败、错误密码结果事件、未知 IOCTL 拒绝及真实/非故障 FSR 分类。不是硬件或并发测试。
- `drivers-check.py`：49 文件通过。
- `boot-args.py --check`：364 参数目录一致。
- `wifi_check.m`：iOS 16.5 SDK、arm64、ARC、`-Wall -Werror` 编译/链接通过；系统私有 DynamicStore 声明沿用现有 net_test 的方式。
- 内核：重新链接成功；原始 make exit=2，仅已有 kext symbol-set 检查失败，`make-kernel.sh --judge` 通过。没有把旧内核当作本轮产物。
- 新 RAM root：491 个条目逐条比较，只新增 `/bin/wifi_check`、替换 `/etc/rc.jobs`，基线 root 哈希不变。
- QEMU 完整 Darwin 无无线电负向运行：新内核及新 RAM root 启动，wifi_check 连续报告 ENXIO/FAIL，没有虚报已连接；宿主退出 0，未检出 kernel panic。日志为构建目录的 qemu-smoke.log。使用 WSL system.apfs（bf2d68c1…），不是设备侧 648b5967… 镜像；该轮在有界会话结束时中断 1800 秒任务，不计长时验收，不替代真机 Wi-Fi 测试。

## 独立产物

Windows：项目根目录 `work/wifi-closeout-20261110/`。

| 文件 | SHA-256 |
|---|---|
| `hakios-kernel-wifi-closeout` | `0dd34b1861b2ab381f184e9d2e2d693760a9dcd1ce998817022914e3359fa11f` |
| `wifi_check` | `beceb8cf4611f36a6b7d3f19e5c74ca8e6c77d7d7e6921ba1180852c9585e027` |
| `root-wifi-closeout.apfs` | `8953593e5a4545e761f8f77f07a46dc0857e174e093f1861d7b7ab793b3fa18a` |

构建日志：WSL `~/hakios-wifi-closeout.4gJwbf/`，含 kernel-build.log、userland-build.log、outputs.sha256、stable.sha256。

RAM root 基于已验证的 Wi-Fi root `fa897a26889c0f26d3d376ecf44acb910af98280a4aa4b90117f6dd6daded75e`，不是 Source Lease/Phase2 root。没有替换图形库、固件或凭据；没有重打系统大镜像。设备端原有 system.apfs 哈希是 `648b59678880f225c803e34016c32ff3761b454de04f0b7ad87fef9fcb101f5c`；WSL 构建树 system.apfs 是另一哈希，不要混称相同镜像。

`/etc/rc.jobs` 只等待 60 秒，再执行 `wifi_check --seconds 1800`。该工具默认不主动生成 HTTP 流量；系统自身服务仍可能联网。这只是预制测试任务，没有在手机上运行。镜像可能保留原有 Wi-Fi 凭据，不能公开分享。

## 验收程序用法

在受控 Darwin 测试会话中：

```sh
/redwood/bin/wifi_check
/redwood/bin/wifi_check --seconds 1800
/redwood/bin/wifi_check --seconds 1800 --url https://YOUR-TEST-HOST/test-1MiB.bin
```

URL 必须换成获授权的测试端点；不自带公共站点，不自动执行流量测试。建议 LAN 上 1 MiB 固定文件，最多 16 MiB，HTTP 200、非空响应才算成功；重定向失败，TLS 使用系统验证，不忽略证书。请求不缓存、不带 cookie、不保留响应正文，按实际收到的字节统计。每轮有超时且串行，样本间隔至少约 5 秒。

输出的 effective_download_mbps 包含连接和服务器开销，**不是 PHY 速率或 Wi-Fi 峰值吞吐**。没有 URL 的 30 分钟状态检查不能当作数据流量验收。一次 PASS 也不能证明状态栏、设置页、密码持久化、漫游或休眠恢复。

## 真机门控与尚缺验收

本地准备阶段未操作手机；首次上机已被loader策略拒绝，见顶部。下列门控仅适用于已完成专用只读loader审查后的新一轮，不能作为继续重试当前配置的指令：

1. 物理冷重启进入原厂 fastboot，不能复用曾运行 `mi8rp_hold` 的会话。
2. 电量 ≥20%、机身温度正常；保持 `thermal_stop=95 battery_stop=20`，有界退出时间须覆盖启动等待与测试全过程。
3. 使用已有禁写 RAM-only loader，仅 `fastboot boot`；不 flash、erase、set_active，不动 Nura 和任何分区。
4. 使用 `wifi_station=1`，不能退回 legacy `wifi_join=1`；沿用已验证基带/固件参数，不新增寄存器探测。不得把实验内核默默覆盖为默认内核。
5. 首轮只做短测确认状态栏图标、Settings 中 SSID/信号/勾选与工具状态相符。用户目视/截图和日志都应留存。
6. 再分场景测试设置页选网、断开、重新连接、Wi-Fi 开关、错误密码反馈；这些是独立测试，不混进要求全程已关联的稳定性轮，否则工具按设计记录 FAIL。
7. 30 分钟稳定轮：要求完整 summary、0 failures、无 panic/实际 SMMU fault/异常断连；下载轮另选授权端点记录吞吐。测试中断或缺 summary 不能算通过。

只有以上真机项目通过后，才将设备 Wi-Fi 从 partial 改为 works。当前先受阻于显示专用loader的参数策略；需明确授权Wi-Fi专用只读loader并审查安全边界，再由用户重新冷启动和实际操作UI。不能将首次拒绝记录当成硬件回归。
