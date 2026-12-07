# fajita Wi-Fi 专用只读 loader

2026-11-10。用户已明确授权制作独立 Wi-Fi 只读 loader，在审查基带/RMTFS 后仅放行必要参数。制作阶段仅本地验证；用户随后重新确认冷启动、电量和温度，已进行一次240秒RAM-only真机短测。

**最新结果**：`logs/162854-run.log`返回`returned 1441823 0`。预设网络三次扫描未找到；36次状态检查中前8次未连接FAIL，随后28次关联/主路由/DNS配置连续PASS。Settings扫描列表及桌面Wi-Fi图标有截图；连接后的Settings勾选尚未捕捉。最高69.1℃、SOC100%，Wi-Fi FSR=0x400没有误报FAULT；退出仍有GPU SMMU restoration FAIL告警，POWERSAVE请求5次均EINVAL。没有新一轮HTTPS、吞吐或30分钟验收，不标为完整完成。

证据：项目根目录`work/wifi-readonly-20261110-r2/short-evidence.md`、`short-analysis.json`、`short-screen-1.png`、`short-screen-2.png`。单次成功boot和单次run，无刷写/切槽/重跑；返回后profile不变且wifi-session-used=1，必须新的物理冷启动。以下制作与本地测试记录保留为历史，不替代上述实测限制。

## 与显示诊断 loader 的隔离

- 新编译配置同时启用 `LOADER_RAM_ONLY=1` 与 `LOADER_WIFI_READ_ONLY=1`。缺少前者则编译失败。
- 普通 loader 与显示诊断 loader 的已有制品保持不变；显示 profile 仍拒绝 Wi-Fi/基带/UFS 参数。
- 新 profile 通过 `getvar ram-only-profile` 报告 `wifi-read-only-v1`，仍报告 `ram-only=1`。
- `XL_RAM_PROFILE=wifi-read-only-v1` 要求 `XL_RAM_ONLY=1`，拒绝旧显示 loader、未知或近似名称；不能自动回退普通 loader。
- 每个新 loader 会话最多一次通过前置校验的内核尝试。`getvar wifi-session-used` 从0变1后禁止重跑，包括挂起或中途失败后；必须物理冷重启，不在同一会话重试基带。

## 参数门控

完整白名单在 `xnuloader/wifi_readonly.h`。不是将 wifi/mi8rp 前缀全部放行。

要求固定的已验证组合：bootcpu=7、cpus=8、cpufreq=1、触控/GPU开启、gpu_recover=0；thermal=1/thermal_stop=95；battery=1/battery_bq=1/battery_stop=20；ufs=2/ufs_write=0/ufs_native=0；mi8rp_mss=6、svc/servreg/wlfw/bdf/lx/lxirq=1、wsmmu=3；wifi_lx=2、wifi_station=1、wifi=1；sb_delay=8。

仅四项有受限变量值：
- `loader_return_after` 和 `mi8rp_hold`：120–2100秒，必须相等，不接受0、负数、溢出或前导零。
- `epoch`：非零32位十进制数。
- `wifi_mac`：严格六字节格式、非零单播地址，由本机已有固件地址文件提供，不写入文档。

必需项缺失、任何重复项（即使相同）、额外参数、制表符/换行/非ASCII均拒绝。拒绝原生UFS、写盘、root重定向、持久化、legacy wifi_join、新基带探测参数及未知未来参数。命令行截断仍拒绝。

只接受fajita、RAM小root、带合法版本标识的内核。payload未知/重复条目、字符串未终止或内嵌NUL、执行地址/驻留root/检查点覆盖拒绝；版本字符串不能注入参数。该白名单不是对任意内核的隔离沙箱，必须使用本次固定哈希的配套内核和已核实RAM镜像。

## 存储写入边界

保留RAM-only编译排除：
- loader日志只经USB，不写logdump。
- 块服务只接受READ；WRITE、FAST_WRITE、FLUSH及未知操作全部拒绝。
- 不提供可写分区、写能力、原生UFS传输列表或接管区域。
- `ufs_requested=2`仅用于建立只读mailbox，写/探测/原生接管标志强制清零。

额外限制：mailbox只导出 `modem`、`modem_a`、`modem_b`、`modemst1`、`modemst2`、`fsg`、`fsc`，不导出原始unit、userdata、boot、darwin、persist或其他分区句柄。`modem_a/b`对应现有固件读取的名称回退，不代表修改槽位。GPT/设备枚举仍是固件读取，实际数据读取受上述句柄范围限制。

## 基带/RMTFS审查结果

审查范围：fajita的wcn3990、sdm845_hostsvc、sdm845_glink，以及公共ufs读取和写入门控。

1. **hc回调只有读取**：part_size/part_read及file_size/file_read，没有物理写回调；分区读取走UFS mailbox READ。
2. **RMTFS RAM shadow**：六个固定路径映射到modemst1/2、fsg、fsc和两个1MiB空白RAM区域。真实分区首次只读复制到RAM，每分区最多16MiB，512字节对齐。WRITE改shadow，READ看shadow，共享区的整个向量批次先检查再复制。
3. **SYNC/CLOSE不是持久化**：SYNC确认当前易失状态，CLOSE撤销句柄；没有UFS write/flush。不能把协议成功应答描述为校准数据落盘。
4. **tqftpserv**：RRQ经规范化路径读取固件；WRQ数据被丢弃并ACK，不创建/覆盖文件。退出只释放RAM，没有保存shadow。
5. **内核其他真实写路径仍存在于源码**，但本profile要求ufs_write=0、ufs_native=0，loader不提供写/原生能力；hc不调用那些写入口。不是简单地只删日志中的“FAULT”。

### 本轮补强的共享内存边界

- SMEM读取使用减法边界检查，拒绝地址加法溢出及映射失败。
- 分区magic、最小尺寸、分配水位顺序和完整映射范围均验证。
- uncached/cached项的header padding、data padding、大小和cacheline均检查；畸形项使枚举失败，不返回越界对象。
- SMEM写拒绝空映射、未对齐或超界偏移。
- GLINK配置显式携带SMEM总大小，descriptor/TX/RX均须完整落在窗口内，仍检查对齐、溢出、互不重叠；错误发生在任何共享内存写之前。

配套内核必须重新编译，不能仅换loader而把之前未补强的内核当作本轮已审查产物。

### 无法由本轮证明的边界

闭源基带固件的自主DMA/硬件行为、U-Boot/TrustZone内部行为和闪存控制器内部维护不由这些host源码测试穷尽证明。RMTFS句柄未绑定来源端口是兼容既有基带跨端口请求的设计，不是对任意不可信QRTR参与方的隔离保证。没有新增基带、供电或闪存写寄存器操作，也没有声称能防御任意恶意内核/固件。

## 本地验证

- `wifi-hostsvc-test.py`：46项ASan/UBSan检查（SMEM20、GLINK10、RMTFS/TFTP/退出16），真实SMEM函数和完整GLINK/hostsvc源码配host mock；无内存/未定义行为/泄漏报告。
- `wifi-readonly-loader-test.py`：171项参数、分区、版本白名单检查；100种非法块操作；11项实际payload解析检查；Wi-Fi配置不带RAM-only时编译失败。
- `ramonly-loader-test.py`：分别测试显示版与Wi-Fi版。预处理输出中固件write/flush/set-variable调用消失；普通版负对照仍保留。实际block_poll/write_logs函数mock验证只读、重复请求、错误路径及10类写/flush拒绝；16项xl profile/禁重启门控检查。
- `xl-result-test.py`：8项生产run函数mock，包括not-started非零返回、无虚假.ran、已使用/未知会话不执行run。
- 构建结果、SHA256及稳定镜像复核以独立产物目录中的日志和清单为准；没有真机测试。

## 最终产物与配套要求

目录：项目根目录 `work/wifi-readonly-20261110-r2/`。无r2的同名目录是中间制品，不用于下一轮。

| 文件 | SHA-256 |
|---|---|
| loader-wifi-readonly.efi | b31b0fca684970195ce62ae29a10e1e63585d8c871047fc2d7eb21d8eac572ac |
| fajita-wifi-readonly.img | 4bb0c698fb0f268c9349c443e5fb2fffad12b614673d1378230c8f5e94c9730a |
| hakios-kernel-wifi-readonly | 5c184826ab19338c3048bf76e058a1eaee5e185f59266cf86dc7af00fe8c8aa8 |

复用此前独立root：`work/wifi-closeout-20261110/root-wifi-closeout.apfs`，SHA256 `8953593e5a4545e761f8f77f07a46dc0857e174e093f1861d7b7ab793b3fa18a`；设备侧system保持 `648b59678880f225c803e34016c32ff3761b454de04f0b7ad87fef9fcb101f5c`。不换用WSL另一system镜像。

目录中 `short.env` 只设置参数，不启动手机；`preflight.py` 只在本机校验上述配套镜像和source-freeze.sha256，不查询USB。该预检已通过。必须使用新配套内核，不把旧0dd34b18…内核当作包含共享内存补强。

内核已重新链接，原始make exit=2仅来自既有kext symbol-set检查，judge通过。loader normal语法检查、display/Wi-Fi预处理写调用排除和所有所列测试通过。原loader.efi、默认hakios-kernel、root.apfs、system.apfs（Windows及WSL）哈希均未改变；source-freeze在构建开始/结束一致。日志与SHA256SUMS留在产物目录。首次硬件执行、性能与UI仍未验证。

## 上机限制

本次授权只用于制作与审查，未复用上次停留在手机上的显示loader。后续必须重新由用户确认物理冷启动、电量≥20%、机身温度正常；先读回ram-only=1、profile=wifi-read-only-v1、wifi-session-used=0，再上传已核实system/root并只跑一轮。保持有限时长、95℃/20%保护；任何失败不切换普通loader，不在同一会话直接重跑，不刷分区、不切槽。

首轮建议240秒，仅验证能否启动Wi-Fi及Settings/状态栏基础显示。30分钟任务应另开冷启动会话，使用足够的有限预算（最大2100秒）；没有完整summary或被中断不能算长时验收。
