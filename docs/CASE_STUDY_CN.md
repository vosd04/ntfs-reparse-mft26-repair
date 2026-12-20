# 案例报告：NTFS `$Extend\$Reparse`（MFT 26）重复 extent 导致 chkdsk 阶段 2 失败的修复

- 报告日期：2026-12-20
- GitHub 仓库：https://github.com/vosd04/ntfs-reparse-mft26-repair
- 性质：**单盘个例的参考修复记录**，不是通用工具，也不是官方修复方案。

> 结论先行：这块盘的 `$Extend\$Reparse` 索引在 `$ATTRIBUTE_LIST` 里有两份从 VCN 0 开始的 `$INDEX_ALLOCATION:$R` 和两份 `$BITMAP:$R`。外部扩展记录 892849 里的是真实 108 簇索引（5,757 条 symlink 登记）；MFT 26 自己身体里的是一份 4 个空簇 + 全零位图的假副本。删除基础记录里的两份重复属性、重写属性表、释放那 4 个空簇后，Windows `chkdsk F: /f /x` 完整跑完并修正了剩余小问题，卷恢复 `Healthy / OK`，dirty 清除，repair state `0x00`，Event 55 消失。

---

## 1. 环境与初始状态

| 项目 | 值 |
|---|---|
| 系统 | Windows 11 Insider Preview（build 26340） |
| 盘 | CT1000P3SSD8 1 TB NVMe SSD（F:，单分区 GPT，分区起始 1 MiB） |
| 扇区/簇 | 512 字节 / 4096 字节（8 扇区） |
| MFT 记录大小 | 1024 字节 |
| `$MFT` 位置 | LCN 132383797（0x7e40435），单个连续 run：VCN0 起 401,280 簇 |
| 卷序列号 | `d9499fd840263a5f` |
| 此前使用 | 双系统，曾装 CachyOS（Arch 系，ntfs3）；Linux Steam/Proton 在 `F:\SteamLibrary` 写过大量符号链接；修复时 CachyOS 已删除 |
| Windows 快速启动 | 已排除：`powercfg /a` 显示休眠未启用、快速启动不可用；`HibernateEnabled=0`，无 `hiberfil.sys` |
| SSD SMART | 健康良好；媒体与数据完整性错误 0；可用备用空间 100%；已用寿命 10%；不安全关机计数 311（历史累计） |

修复前 `Get-Volume F`：`HealthStatus=Warning`、`OperationalStatus=Full Repair Needed`，剩余约 432.7 GiB。

---

## 2. 时间线（2026-12-20）

- 约 02:27 Windows 正常关机；之后使用过 CachyOS。
- 05:15:32 回到 Windows 首次挂载 F: 时，System 日志首次出现 Ntfs Event ID 55：MFT 损坏记录引用 `0x100000000001a`；此后每次挂载都复现，并伴随 Event 98（需要完整 chkdsk）。
- 16:40–16:43 多次重启/开机自动检查，均未修好。
- 16:50 手动管理员 `chkdsk F: /f /x`：阶段 1 通过（1,605,120 条文件记录，0 条坏记录），阶段 2 报 `出现未指定的错误(696e647863686b2e 760)`，退出码 3。之后 `fsutil dirty query F:` 显示已损坏，`fsutil repair state F:` 为 `0x11`（需要完整 Chkdsk）。
- 之后尝试 `chkdsk F: /f /r /x`，同样在阶段 2 报同一错误退出码 3；WinRE/开机自动检查也无效。
- 在 CachyOS 里运行 `ntfsfix`（没有 `--clear-dirty`）后，repair state 变成 `0x15`（需要在线扫描 + 完整 Chkdsk）；chkdsk 仍无法修好。
- 修复前发现 `F:\SteamLibrary` 里有 4,667 个 Linux/Proton 创建的符号链接（全部是 reparse point，无普通文件）；`fsutil reparsepoint delete` 报 Error 1392，`del`/`Remove-Item` 假成功但删不掉。
- 18:21 只读 raw dump 成功，定位到 MFT 26 重复 extent 结构（详见第 3 节）。
- 18:47–18:49 在 E 盘 HDD 建动态 VHD 测试盘做克隆实验（慢，后废弃）。
- 18:58 把测试 VHD 改到桌面（C 盘 NVMe），重建克隆并打补丁；19:10 新版克隆（含用户目录索引）测试通过。
- 19:11:22 对真实 F 盘离线打补丁；19:11:29 上线；随后后台 `chkdsk F: /f /x` 完成，F 恢复健康。
- 修复后清理了 `F:\SteamLibrary` 残留符号链接（全部可正常删除），卸载并删除测试 VHD。

---

## 3. 关键证据：MFT 26 与扩展记录 892849

### 3.1 引导扇区解析结果

- OEM `NTFS    `，bytes/sector 512，sectors/cluster 8，cluster 4096。
- total sectors 1,953,523,086（卷大小 1,000,203,816,960 字节）。
- `$MFT` LCN 132,383,797；`$MFTMirr` LCN 2；MFT record size 1024。
- `$MFT` 的 `$DATA`（记录 0）：单个 run，VCN0 起 401,280 簇 → 可容纳 1,605,120 条记录。

### 3.2 MFT 26（`$Extend\$Reparse`，基础记录）

- 魔数 `FILE`，sequence=1，flags=0xD，link_count=1，base_ref=0，bytes_in_use=768，next_attr_id=7。
- USA fixup 校验通过（usa_offset=0x30，usa_count=3，原 USN=0x0520）。
- 属性：

| 属性 | id | 位置/长度 | 说明 |
|---|---|---|---|
| `$STANDARD_INFORMATION` | 0 | 0x38，0x60 | resident |
| `$ATTRIBUTE_LIST` | 6 | 0x98，0xF8 | resident，值 224 字节＝7 项 |
| `$FILE_NAME` | 1 | 0x190，0x70 | 名称 `$Reparse`，父记录 11（`$Extend`），namespace 3 |
| `$INDEX_ROOT:$R` | 5 | 0x200，0x80 | 值 96 字节；两个条目都带子节点标志，子 VCN 分别指向 **102** 和 **9** |
| `$INDEX_ALLOCATION:$R` | 3 | 0x280，0x50 | nonresident，start_vcn=0，last_vcn=3，allocated/real/init=16384；run VCN0 len4 → LCN 5597–5600 |
| `$BITMAP:$R` | 4 | 0x2D0，0x28 | resident，8 字节全零 |

- 基础记录自己的 4 个 INDX 块（VCN0–3，LCN 5597–5600）：USA fixup 全部正常，但每块只有 END 项，**没有任何真实索引项**。

### 3.3 外部扩展 MFT 记录 892849

- sequence=4，flags=0x1（在用），base_ref=`0x100000000001a`（base_record=26，base_seq=1），attrs_offset=0x30，bytes_in_use=496，next_attr_id=2。
- 属性：

| 属性 | id | 位置/长度 | 说明 |
|---|---|---|---|
| `$INDEX_ALLOCATION:$R` | 0 | 0x30，0x188 | nonresident，start_vcn=0，last_vcn=107，allocated/real/init=442368（108 簇）；runlist 95 段，共 108 簇 |
| `$BITMAP:$R` | 1 | 0x1B8，0x30 | resident，16 字节：`ff ff ff ff ff ff ff ff ff ff ff ff ff 0d 00 00`，置位 0–104、106、107；VCN105 位为 0（预分配未使用空块） |

- 108 个 INDX 块全部 fixup 正常：
  - VCN 9、102 是内部节点（index_flags=1）；VCN105 只有 END（空块，位图位为 0 正常）。
  - 105 个叶块共 5,757 个 flags=0 的普通项；内部另有 103 个 flags=1 的分隔项、2 个 flags=3 终止项；键全部唯一，tag 全部 `0xA000000C`（`IO_REPARSE_TAG_SYMLINK`）。
  - `$INDEX_ROOT:$R` 的子指针 VCN102、VCN9 只存在于这份外部 108 簇分配中（基础空壳只有 VCN0–3），证明外部这份才是活跃真索引。

### 3.4 `$ATTRIBUTE_LIST` 7 项（问题核心）

```text
0x10 $STANDARD_INFORMATION  start_vcn=0  base=26 seq1      id=0
0x30 $FILE_NAME             start_vcn=0  base=26 seq1      id=1
0x90 $INDEX_ROOT:$R         start_vcn=0  base=26 seq1      id=5
0xA0 $INDEX_ALLOCATION:$R   start_vcn=0  base=892849 seq4  id=0   ← 真实 108 簇
0xA0 $INDEX_ALLOCATION:$R   start_vcn=0  base=26 seq1      id=3   ← 重复的空 4 簇
0xB0 $BITMAP:$R             start_vcn=0  base=892849 seq4  id=1   ← 真实 bitmap
0xB0 $BITMAP:$R             start_vcn=0  base=26 seq1      id=4   ← 重复的全零 bitmap
```

两份 `$INDEX_ALLOCATION:$R` 的 lowest VCN 都是 0 且 VCN 范围重叠（0–3 vs 0–107），不可能同时合法。

### 3.5 卷 `$Bitmap` 实测（只读）

- `$Bitmap` 是 MFT 6，attr_id=3，start_vcn=0，last_vcn=7452，allocated=30,527,488，real/init=30,523,800。
- run：VCN0 起 5405 簇 → LCN 3；VCN5405 起 2048 簇 → LCN 177,079,377。
- 空壳的 LCN 5597–5600 都标为已分配：位图逻辑偏移 0x2BB 原值 `0xFF`（含 LCN5597–5599 的 bit5–7），0x2BC 原值 `0xE1`（bit0 对应 LCN5600）。
- 抽检外部真实索引的簇（VCN0、9、80、102、105 空块、106、107 等）全部在卷位图中已分配；VCN105 索引位为 0 但卷位图仍置位是“已预分配未使用块”的正常状态，不应改。

---

## 4. 根因分析与病例对比

- 这是**结构层**损坏：同一个 `$INDEX_ALLOCATION:$R` 在 `$ATTRIBUTE_LIST` 中有两个从 VCN0 开始的 extent，`$BITMAP:$R` 也重复两份且内容矛盾（基础全 0 却声称分配了 4 个空块；外部多 FF 与 108 簇/5757 条相称）。
- 可能诱因：双系统下 CachyOS ntfs3 + Linux Steam/Proton 在该 NTFS 卷创建/删除大量 symlink。Linux ntfs3 有已知的 symlink/属性列表/截断后 mapping pairs 残留等缺陷报告；但本盘没有抓到损坏瞬间，**不能证明唯一因果**。Windows 快速启动已排除。SSD SMART 介质错误为 0。
- 相似病例对比：

| 案例 | Event 55 措辞 | chkdsk | 盘上结构 | 解决 |
|---|---|---|---|---|
| 本案例 | 通用版：MFT 含损坏文件记录，ref 0x100000000001a | 阶段 2 `696e647863686b2e 760`，exit 3 | 重复 VCN0 extent + 重复 bitmap；真索引在外部 892849（108 簇/5757 条），基础 26 是空 4 簇 | 删基础重复属性 + 重写属性表 + 释放 4 簇；chkdsk 收尾成功 |
| 俄文 Sviridov 2026-09 | 同一引用，通用版 | 报“无问题”但 dirty 反复 | 同类重复 extent；真实 allocation 在外部 574762（1 簇），基础为空壳 | 先删光真实 reparse point 使索引清空；`ntfstruncate` + 自写 `ntfs_attr_record_rm` 工具把 `$Reparse` 清成只剩 SI/FN/INDEX_ROOT |
| V2EX/无忧 2026-07 | 索引结构损坏，`: $R:$INDEX_ALLOCATION`，Vcn1 偏移352 | 报无问题但反复 dirty | 条目层：某个 symlink 条目字段不合规，被 2026-07 后 ntfs.sys 严格校验拒收 | 2026-08 更新后症状消失；不是重复 extent |
| Samsung 社区 T5/T9 2026-07 | `:$R:$INDEX_ROOT`，单个 Mac 驱动写的 symlink 条目 | 新系统整卷 RAW | 条目字段问题 | 旧 Windows 下删掉该链接后恢复 |
| Kaspersky 2020 | 同引用，`: $R:$INDEX_ALLOCATION` | 无错误 | 未 dump，不能归类 | 开关磁盘配额后消失 |

因此：同一个 MFT 引用 / 同一个 `$Reparse` 元文件，至少存在“属性列表/重复 extent 结构层”和“条目字段校验层”两种失效模式。本仓库方案只针对前者，且要求真实索引在外部记录、基础记录里是空壳重复项。

---

## 5. 修复方案与精确字节改动

### 5.1 思路

保留外部 892849 的真实 108 簇索引和位图；只从基础 MFT 26 中删除重复的空 `$INDEX_ALLOCATION:$R`（id3）和全零 `$BITMAP:$R`（id4）；同步把 `$ATTRIBUTE_LIST` 从 7 项缩为 5 项；紧凑重排 MFT 26 的剩余属性；更新 `bytes_in_use`、USA fixup；最后释放空壳占用的 LCN 5597–5600 四个簇（清卷 `$Bitmap` 四位）。不手工改 `$LogFile`/`$UsnJrnl`/dirty 标志，让 Windows 的 chkdsk 正常收尾。

### 5.2 MFT 26 修改明细（记录内偏移，基于解保护后的逻辑记录）

| 原偏移 | 原内容 | 修复后 |
|---|---|---|
| 0x38 | `$STANDARD_INFORMATION` len 0x60 id0 | 原位不动 |
| 0x98 | `$ATTRIBUTE_LIST` len 0xF8 value_len 0xE0 id6 | len 改 0xB8，value_len 改 0xA0，值保留 5 项（去掉 base=26 id=3 的 0xA0 项和 base=26 id=4 的 0xB0 项） |
| 0x190 | `$FILE_NAME` len 0x70 id1 | 原字节搬到 0x150 |
| 0x200 | `$INDEX_ROOT:$R` len 0x80 id5 | 原字节搬到 0x1C0，内容不变 |
| 0x280 | 基础 `$INDEX_ALLOCATION:$R` len 0x50 id3 | 删除（原记录 0x280..0x2CF） |
| 0x2D0 | 基础 `$BITMAP:$R` len 0x28 id4，8 字节全零 | 删除（原记录 0x2D0..0x2F7） |
| 0x2F8 | END 8 字节 | 搬到 0x240 |
| — | — | 0x248..0x3FF 清零 |

- 新布局：SI@0x38 len0x60；ATTR_LIST@0x98 len0xB8；FILE_NAME@0x150 len0x70；INDEX_ROOT:$R@0x1C0 len0x80；END@0x240；`bytes_in_use=0x248`。
- 头部字段：`bytes_allocated=0x400`、`attrs_offset=0x38`、`flags=0xD`、`sequence=1`、`link_count=1`、`base_ref=0`、`record_number=26`、`next_attr_id=7` 不变；LSN `0x040045d9` 不变；id0/1/5/6 实例号不变。
- USA：USN 0x0520 → 0x0521；0x30 处 USA 数组更新，0x1FE/0x3FE 扇区尾写 `21 05`。
- 原始记录 SHA256：`1b90b3a8de44bc0d6e8d354f6927e8617cd0e9a67f1aaf6fa93dd81defc76e32`
- 修补后 SHA256：`c83a52afd2fa1d44d0ca4e4a52d586c455f251887661d10f6603c53bdace9850`
- 逐字节比较有 275 个字节位置不同，但大部分是 FILE_NAME/INDEX_ROOT 搬移和尾部清零导致；语义改动见上表。

### 5.3 卷 `$Bitmap` 修改

| 位置 | 原值 | 新值 | 说明 |
|---|---|---|---|
| `$Bitmap` 逻辑偏移 0x2BB（绝对磁盘偏移 0x1032BB） | 0xFF | 0x1F | 清 bit5–7，释放 LCN 5597、5598、5599 |
| `$Bitmap` 逻辑偏移 0x2BC（绝对磁盘偏移 0x1032BC） | 0xE1 | 0xE0 | 清 bit0，释放 LCN 5600 |

绝对磁盘偏移基于分区起始 0x100000、`$Bitmap` VCN0 在 LCN3（0x100000+3*4096=0x103000）。修复后卷可用空间增加 16,384 字节。

### 5.4 原值备份与回滚

- 原始 MFT 26 记录：1024 字节（SHA256 见上）。
- 原始 `$Bitmap` 簇：LCN3 的 4096 字节。
- 回滚条件：离线磁盘后把这两块原始字节写回原偏移，再上线；不要在卷挂载时写。

---

## 6. 测试盘验证（动真盘之前）

- 在桌面（C 盘 NVMe）用 diskpart 建动态 VHD（最大 960,000 MB，实际占约 25 GB）；创建 MBR 分区后把分区类型从 0x06 改为 0x07，Windows 才按 NTFS 挂载。
- 把 F 盘系统元数据 + 所有非驻留 `$INDEX_ALLOCATION`（用户目录 `$I30` 索引）拷入 VHD：合并后 132+ 区域，共 **1.94 GiB**；`$MFT` 全量 1.53 GiB、`$LogFile` 64 MiB、`$Bitmap` 30 MiB、`$Reparse` 真实索引 432 KiB、`$Secure` 扩展记录 272932 的 `$SDH/$SII` 索引、根目录扩展记录 251045 等。
- 只拷系统元数据、漏掉用户目录索引的第一次克隆：chkdsk 会把大量目录项当丢失，逐个恢复孤立文件，极慢；补上 25,523 个非驻留 INDEX_ALLOCATION 属性（79,254 簇，约 325 MB）后测试盘 12.27 秒跑完。这证明克隆必须包含用户目录索引，否则测试结果会被克隆瑕疵干扰。
- 在测试盘离线写入同样的修补 MFT26 + 位图两字节；上线后 `chkdsk H: /f /x`：退出码 1，12.27 秒，H 变 `Healthy / OK`；`fsutil dirty query H:` 没有损坏；`fsutil repair state H:` `0x00 - 清理`；无新 Ntfs 55。

---

## 7. 真实 F 盘修复结果

- 19:11:22 校验磁盘 4 为 CT1000P3SSD8、容量匹配；离线磁盘 4；校验原 MFT26 SHA256 与位图字节（0xFF/0xE1）均符合预期；保存原值备份；写入修补 MFT26（回读 SHA256 `c83a52af…`）与位图簇（回读 `0x1F/0xE0`）；19:11:29 上线。F 可用空间增加 16,384 字节，仍 `Warning / Full Repair Needed`（dirty 标记仍在，符合预期）。
- 19:12 左右后台运行 `chkdsk F: /f /x`：退出码 **1**，总耗时 **30.40 秒**，坏扇区 **0 KB**。最终输出摘要：
  - 总空间 976,761,543 KB
  - 679,068 个文件，486,083,772 KB
  - 44,028 个索引，317,004 KB
  - 系统正在使用 1,701,503 KB；日志文件 65,536 KB
  - 磁盘可用 488,659,264 KB
  - “Windows 已更正文件系统。无需采取进一步操作。”
- chkdsk 额外修正：从 MFT 26 的 `$R` 索引删除 1,194 个陈旧索引项；删除两个目录 `$I30` 中的 5 个无效项（`c:`、`s:`、`z:`）；更正 MFT BITMAP 属性错误和卷位图；报告将 5 个未索引文件恢复到 `\found.000`，但最终 `F:\found.000` 为空。
- 修复后复查：
  - `Get-Volume F`：`Healthy / OK`，可用约 466 GiB。
  - `fsutil dirty query F:`：卷没有损坏。
  - `fsutil repair state F:`：`0x00 - 清理`。
  - 最近 Ntfs 55（F:）：无新事件。
  - `F:\cachyos-clash-verge.txt` SHA256 与修复前一致（`687b3871…`）。
  - 原本删不掉的 `F:\SteamLibrary\steamapps\common\Steam.dll` 符号链接现在可正常删除；随后清除了整个 `F:\SteamLibrary` 残留（4,989 个条目），目录已不存在。
- 测试 VHD 已卸载并删除；E 盘旧测试 VHD 已删除；桌面测试文件未残留。

---

## 8. 脚本与复现步骤

仓库脚本：

- `scripts/dump_reparse.py`：只读 dump MFT 26 及扩展记录/索引块。
- `scripts/build_patched_mft26.py`：从 `mft_26_raw.bin` 生成并自检修补后的 MFT 26。
- `scripts/apply_patch_offline.py`：离线物理盘校验+备份+写入+回读；支持 `--dry-run`。
- `scripts/verify_volume.ps1`：修复后只读复查。

复现命令（盘号/LCN/哈希为本案例实测值，仅供格式参考）：

```powershell
python .\scripts\dump_reparse.py --volume '\\.\F:' --out .\dump
python .\scripts\build_patched_mft26.py --input .\dump\mft_26_raw.bin --output .\out\mft_26_patched.bin --report .\out\build_report.txt
Set-Disk -Number 4 -IsOffline $true
python .\scripts\apply_patch_offline.py --physical-drive 4 --partition-offset 0x100000 --mft-lcn 132383797 --cluster-size 4096 --record-number 26 --patched-mft26 .\out\mft_26_patched.bin --expect-orig-mft26-sha256 1b90b3a8de44bc0d6e8d354f6927e8617cd0e9a67f1aaf6fa93dd81defc76e32 --bitmap-edit 3:0x2BB:0xFF:0x1F --bitmap-edit 3:0x2BC:0xE1:0xE0 --backup-dir .\backup_before_patch --dry-run
# 确认后去掉 --dry-run 再执行一次
Set-Disk -Number 4 -IsOffline $false
chkdsk F: /f /x
.\scripts\verify_volume.ps1 -DriveLetter F
```

**不要直接复制这些盘号/LCN/哈希到别的盘**；不同盘的 MFT LCN、扩展记录号、空壳 LCN、位图位置都会不同。先只读 dump 判断结构，再生成自己的参数。示例脚本只适用于本案例同款结构，不处理条目层损坏、整个 MFT 损坏、坏扇区或硬件故障。

---

## 9. 经验与边界

- MFT 26 的 `$Reparse` 索引损坏不等于用户文件内容损坏；本案例坏的是系统元数据，5,757 条真实索引和文件数据都保住了。
- 不要盲目“重建整个 MFT”或用 `ntfstruncate` 清空 `$Reparse`；那会丢掉全部 symlink 登记或扩大损坏面。先判断真实索引在哪一份 extent 里。
- 在已损坏 NTFS 上大量删除/写入可能加重损坏；先备份、先只读 dump、先在测试盘验证。
- `chkdsk` 的 `696e647863686b2e` 是 `indxchk.` 内部错误，不代表一定硬件坏；SMART 媒体错误为 0 时优先怀疑文件系统元数据。
- 预防：Linux 游戏库放 ext4/btrfs；NTFS 尽量只读挂载；正常关机/卸载；保持快速启动关闭；重要工程定期备份到另一块盘。

---

## 10. 参考

- Alexey Sviridov 同款修复案例（俄文）：https://asviridov.ru/2026/09/13/ntfs-event-id-55-mft-0x100000000001a-%d0%b8-reparse/
- V2EX 条目层案例：https://www.v2ex.com/t/1230399
- Samsung 社区条目层案例：https://community.samsung.com/us/conversations/computers/Windows-update-KB5100998-causes-Samsung-T9-SSD-partitions-to/us_3618282
- ntfs-3g：https://github.com/tuxera/ntfs-3g
- Linux ntfs3 截断 mapping pairs 补丁：https://patchew.org/linux/20261125-ntfs3-03-v1@snowrabbit.org/

---

*本报告仅记录本机这一块盘的个例修复过程，供遇到类似现象的人参考；不构成对其他硬盘的修复保证。*

---

## 搜索关键词 / Search keywords

**中文：** NTFS 损坏, MFT 损坏, MFT 26, `$Extend\$Reparse`, `$Reparse:$R`, `$INDEX_ALLOCATION:$R`, `$BITMAP:$R`, `$ATTRIBUTE_LIST`, 重复 extent, 重复 VCN 0, 扩展记录, Event ID 55, Ntfs 55, 0x100000000001a, 文件参考编号 0x100000000001a, chkdsk 阶段 2, 阶段 2 检查文件名链接, 出现未指定的错误, 696e647863686b2e, 696e647863686b2e 760, indxchk, chkdsk 退出码 3, chkdsk /f 无法修复, chkdsk /r 失败, fsutil dirty query 已损坏, fsutil repair state 0x11, fsutil repair state 0x15, fsutil reparsepoint delete 错误 1392, 文件或目录损坏且无法读取, 符号链接 无法删除, 重解析点 无法删除, 双系统 NTFS 损坏, Linux 写 NTFS 损坏, CachyOS ntfs3, Steam Proton NTFS 符号链接, 修复 MFT 26, 重建 Reparse 索引, 删除重复属性, 不格式化修复 NTFS, Windows 11 NTFS 修复, 数据恢复, 文件系统修复.

**English:** NTFS corruption, MFT corruption, MFT record 26, `$Extend\$Reparse`, `$Reparse:$R`, `$INDEX_ALLOCATION:$R`, `$BITMAP:$R`, `$ATTRIBUTE_LIST`, duplicate extents, duplicate VCN 0, extension record, Event ID 55, Ntfs Event 55, 0x100000000001a, file reference number 0x100000000001a, chkdsk Stage 2, Examining file name linkage, An unspecified error occurred, 696e647863686b2e, 696e647863686b2e 760, indxchk, chkdsk exit code 3, chkdsk /f cannot repair, chkdsk /r fails, fsutil dirty query corrupted, fsutil repair state 0x11, fsutil repair state 0x15, fsutil reparsepoint delete Error 1392, The file or directory is corrupted and unreadable, cannot delete symbolic link, cannot delete reparse point, dual boot NTFS corruption, Linux wrote NTFS corruption, CachyOS ntfs3, Steam Proton NTFS symlink, repair MFT 26, rebuild Reparse index, remove duplicate attributes, repair NTFS without formatting, Windows 11 NTFS repair, data recovery, filesystem repair, `chkdsk 696e647863686b2e 760`, `$Reparse` duplicate extent, `MFT 0x100000000001a`.
