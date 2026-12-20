# NTFS `$Extend\$Reparse`（MFT 26）重复 extent 修复案例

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

## License

MIT（仅限本仓库原创脚本与文档；引用的第三方项目/文章各自遵循其原许可）。详见 [LICENSE](LICENSE)。
