# NTFS `$Extend\$Reparse`（MFT 26）重复 extent 修复案例

[中文](#这是什么) | [English](#english-version) · [English case study](docs/CASE_STUDY_EN.md) · [中文案例报告](docs/CASE_STUDY_CN.md)

> **English keywords for search:** NTFS Event ID 55, MFT record 0x100000000001a, MFT 26, `$Extend\$Reparse`, `$Reparse:$R`, `$INDEX_ALLOCATION:$R`, `$BITMAP:$R`, duplicate VCN 0 extents, `$ATTRIBUTE_LIST`, chkdsk Stage 2, `An unspecified error occurred (696e647863686b2e 760)`, exit code 3, `fsutil reparsepoint delete` Error 1392, Windows 11, Linux ntfs3, Steam/Proton on NTFS.

## 这是什么

这是一个**真实单盘个例**的完整记录：一块 1 TB NVMe 的 NTFS 数据盘在双系统环境下出现 `$Extend\$Reparse`（MFT 记录 26）索引结构损坏，Windows 反复报 Ntfs Event ID 55，`chkdsk /f`、`/f /r`、WinRE、开机自动检查全部失败；最终通过**只修改 MFT 26 的 1024 字节记录 + 卷 `$Bitmap` 的两个字节**，保留外部真实索引，再由 Windows `chkdsk` 正常收尾而修复。

仓库里的脚本是**这次修复用到的示例/参考工具**，不是通用 NTFS 修复软件，也不是微软或任何厂商的官方方案。**其他盘即使报同样的 Event ID 55 / 同一个 MFT 引用，结构也可能不同；请先只读诊断、备份、在镜像/测试盘上验证，再决定是否动原盘。照搬导致数据丢失与本仓库作者无关。**

---

## 1. 故障现象

以本案例为准（中文 Windows 11；英文版报错文字会不同）：

- 每次挂载该卷，系统日志 `System` 出现 Ntfs **Event ID 55**：

  ```text
  在卷 F: 上的文件系统结构中发现了损坏。
  主文件表(MFT)包含损坏的文件记录。文件参考编号为 0x100000000001a。文件名为“<无法确定文件名>”。
  ```

  英文原文类似：

  ```text
  A corruption was discovered in the file system structure on volume F:.
  The master file table (MFT) contains a corrupted file record.
  The file reference number is 0x100000000001a. The file name is "<unable to determine file name>".
  ```

- 同时有 `Microsoft-Windows-Ntfs` Event ID 98：卷需要脱机执行完整 Chkdsk；后来还出现“需要进行在线扫描”。

- `fsutil dirty query F:` 显示卷已损坏；`fsutil repair state F:` 为 `0x11`（需要执行完整的 Chkdsk），用 `ntfsfix`（不带 `--clear-dirty`）之后再进 Windows 变成 `0x15`（需要在线扫描 + 完整 Chkdsk）。

- `chkdsk F: /f /x` 和 `chkdsk F: /f /r /x` 都在阶段 2 中途退出：

  ```text
  阶段 1: 检查基本文件系统结构...
    已处理 1605120 个文件记录。
    已处理 0 个错误的文件记录。
  阶段 2: 检查文件名链接...
  出现未指定的错误(696e647863686b2e 760)。
  ```

  退出码 **3**（chkdsk 无法继续/无法修复）。WinRE、开机自动 chkdsk 同样无法修好。

- 盘上的符号链接（主要是 Linux Steam/Proton 在 NTFS 上留下的）删不掉：`fsutil reparsepoint delete` 报 **Error 1392: 文件或目录损坏且无法读取**；`del`、PowerShell `Remove-Item` 甚至返回“成功”但条目仍在。

- 普通文件当时仍能读取；CrystalDiskInfo 显示 SSD 健康良好，**媒体与数据完整性错误计数为 0**、可用备用空间 100%、已用寿命 10%。

- 报错里的 `696e647863686b2e` 按 ASCII 解码是 `indxchk.`，是 chkdsk 内部索引检查模块的名字；`760` 是内部位置/错误码，微软没有公开文档。它说明 chkdsk 在检查/修索引时自己中断了。

---

## 2. 根因：`$Extend\$Reparse` 的 `$ATTRIBUTE_LIST` 里有重复 extent

`0x100000000001a` 拆开：低 48 位 `0x1a`＝十进制 26 是 MFT 记录号，高 16 位 `1` 是序列号。记录 26 是 NTFS 的系统元文件 `$Extend\$Reparse`，也就是卷上所有符号链接、junction 等重解析点的全局索引（视图索引 `$R`）。

本盘只读 dump 出来的结构：

### MFT 记录 26（基础记录）

- `seq=1`、`flags=0xd`（在用 + view index）、`base_ref=0`、`bytes_in_use=768`、`next_attr_id=7`。
- 属性：
  - `$STANDARD_INFORMATION` id0（resident 72 字节）
  - `$ATTRIBUTE_LIST` id6（resident 224 字节，7 项）
  - `$FILE_NAME` id1（`$Reparse`，父目录记录 11 `$Extend`）
  - `$INDEX_ROOT:$R` id5（resident 96 字节，两个带子节点的项，子指针指向 VCN **102** 和 **VCN 9**）
  - `$INDEX_ALLOCATION:$R` id3（**nonresident**，`start_vcn=0 last_vcn=3`，allocated/real/initialized 都是 16384 字节，run: VCN0 起 4 簇 → LCN 5597–5600）
  - `$BITMAP:$R` id4（resident 8 字节，**全零**）

MFT 26 自己这 4 个 INDX 块全部 USA fixup 正常，但每块只有一个 END 项，**没有任何真实索引项**；配套位图也是全零。

### 外部扩展 MFT 记录 892849

- `seq=4`、`flags=0x1`（在用）、`base_ref=0x100000000001a`，是 MFT 26 的扩展记录。
- 属性：
  - `$INDEX_ALLOCATION:$R` id0（**nonresident**，`start_vcn=0 last_vcn=107`，allocated/real/initialized 都是 442368 字节＝108 簇，runlist 很碎）
  - `$BITMAP:$R` id1（resident 16 字节：`ff ff ff ff ff ff ff ff ff ff ff ff ff 0d 00 00`）

这 108 个 INDX 块全部 fixup 正常，包含 105 个叶块、共 **5,757 个唯一普通索引项**（key tag 全部 `0xA000000C` = `IO_REPARSE_TAG_SYMLINK`），内部节点 VCN 9、102 的分隔项与子指针也完全自洽。外部位图置位 0–104、106、107；VCN 105 位为 0 是“预分配但未使用”的空块，内容确实只有 END，**不要**把它置 1 或释放它的簇。

### `$ATTRIBUTE_LIST` 的 7 项

```text
$STANDARD_INFORMATION  base=26 seq1      start_vcn=0  id=0
$FILE_NAME             base=26 seq1      start_vcn=0  id=1
$INDEX_ROOT:$R         base=26 seq1      start_vcn=0  id=5
$INDEX_ALLOCATION:$R   base=892849 seq4  start_vcn=0  id=0   ← 真实 108 簇索引
$INDEX_ALLOCATION:$R   base=26 seq1      start_vcn=0  id=3   ← 重复的空 4 簇 extent
$BITMAP:$R             base=892849 seq4  start_vcn=0  id=1   ← 真实 bitmap（大部分 FF）
$BITMAP:$R             base=26 seq1      start_vcn=0  id=4   ← 重复的空 bitmap（全 0）
```

**结论：** `$Reparse` 这个逻辑属性有两组同名 extent 都从 VCN 0 开始，内容互相矛盾：一份是外部记录里真实在用的索引，另一份是基础记录里 4 个空簇 + 全零位图。NTFS 每次操作 `$Reparse` 都发现异常 → Event 55 指向 26 号记录；删符号链接需要改 `$Reparse` → Error 1392；chkdsk 修到阶段 2 检查索引时直接中断退出码 3。

> 说明：大索引把 `$INDEX_ALLOCATION:$R`/`$BITMAP:$R` 通过 `$ATTRIBUTE_LIST` 拆到扩展记录里本身是**合法正常**的。非法的是“又出现第二份从 VCN 0 开始、且配套一份全零位图”的重复 extent。

### 可能诱因（推断，不是定论）

这块盘此前在双系统里被 CachyOS（Arch 系，内核 ntfs3）使用，Linux 版 Steam/Proton 往该 NTFS 分区的 `F:\SteamLibrary` 写过大量符号链接（约 4,667 个残留链接），时间就在切回 Windows 前不久。ntfs3 在大量 symlink/属性列表拆分场景有已知缺陷报告，2026-11 还有“文件截断为空后残留 mapping pairs 导致 Windows chkdsk 报文件记录损坏”的内核补丁。Windows 的“快速启动”在本机确认未启用（休眠关闭、无 hiberfil.sys），所以不是快速启动/hibernation 导致。**但原始损坏发生的精确瞬间没有抓到，Linux/ntfs3 是高度可疑背景，不是已证明的唯一原因；SSD 本身目前 SMART 无介质错误。**

---

## 3. 和其他相似病例的区别

网上能找到多个同样的 `0x100000000001a` / `$Reparse` 病例，但至少分两类：

1. **结构层（本案例）**：`$ATTRIBUTE_LIST` 下重复 VCN 0 extent + 重复 bitmap，真实索引在外部记录。chkdsk 可能直接崩（本案例，exit 3），也可能报“无问题”但 dirty 反复（俄文 Sviridov 案例）。
2. **条目/校验层**：`$Reparse` 的 `INDEX_ROOT`/`INDEX_ALLOCATION` 里某个 symlink 条目字段不符合微软规范（常由 Mac/Linux 的 NTFS 驱动写入），旧版 Windows 容忍多年，2026-07 更新后 ntfs.sys 严格校验拒收：表现为挂载即 Event 55、整卷变 RAW 或所有符号链接操作报 1392，但 chkdsk 认为没问题。这类靠 Windows 更新、或删掉那条异常链接可能解决，**不是**重复 extent，不能用本文的补丁。

所以不要只看 MFT 引用号就照搬，必须 dump 自己的 `$ATTRIBUTE_LIST`、扩展记录、`INDEX_ROOT` 子指针、位图确认结构。

---

## 4. 诊断步骤（只读）

1. **先备份重要数据**到另一块健康盘。即使盘还能读，任何写操作前都要有备份。
2. **看事件与状态**（管理员）：
   ```powershell
   Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Ntfs'; Id=55} -MaxEvents 10 | Format-List TimeCreated,Message
   fsutil dirty query F:
   fsutil repair state F:
   Get-Volume -DriveLetter F | Format-List FileSystem,HealthStatus,OperationalStatus
   ```
3. **只读 dump MFT 26 及扩展记录**（管理员 PowerShell，Windows 自带 Python 或任意 Python 3.8+；本仓库脚本用标准库 + ctypes 直接读 `\\.\F:`，不写盘）：
   ```powershell
   python .\scripts\dump_reparse.py --volume '\\.\F:' --out .\dump
   ```
   看 `dump/report.txt` 里的：
   - MFT 26 的属性表、`$ATTRIBUTE_LIST` 每一项（type/name/start_vcn/base_record/id）
   - 所有被引用的外部 MFT 记录属性
   - `$INDEX_ROOT:$R` 的条目和子节点 VCN
   - 每个 `$INDEX_ALLOCATION:$R` 块是否有真实条目、fixup 是否正常
   - `$BITMAP:$R` 的值
   脚本还会保存 `mft_26_raw.bin`、外部记录 `mft_<n>_raw.bin`、各 INDX 块 bin 方便离线分析。
4. **确认是否为本案例同款结构**：
   - 基础 MFT 26 的 `$ATTRIBUTE_LIST` 同时列出 `$INDEX_ALLOCATION:$R`（base=26，id 较小、非驻留、起始 VCN 0）和另一个外部记录里的 `$INDEX_ALLOCATION:$R`（base!=26、起始 VCN 0）。
   - 基础记录的 `$INDEX_ROOT:$R` 子指针只落在外部真实分配的 VCN 范围里（本案例是 VCN 102、9，而基础空壳只有 VCN 0–3）。
   - 基础空壳位图全 0；外部真实位图与外部索引块使用情况一致。
   - 若结构不同（例如只是条目字段异常、或整个 MFT 损坏），**不要用本仓库脚本**。

---

## 5. 修复思路（本案例采用的保守方案）

**保留外部真实索引，删除基础记录里多余的重复属性，释放空壳簇，让 Windows chkdsk 收尾。**

本案例只改两处：

### 5.1 MFT 记录 26（1024 字节，磁盘绝对偏移 `0x7E4053B800`）

原始布局（记录内偏移）：

| 偏移 | 内容 |
|---|---|
| `0x38` | `$STANDARD_INFORMATION`，len `0x60`，id0 |
| `0x98` | `$ATTRIBUTE_LIST`，len `0xF8`，value_len `0xE0`，id6 |
| `0x190` | `$FILE_NAME`，len `0x70`，id1 |
| `0x200` | `$INDEX_ROOT:$R`，len `0x80`，id5 |
| `0x280` | 基础 `$INDEX_ALLOCATION:$R`，len `0x50`，id3，nonresident，run VCN0 len4 → LCN 5597–5600 |
| `0x2D0` | 基础 `$BITMAP:$R`，len `0x28`，id4，resident 8 字节全零 |
| `0x2F8` | END 标记 |

修补后的紧凑布局：

| 偏移 | 内容 |
|---|---|
| `0x38` | `$STANDARD_INFORMATION` 原字节不动 |
| `0x98` | `$ATTRIBUTE_LIST`：len 改 `0xB8`，value_len 改 `0xA0`，值只保留原 7 项中的 5 项（删掉 base=26 id=3 的 `$INDEX_ALLOCATION:$R` 和 base=26 id=4 的 `$BITMAP:$R`） |
| `0x150` | `$FILE_NAME`（原 `0x190` 的 `0x70` 字节原样搬来） |
| `0x1C0` | `$INDEX_ROOT:$R`（原 `0x200` 的 `0x80` 字节原样搬来，内容不变） |
| `0x240` | END 标记（原 `0x2F8` 的 8 字节） |
| `0x248..0x3FF` | 清零 |

- `bytes_in_use`：`0x300 → 0x248`。
- `bytes_allocated=0x400`、`attrs_offset=0x38`、`flags=0xD`、`sequence=1`、`link_count=1`、`base_ref=0`、`record_number=26` 不变。
- `next_attr_id` 保持 7，**不要递减**；id3/id4 空缺正常。
- 其他属性 id 0/1/5/6 不变；外部记录 892849 及它的 id0/id1 完全不动。
- LSN `0x040045d9` 保持不动；不要伪造 LSN、不要清 `$LogFile`/`$UsnJrnl`/dirty 标志、不要改序列号。
- USA fixup：写入时 USN 从 `0x0520` 变 `0x0521`，更新 `0x30` 处 USA 数组并重写两个扇区尾（`0x1FE`、`0x3FE` 处为 `21 05`）。如果自己写 raw writer，必须先在解保护后的逻辑记录上改，再按 `ntfs_mst_pre_write_fixup` 规则重新保护。

本案例原始 1024 字节 SHA256：`1b90b3a8de44bc0d6e8d354f6927e8617cd0e9a67f1aaf6fa93dd81defc76e32`
修补后 SHA256：`c83a52afd2fa1d44d0ca4e4a52d586c455f251887661d10f6603c53bdace9850`

### 5.2 卷 `$Bitmap`：释放空壳占用的 4 个簇

本案例卷 `$Bitmap`（MFT 6）VCN0 位于 LCN 3；逻辑字节偏移 `0x2BB`、`0x2BC` 对应绝对磁盘偏移 `0x1032BB`、`0x1032BC`：

| 位置 | 原值 | 新值 | 作用 |
|---|---|---|---|
| `$Bitmap` 偏移 `0x2BB` | `0xFF` | `0x1F` | 清除 bit5–7 → 释放 LCN 5597–5599 |
| `$Bitmap` 偏移 `0x2BC` | `0xE1` | `0xE0` | 清除 bit0 → 释放 LCN 5600 |

写前要重新读取当前值确认是 `0xFF`/`0xE1`，只清这四位，其他位不能动。释放后卷可用空间正好增加 16,384 字节。

> 为什么不用 `ntfstruncate -f ... 26 0xa0 '$R' 0`？因为存在 `$ATTRIBUTE_LIST` 时它解析的是逻辑属性，会找到并截断真实的 108 簇外部 allocation（或产生歧义），不是只清基础记录的重复项。俄文作者是先把所有真实 reparse point 删光、准备把索引清空才用那条路线的；本案例要保留 5,757 条真实索引项，所以不能照搬。

---

## 6. 必须先做的验证：动态 VHD 测试盘

本案例在动 F 盘前，先在桌面（NVMe SSD）建了一个动态 VHD 测试盘，把 F 盘的**系统元数据 + 所有非驻留 `$INDEX_ALLOCATION`（含用户目录 `$I30`）**拷进去，应用同样的字节补丁，用 Windows 自己跑 `chkdsk H: /f /x` 验证通过后才动真盘。

- 只拷元数据+目录索引不是完整备份：用户文件数据簇是零，所以 chkdsk 仍会修正少量因克隆不完整产生的位图/索引差异，这是测试克隆的瑕疵，不是原盘的问题。
- 如果只拷系统元数据、不拷用户目录的 `$I30` 索引簇，chkdsk 会把大量目录项当丢失并逐个恢复孤立文件，非常慢（本案例第一次测试就卡在这里）；把全部非驻留 `$INDEX_ALLOCATION` 簇（约 325 MB）也加入克隆后，测试盘 12.27 秒就跑完了。
- 测试盘结果：退出码 1（已修正错误），`Healthy / OK`，dirty 清除，`repair state 0x00`，无新的 Ntfs 55。
- 完整 raw 扇区镜像才是唯一完整回滚；metadata-only 镜像/元数据克隆不能当备份写回原盘。本案例的保险是：重要工程已复制到另一块盘 + 单独备份了要改的原始 MFT 26 与 `$Bitmap` 簇。

---

## 7. 示例脚本

> 全部是本次修复用到的参考代码，Windows 10/11 + Python 3.8+；raw 读写脚本需要**管理员**权限。先读代码、先备份、先在镜像/测试盘上验证。不要在生产盘上试错。

| 脚本 | 作用 |
|---|---|
| `scripts/dump_reparse.py` | 只读 dump：打开 `\\.\F:` 或指定卷，解析引导扇区、MFT 26、`$ATTRIBUTE_LIST`、扩展记录、`INDEX_ROOT`/`INDEX_ALLOCATION` 块、位图；输出报告和原始记录 bin |
| `scripts/build_patched_mft26.py` | 纯文件操作：读取原始 `mft_26_raw.bin`，严格校验是否为本案例同款重复结构，生成修补后的 1024 字节记录并自检 |
| `scripts/apply_patch_offline.py` | 对**离线**的 Windows 物理盘应用补丁：校验原始 MFT26 SHA256 和位图原字节，备份原值，写入修补记录和位图字节，回读校验；支持 `--dry-run` |
| `scripts/verify_volume.ps1` | 修复后只读复查：卷健康状态、`fsutil dirty query`、`fsutil repair state`、近 15 分钟 Ntfs 55 |

### 本案例的完整命令示例（仅作参考，盘号/LCN 必须换成你自己 dump 的值）

```powershell
# 0) 管理员 PowerShell；先备份重要数据
# 1) 只读 dump
python .\scripts\dump_reparse.py --volume '\\.\F:' --out .\dump

# 2) 生成修补后的 MFT26（纯文件操作）
python .\scripts\build_patched_mft26.py `
  --input .\dump\mft_26_raw.bin `
  --output .\out\mft_26_patched.bin `
  --report .\out\build_report.txt
# 期望 output_sha256=c83a52afd2fa1d44d0ca4e4a52d586c455f251887661d10f6603c53bdace9850

# 3) 把目标盘离线（本案例 F: 在 Disk 4；务必先用 Get-Disk 确认真实盘号）
Set-Disk -Number 4 -IsOffline $true

# 4) 先 dry-run 校验所有前置条件，不写盘
python .\scripts\apply_patch_offline.py `
  --physical-drive 4 --partition-offset 0x100000 `
  --mft-lcn 132383797 --cluster-size 4096 --record-number 26 `
  --patched-mft26 .\out\mft_26_patched.bin `
  --expect-orig-mft26-sha256 1b90b3a8de44bc0d6e8d354f6927e8617cd0e9a67f1aaf6fa93dd81defc76e32 `
  --bitmap-edit 3:0x2BB:0xFF:0x1F --bitmap-edit 3:0x2BC:0xE1:0xE0 `
  --backup-dir .\backup_before_patch --dry-run

# 5) 确认无误后去掉 --dry-run 真正写入
python .\scripts\apply_patch_offline.py ...（同上，去掉 --dry-run）

# 6) 重新上线磁盘
Set-Disk -Number 4 -IsOffline $false

# 7) 运行 chkdsk 收尾（让 Windows 自己验证并清 dirty）
chkdsk F: /f /x

# 8) 复查
.\scripts\verify_volume.ps1 -DriveLetter F
```

注意：

- 上述 `--physical-drive 4`、`--mft-lcn 132383797`、`--bitmap-edit 3:...`、哈希值都是**这块盘当时的实测值**，不是通用常量；换盘必须重新 dump 得到自己的值。
- `apply_patch_offline.py` 不会自动卸载/上线磁盘，需你手动 `Set-Disk ... -IsOffline` 并确认盘号/型号。
- 写原盘前，至少备份要改的 MFT 记录和位图簇（脚本会保存到 `--backup-dir`）；回滚时离线写回原始字节即可。若没有完整备份，不建议继续。
- `dump_reparse.py` 默认把完整解析写进 `report.txt`，数据大时报告可能很大。

---

## 8. 本案例的最终结果

- 桌面动态 VHD 测试盘：`chkdsk H: /f /x` 退出码 1，总耗时 **12.27 秒**，`Healthy / OK`，无坏扇区，dirty/repair state 清零。
- 真实 F 盘：离线写入修补后的 MFT 26（SHA256 变为 `c83a52af…`）和 `$Bitmap` 两字节；上线后 `chkdsk F: /f /x` 退出码 1，总耗时 **30.40 秒**，输出“Windows 已更正文件系统。无需采取进一步操作。”，坏扇区 **0 KB**。
- `Get-Volume F` → **Healthy / OK**；`fsutil dirty query F:` → 没有损坏；`fsutil repair state F:` → **0x00 - 清理**；修复后无新的 Ntfs Event 55。
- chkdsk 在收尾时额外从 MFT 26 的 `$R` 索引删除了 1,194 个陈旧索引项，删除两个目录 `$I30` 里的 5 个无效项（`c:`、`s:`、`z:`），并更正了 MFT BITMAP 属性/卷位图；报告过 5 个未索引文件恢复到 `found.000`，但该目录最终为空。
- 修复后原本删不掉的 SteamLibrary 符号链接可以正常删除，残留目录已清理；其他工程文件读取正常。

---

## 9. 不要做什么

- **不要**没备份就写原始扇区；不要挂着卷写。
- **不要**在不确认结构的情况下运行 `ntfstruncate ... 0xa0 '$R' 0` 或通用“重建 MFT”工具。
- **不要**用 `ntfsfix --clear-dirty`/强制挂载来掩盖问题；脏位是 Windows 提醒你修结构的信号。
- **不要**在 Linux 里用 ntfs3/ntfs-3g 可写挂载一个 Windows 标记损坏的 NTFS 卷。
- **不要**以为 Windows 更新或旧版 Windows 能修真实重复 extent；它们只可能改变条目校验严格度。
- **不要**把 metadata-only 镜像写回原盘当恢复——它不是完整备份。

## 10. 预防

- Linux 的 Steam/Proton 游戏库放 ext4/btrfs；不要让 Linux 往 Windows 的 NTFS 盘大量写 symlink/临时文件。
- 必须共享 NTFS 时尽量只读挂载；写入后 `sync` 并正常 `umount` 再重启；避免强制断电。
- Windows 保持快速启动/休眠关闭（本案例已关闭，不是诱因）；定期备份重要工程到另一块盘；留意 SMART 的媒体错误、可用备用空间、不安全关机计数。

## 11. 参考与致谢

- Alexey Sviridov, “Как я починил NTFS, который CHKDSK не мог исправить: Event ID 55, MFT 0x100000000001a и $Reparse” (2026-09-13): https://asviridov.ru/2026/09/13/ntfs-event-id-55-mft-0x100000000001a-%d0%b8-reparse/
- V2EX 同类 `0x100000000001a` / `:$R:$INDEX_ALLOCATION` 条目层案例: https://www.v2ex.com/t/1230399
- Samsung US Community 同类 `:$R:$INDEX_ROOT` 案例: https://community.samsung.com/us/conversations/computers/Windows-update-KB5100998-causes-Samsung-T9-SSD-partitions-to/us_3618282
- ntfs-3g / ntfsprogs 源码与文档: https://github.com/tuxera/ntfs-3g
- Linux kernel ntfs3 2026-11-25 patch “fs/ntfs3: drop the mapping pairs when a file loses all its clusters”: https://patchew.org/linux/20261125-ntfs3-03-v1@snowrabbit.org/
- 其他实验项目（未作为本案例修复工具，仅供了解）: https://github.com/h5rdly/checkdisk , https://github.com/Adiker/ntfs-reparse-repair

---

# English version

## What this repository is

This is a **single-case reference record** of repairing one real 1 TB NVMe NTFS data volume whose `$Extend\$Reparse` view index (MFT record 26) had duplicate extents. Windows repeatedly logged Ntfs Event ID 55; `chkdsk /f`, `chkdsk /f /r`, WinRE and boot-time autochk all failed with `An unspecified error occurred (696e647863686b2e 760)` and exit code 3. The volume was fixed by editing only the 1024-byte MFT record 26 and two bytes in the volume `$Bitmap`, keeping the real external index intact, and then letting Windows `chkdsk` finish normally.

The scripts here are **example/reference tools from this repair**, not a universal NTFS repair product and not an official Microsoft/vendor solution. Other disks showing Event ID 55 or the same MFT reference may have a completely different failure mode. **Always back up, diagnose read-only, and validate on an image or test disk before touching the original volume. Use at your own risk; the author is not responsible for data loss.**

## 1. Symptoms

- Ntfs **Event ID 55** on every mount:

  ```text
  A corruption was discovered in the file system structure on volume F:.
  The master file table (MFT) contains a corrupted file record.
  The file reference number is 0x100000000001a. The file name is "<unable to determine file name>".
  ```

- `Microsoft-Windows-Ntfs` Event ID 98: the volume needs to be taken offline for a full chkdsk; later it also requested an online scan.
- `fsutil dirty query F:` says the volume is corrupted; `fsutil repair state F:` is `0x11` (Full Chkdsk Needed), or `0x15` (online scan + full chkdsk) after running `ntfsfix` without `--clear-dirty`.
- `chkdsk F: /f /x` and `chkdsk F: /f /r /x` both abort in Stage 2:

  ```text
  Stage 1: Examining basic file system structure ...
    1605120 file records processed.
    0 bad file records processed.
  Stage 2: Examining file name linkage ...
  An unspecified error occurred (696e647863686b2e 760)
  ```

  Exit code 3. WinRE and boot-time chkdsk did not fix it either.
- Symbolic links (mostly leftovers created by Linux Steam/Proton on NTFS) could not be deleted: `fsutil reparsepoint delete` returned **Error 1392: The file or directory is corrupted and unreadable**. `del` / `Remove-Item` returned success but the entries remained.
- Ordinary files were still readable. CrystalDiskInfo reported a healthy SSD: **Media and Data Integrity Errors = 0**, Available Spare = 100%, Percentage Used = 10%.
- `696e647863686b2e` decodes in ASCII to `indxchk.`, the internal chkdsk index-check module; `760` is an internal location/error code with no public Microsoft documentation.

## 2. Root cause found by read-only raw dump

`0x100000000001a` = MFT record number `0x1a` (26) + sequence number `1`. Record 26 is `$Extend\$Reparse`, the volume-wide index of reparse points (symbolic links, junctions, etc.).

### Base MFT record 26

- `seq=1`, `flags=0xd` (in use + view index), `base_ref=0`, `bytes_in_use=768`, `next_attr_id=7`, USA fixup valid (original USN `0x0520`).
- Attributes: `$STANDARD_INFORMATION` id0; resident `$ATTRIBUTE_LIST` id6 (224 bytes, 7 entries); `$FILE_NAME` id1 (`$Reparse`, parent record 11); resident `$INDEX_ROOT:$R` id5 (96 bytes, two child-node entries pointing to **VCN 102** and **VCN 9**); nonresident `$INDEX_ALLOCATION:$R` id3 (`start_vcn=0`, `last_vcn=3`, 16,384 bytes = 4 clusters, run VCN0 len4 -> LCN 5597–5600); resident `$BITMAP:$R` id4 (8 bytes, all zero).
- Those 4 INDX blocks pass USA fixup but contain only END entries — **the base record's allocation is completely empty**.

### External extension MFT record 892849

- `seq=4`, `flags=0x1` (in use), `base_ref=0x100000000001a`, extension of MFT 26.
- Attributes: nonresident `$INDEX_ALLOCATION:$R` id0 (`start_vcn=0`, `last_vcn=107`, 442,368 bytes = 108 clusters, fragmented runlist of 95 runs); resident `$BITMAP:$R` id1 (16 bytes: `ff ff ff ff ff ff ff ff ff ff ff ff ff 0d 00 00`; bits 0–104, 106, 107 set; VCN 105 is an allocated-but-unused empty block and its bit is correctly 0).
- All 108 INDX blocks pass USA fixup. VCN 9 and 102 are internal nodes; there are 105 leaf blocks containing **5,757 unique normal index entries**, all keys tagged `0xA000000C` (`IO_REPARSE_TAG_SYMLINK`). The tree is fully self-consistent.

### The `$ATTRIBUTE_LIST` (the defect)

```text
0x10 $STANDARD_INFORMATION  start_vcn=0  base=26 seq1      id=0
0x30 $FILE_NAME             start_vcn=0  base=26 seq1      id=1
0x90 $INDEX_ROOT:$R         start_vcn=0  base=26 seq1      id=5
0xA0 $INDEX_ALLOCATION:$R   start_vcn=0  base=892849 seq4  id=0   <- real 108-cluster index
0xA0 $INDEX_ALLOCATION:$R   start_vcn=0  base=26 seq1      id=3   <- duplicate empty 4-cluster extent
0xB0 $BITMAP:$R             start_vcn=0  base=892849 seq4  id=1   <- real bitmap (mostly FF)
0xB0 $BITMAP:$R             start_vcn=0  base=26 seq1      id=4   <- duplicate all-zero bitmap
```

Two `$INDEX_ALLOCATION:$R` extents both start at VCN 0 with overlapping VCN ranges (0–3 vs 0–107), which is impossible for a valid attribute. The real index lives in external record 892849 (its child VCNs 102 and 9 only exist in the 108-cluster allocation); the base record's 4-cluster allocation and zero bitmap are bogus duplicates.

**Likely trigger (inference, not proof):** this disk had been used by CachyOS Linux (ntfs3) and Linux Steam/Proton had created thousands of symlinks in an NTFS Steam library just before the corruption was detected. ntfs3 has known symlink/attribute-list/truncation issues (including a Nov 2026 patch where stale mapping pairs after truncation made Windows chkdsk report a corrupted file record). Windows Fast Startup was confirmed disabled (hibernation off, no hiberfil.sys), so it is ruled out. The SSD reports 0 media errors. The exact corruption moment was not captured, so Linux/ntfs3 is a strong suspect, not a proven sole cause.

## 3. Differential diagnosis: similar Event 55 cases are not all the same

- **Structural layer (this case, and Alexey Sviridov's Sep 2026 case):** duplicate VCN 0 extents / duplicate bitmaps in `$ATTRIBUTE_LIST`; real index is in an extension record. chkdsk either crashes (this case, exit 3) or reports "no problems" while dirty repeats (Sviridov's case). Sviridov fixed his by first deleting all real reparse points, then `ntfstruncate` + custom `ntfs_attr_record_rm` utilities to strip `$Reparse` down to SI/FN/INDEX_ROOT. His disk had only a few junctions; this disk had 5,757 real entries, so the conservative fix preserved the external real index instead.
- **Entry/validation layer (V2EX/Wuyou Jul 2026; Samsung T5/T9 Jul 2026):** a symlink entry written by a Mac/Linux NTFS driver has a nonstandard field. Older Windows tolerated it; after the Jul 2026 ntfs.sys update, stricter validation rejected the entry (Event 55 `:$R:$INDEX_ALLOCATION` or `:$R:$INDEX_ROOT`, dirty repeats, volume RAW, or Error 1392 on all symlink operations) while chkdsk reported no problem. V2EX reported it disappeared after the Aug 2026 update; Samsung user fixed it by deleting the offending symlink from an older Windows. **Windows updates do not fix real duplicate extents like this case.**
- **Kaspersky 2020 case:** same MFT reference, no structural dump, cause unknown.

Do not assume your disk has this defect from Event 55 alone. Dump and verify the attribute list, extension records, root child VCNs and bitmap first.

## 4. Read-only diagnosis

1. Back up important data to another healthy disk first.
2. Check events/state (admin):
   ```powershell
   Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Ntfs'; Id=55} -MaxEvents 10 | Format-List TimeCreated,Message
   fsutil dirty query F:
   fsutil repair state F:
   Get-Volume -DriveLetter F | Format-List FileSystem,HealthStatus,OperationalStatus
   ```
3. Dump raw metadata read-only (admin, Python 3.8+; the script only reads):
   ```powershell
   python .\scripts\dump_reparse.py --volume '\\.\F:' --out .\dump
   ```
   Inspect `dump/report.txt`: MFT 26 attributes, all `$ATTRIBUTE_LIST` entries, extension record attributes, `$INDEX_ROOT:$R` child VCNs, every `$INDEX_ALLOCATION:$R` block and `$BITMAP:$R` value.
4. This repair applies only when: the base record's `$ATTRIBUTE_LIST` lists two `$INDEX_ALLOCATION:$R` extents both starting VCN 0 (one in base, one in an extension record) and two `$BITMAP:$R` (one zero in base, one real in extension); the root's child VCNs fall only inside the external allocation; external blocks contain real entries and valid fixups. If not, stop.

## 5. Repair used in this case (conservative)

**Keep the real external index; remove the duplicate empty attributes from base MFT 26; free the empty clusters; let Windows chkdsk finalize.**

### 5.1 MFT record 26 (1024 bytes, absolute disk offset `0x7E4053B800`)

Original layout (record-relative offsets):

| Offset | Original content | After repair |
|---|---|---|
| `0x38` | `$STANDARD_INFORMATION`, len `0x60`, id0 | unchanged in place |
| `0x98` | `$ATTRIBUTE_LIST`, len `0xF8`, value_len `0xE0`, id6 | len -> `0xB8`, value_len -> `0xA0`; keep 5 of 7 entries (drop base=26 id3 `$INDEX_ALLOCATION:$R` and base=26 id4 `$BITMAP:$R`) |
| `0x190` | `$FILE_NAME`, len `0x70`, id1 | moved verbatim to `0x150` |
| `0x200` | `$INDEX_ROOT:$R`, len `0x80`, id5 | moved verbatim to `0x1C0` |
| `0x280` | base `$INDEX_ALLOCATION:$R`, len `0x50`, id3 (nonresident, run LCN 5597 len 4) | deleted |
| `0x2D0` | base `$BITMAP:$R`, len `0x28`, id4, 8 zero bytes | deleted |
| `0x2F8` | END marker (8 bytes) | moved to `0x240` |
| `0x248..0x3FF` | old attribute data | zeroed |

- New layout: SI@0x38 len0x60; ATTR_LIST@0x98 len0xB8; FILE_NAME@0x150 len0x70; INDEX_ROOT:$R@0x1C0 len0x80; END@0x240; `bytes_in_use=0x248`.
- Unchanged: `bytes_allocated=0x400`, `attrs_offset=0x38`, `flags=0xD`, `sequence=1`, `link_count=1`, `base_ref=0`, `record_number=26`, `next_attr_id=7`, LSN `0x040045d9`; attr ids 0/1/5/6 unchanged.
- USA fixup: USN `0x0520` -> `0x0521`; update USA array at `0x30` and sector trailers at `0x1FE`/`0x3FE` (`21 05`). Build on the unprotected logical record, then re-protect.
- Original record SHA256: `1b90b3a8de44bc0d6e8d354f6927e8617cd0e9a67f1aaf6fa93dd81defc76e32`
- Patched record SHA256: `c83a52afd2fa1d44d0ca4e4a52d586c455f251887661d10f6603c53bdace9850`
- Byte diff shows 275 differing positions, mostly because FILE_NAME/INDEX_ROOT moved and tail was zeroed; semantic edits are the table above.

### 5.2 Volume `$Bitmap`: free 4 clusters

In this case `$Bitmap` (MFT 6) VCN0 is at LCN 3 (absolute disk offset `0x103000`). Logical offsets `0x2BB`/`0x2BC` = absolute disk offsets `0x1032BB`/`0x1032BC`:

| Location | Old | New | Effect |
|---|---|---|---|
| `$Bitmap` offset `0x2BB` | `0xFF` | `0x1F` | clear bits 5–7 -> free LCN 5597–5599 |
| `$Bitmap` offset `0x2BC` | `0xE1` | `0xE0` | clear bit 0 -> free LCN 5600 |

Re-read current bytes before writing and clear only these bits. Free space increases by 16,384 bytes.

**Do not blindly run `ntfstruncate -f ... 26 0xa0 '$R' 0`:** with an `$ATTRIBUTE_LIST`, it resolves the logical attribute and can truncate the real external 108-cluster allocation. Sviridov could use it only after deleting all real reparse points and intending to empty the index. This repair preserves the real index instead.

## 6. Validation on a dynamic VHD test disk before touching the real volume

- Created a dynamic VHD on the desktop NVMe SSD, created an MBR partition, changed partition type `0x06` -> `0x07` (otherwise Windows does not mount NTFS), copied F:'s system metadata plus **all nonresident `$INDEX_ALLOCATION` runs (user directory `$I30` indexes)** — 1.94 GiB total.
- First clone omitted user directory indexes: chkdsk saw thousands of "lost" directory entries and crawled reconnecting orphans. After adding all 25,523 nonresident `$INDEX_ALLOCATION` attributes (~325 MB, 79,254 clusters), the clone was representative enough.
- Applied the same MFT26 + `$Bitmap` patch to the offline VHD, brought it online, ran `chkdsk H: /f /x`: exit code 1, **12.27 seconds**, H: became `Healthy / OK`, dirty cleared, `repair state 0x00`, no new Ntfs 55.
- Only after this test was the patch applied to the real F: disk offline.

## 7. Result on the real volume

- Offline patch: verified disk model/capacity, original MFT26 SHA256 and bitmap bytes; backed up originals; wrote patched MFT26 (readback SHA `c83a52af…`) and bitmap cluster (readback `0x1F/0xE0`); brought disk online. F: free space increased by 16,384 bytes; volume still showed `Full Repair Needed` because dirty flag remained (expected).
- `chkdsk F: /f /x`: exit code **1**, total **30.40 seconds**, bad sectors **0 KB**, final message "Windows has corrected the file system. No further action is required." It also removed 1,194 stale entries from the `$R` index of MFT 26, removed 5 invalid `$I30` entries (`c:`, `s:`, `z:`) in two directories, corrected the MFT BITMAP attribute and volume bitmap, and reported 5 unindexed files moved to `\found.000` (the directory ended up empty).
- After repair: `Get-Volume F` -> **Healthy / OK** (~466 GiB free); `fsutil dirty query F:` -> not dirty; `fsutil repair state F:` -> `0x00 - Clean`; no new Ntfs 55; previously undeletable SteamLibrary symlinks deleted normally; all user files checked were intact.

## 8. Example scripts (reference only)

| Script | Purpose |
|---|---|
| `scripts/dump_reparse.py` | Read-only raw dump of boot sector, MFT 26, attribute list, extension records, reparse index blocks, bitmaps; saves raw bins and report |
| `scripts/build_patched_mft26.py` | Pure file tool: reads raw `mft_26_raw.bin`, validates exact duplicate-extent pattern, builds patched 1024-byte record, self-checks |
| `scripts/apply_patch_offline.py` | Windows-only: applies pre-built MFT26 patch + `$Bitmap` byte edits to an **offline** `\\.\PhysicalDriveN`; verifies original SHA/bytes, saves backups, readback verifies; supports `--dry-run` |
| `scripts/verify_volume.ps1` | Read-only post-repair checks: volume health, dirty bit, repair state, recent Ntfs 55 |

Case-specific example commands (disk number/LCNs/hashes are from THIS case — never copy to another disk without your own dump):

```powershell
python .\scripts\dump_reparse.py --volume '\\.\F:' --out .\dump
python .\scripts\build_patched_mft26.py --input .\dump\mft_26_raw.bin --output .\out\mft_26_patched.bin --report .\out\build_report.txt
Set-Disk -Number 4 -IsOffline $true
python .\scripts\apply_patch_offline.py --physical-drive 4 --partition-offset 0x100000 --mft-lcn 132383797 --cluster-size 4096 --record-number 26 --patched-mft26 .\out\mft_26_patched.bin --expect-orig-mft26-sha256 1b90b3a8de44bc0d6e8d354f6927e8617cd0e9a67f1aaf6fa93dd81defc76e32 --bitmap-edit 3:0x2BB:0xFF:0x1F --bitmap-edit 3:0x2BC:0xE1:0xE0 --backup-dir .\backup_before_patch --dry-run
# remove --dry-run after verifying; then:
Set-Disk -Number 4 -IsOffline $false
chkdsk F: /f /x
.\scripts\verify_volume.ps1 -DriveLetter F
```

## 9. Don't do this

- Don't write raw sectors without backup or while the volume is mounted.
- Don't run `ntfstruncate`/generic "rebuild MFT" tools without verifying the real index location.
- Don't hide the dirty bit with `ntfsfix --clear-dirty` or force mounts.
- Don't write to a Windows-dirty NTFS volume from Linux ntfs3/ntfs-3g.
- Don't expect Windows updates or an older Windows build to repair real duplicate extents.
- Don't restore a metadata-only image over the original volume as if it were a full backup.

## 10. Prevention

- Keep Linux Steam/Proton libraries on ext4/btrfs; avoid massive symlink writes from Linux to Windows NTFS.
- If sharing NTFS, mount read-only when possible; `sync` and cleanly `umount` before reboot; avoid hard power-offs.
- Keep Windows Fast Startup/hibernation off for dual-boot NTFS (already off in this case); back up important projects regularly; monitor SMART media errors, available spare and unsafe shutdown count.

## 11. References

Same as the Chinese section above (Sviridov case, V2EX, Samsung community, ntfs-3g, ntfs3 patch, checkdisk, Adiker/ntfs-reparse-repair).

---

## 搜索关键词 / Search keywords

**中文：** NTFS 损坏, MFT 损坏, MFT 26, `$Extend\$Reparse`, `$Reparse:$R`, `$INDEX_ALLOCATION:$R`, `$BITMAP:$R`, `$ATTRIBUTE_LIST`, 重复 extent, 重复 VCN 0, 扩展记录, Event ID 55, Ntfs 55, 0x100000000001a, 文件参考编号 0x100000000001a, chkdsk 阶段 2, 阶段 2 检查文件名链接, 出现未指定的错误, 696e647863686b2e, 696e647863686b2e 760, indxchk, chkdsk 退出码 3, chkdsk /f 无法修复, chkdsk /r 失败, fsutil dirty query 已损坏, fsutil repair state 0x11, fsutil repair state 0x15, fsutil reparsepoint delete 错误 1392, 文件或目录损坏且无法读取, 符号链接 无法删除, 重解析点 无法删除, 双系统 NTFS 损坏, Linux 写 NTFS 损坏, CachyOS ntfs3, Steam Proton NTFS 符号链接, 修复 MFT 26, 重建 Reparse 索引, 删除重复属性, 不格式化修复 NTFS, Windows 11 NTFS 修复, 数据恢复, 文件系统修复.

**English:** NTFS corruption, MFT corruption, MFT record 26, `$Extend\$Reparse`, `$Reparse:$R`, `$INDEX_ALLOCATION:$R`, `$BITMAP:$R`, `$ATTRIBUTE_LIST`, duplicate extents, duplicate VCN 0, extension record, Event ID 55, Ntfs Event 55, 0x100000000001a, file reference number 0x100000000001a, chkdsk Stage 2, Examining file name linkage, An unspecified error occurred, 696e647863686b2e, 696e647863686b2e 760, indxchk, chkdsk exit code 3, chkdsk /f cannot repair, chkdsk /r fails, fsutil dirty query corrupted, fsutil repair state 0x11, fsutil repair state 0x15, fsutil reparsepoint delete Error 1392, The file or directory is corrupted and unreadable, cannot delete symbolic link, cannot delete reparse point, dual boot NTFS corruption, Linux wrote NTFS corruption, CachyOS ntfs3, Steam Proton NTFS symlink, repair MFT 26, rebuild Reparse index, remove duplicate attributes, repair NTFS without formatting, Windows 11 NTFS repair, data recovery, filesystem repair, `chkdsk 696e647863686b2e 760`, `$Reparse` duplicate extent, `MFT 0x100000000001a`.

---

## License

MIT（仅限本仓库原创脚本与文档；引用的第三方项目/文章各自遵循其原许可）。详见 [LICENSE](LICENSE)。
