# Case report: repairing NTFS `$Extend\$Reparse` (MFT 26) duplicate extents that made chkdsk fail in Stage 2

- Report date: 2026-12-20
- GitHub repository: https://github.com/vosd04/ntfs-reparse-mft26-repair
- Nature: **reference record of a single-disk repair**, not a universal tool and not an official fix.

> Summary: this volume's `$Extend\$Reparse` index had two `$INDEX_ALLOCATION:$R` extents and two `$BITMAP:$R` attributes both starting at VCN 0 in its `$ATTRIBUTE_LIST`. The real index was in external MFT record 892849 (108 clusters, 5,757 symlink index entries); MFT 26 itself held a bogus duplicate made of 4 empty clusters and an all-zero bitmap. Removing the two duplicate base attributes, rewriting the attribute list, and freeing the 4 empty clusters allowed Windows `chkdsk F: /f /x` to finish and correct the remaining minor issues. The volume returned to `Healthy / OK`, dirty cleared, `repair state 0x00`, and Event 55 disappeared.

---

## 1. Environment and initial state

| Item | Value |
|---|---|
| OS | Windows 11 Insider Preview (build 26340) |
| Disk | CT1000P3SSD8 1 TB NVMe SSD (F:, single GPT partition, partition offset 1 MiB) |
| Sector / cluster | 512 bytes / 4096 bytes (8 sectors) |
| MFT record size | 1024 bytes |
| `$MFT` location | LCN 132383797 (0x7e40435), single contiguous run: VCN 0, 401,280 clusters |
| Volume serial | `d9499fd840263a5f` |
| Previous use | Dual boot; CachyOS (Arch-based, ntfs3) had been installed; Linux Steam/Proton wrote many symlinks in `F:\SteamLibrary`; CachyOS was removed before repair |
| Windows Fast Startup | Ruled out: `powercfg /a` showed hibernation not enabled and Fast Startup unavailable; `HibernateEnabled=0`, no `hiberfil.sys` |
| SSD SMART | Healthy; Media and Data Integrity Errors 0; Available Spare 100%; Percentage Used 10%; Unsafe Shutdowns 311 (historical) |

Before repair `Get-Volume F`: `HealthStatus=Warning`, `OperationalStatus=Full Repair Needed`, about 432.7 GiB free.

---

## 2. Timeline (2026-12-20)

- Around 02:27 Windows shut down normally; CachyOS was used afterwards.
- 05:15:32 First Ntfs Event ID 55 after booting back into Windows: corrupted MFT file record reference `0x100000000001a`; repeated on every mount with Event 98 requesting a full chkdsk.
- 16:40–16:43 Several reboots/boot-time checks; none fixed it.
- 16:50 Manual elevated `chkdsk F: /f /x`: Stage 1 passed (1,605,120 file records, 0 bad records), Stage 2 failed with `An unspecified error occurred (696e647863686b2e 760)`, exit code 3. `fsutil dirty query F:` reported corrupted; `fsutil repair state F:` = `0x11`.
- `chkdsk F: /f /r /x` also failed at Stage 2 with the same error; WinRE and boot-time chkdsk were ineffective.
- Running `ntfsfix` in CachyOS (without `--clear-dirty`) changed repair state to `0x15` (online scan + full chkdsk); chkdsk still could not repair it.
- Before repair `F:\SteamLibrary` held 4,667 symlinks created by Linux/Proton (all reparse points, no regular files). `fsutil reparsepoint delete` returned Error 1392; `del`/`Remove-Item` pretended success but entries remained.
- 18:21 Read-only raw dump succeeded and located the duplicate-extent structure in MFT 26 (section 3).
- 18:47–18:49 First dynamic VHD test disk on E: HDD (slow, abandoned later).
- 18:58 Moved the test lab to the desktop (C: NVMe), rebuilt clone and applied patch; 19:10 improved clone including user directory indexes passed.
- 19:11:22 Applied the same patch to real F: offline; 19:11:29 online; background `chkdsk F: /f /x` completed and F: became healthy.
- Afterwards the leftover SteamLibrary symlinks were deletable and were removed; the test VHD was dismounted and deleted.

---

## 3. Key evidence: MFT 26 and extension record 892849

### 3.1 Boot sector

OEM `NTFS    `, bytes/sector 512, sectors/cluster 8, cluster 4096. Total sectors 1,953,523,086 (volume size 1,000,203,816,960 bytes). `$MFT` LCN 132,383,797; `$MFTMirr` LCN 2; MFT record size 1024. `$MFT` `$DATA` (record 0): one run, VCN 0 length 401,280 clusters -> capacity 1,605,120 records.

### 3.2 MFT 26 (`$Extend\$Reparse`, base record)

- Magic `FILE`, sequence=1, flags=0xD, link_count=1, base_ref=0, bytes_in_use=768, next_attr_id=7.
- USA fixup valid (usa_offset=0x30, usa_count=3, original USN=0x0520).
- Attributes:

| Attribute | id | Offset/length | Notes |
|---|---|---|---|
| `$STANDARD_INFORMATION` | 0 | 0x38, 0x60 | resident |
| `$ATTRIBUTE_LIST` | 6 | 0x98, 0xF8 | resident, value 224 bytes = 7 entries |
| `$FILE_NAME` | 1 | 0x190, 0x70 | name `$Reparse`, parent record 11 (`$Extend`), namespace 3 |
| `$INDEX_ROOT:$R` | 5 | 0x200, 0x80 | value 96 bytes; two child-node entries pointing to VCN **102** and **9** |
| `$INDEX_ALLOCATION:$R` | 3 | 0x280, 0x50 | nonresident, start_vcn=0, last_vcn=3, allocated/real/init=16384; run VCN0 len4 -> LCN 5597–5600 |
| `$BITMAP:$R` | 4 | 0x2D0, 0x28 | resident, 8 bytes all zero |

- The base record's 4 INDX blocks (VCN0–3, LCN 5597–5600) all pass USA fixup but contain only END entries — **no real index entries**.

### 3.3 External extension MFT record 892849

- sequence=4, flags=0x1 (in use), base_ref=`0x100000000001a` (base_record=26, base_seq=1), attrs_offset=0x30, bytes_in_use=496, next_attr_id=2.
- Attributes:

| Attribute | id | Offset/length | Notes |
|---|---|---|---|
| `$INDEX_ALLOCATION:$R` | 0 | 0x30, 0x188 | nonresident, start_vcn=0, last_vcn=107, allocated/real/init=442368 (108 clusters), fragmented runlist (95 runs) |
| `$BITMAP:$R` | 1 | 0x1B8, 0x30 | resident, 16 bytes: `ff ff ff ff ff ff ff ff ff ff ff ff ff 0d 00 00`; bits 0–104, 106, 107 set; VCN105 bit 0 (preallocated unused empty block) |

- All 108 INDX blocks pass fixup. VCN 9 and 102 are internal nodes (index_flags=1); VCN105 contains only END (empty, bit clear is normal). The 105 leaf blocks contain **5,757 unique normal entries**, all keys tagged `0xA000000C` (`IO_REPARSE_TAG_SYMLINK`). The tree is fully self-consistent. The root's child pointers VCN102/VCN9 exist only in this external 108-cluster allocation (base shell only covers VCN0–3), proving the external copy is the active real index.

### 3.4 `$ATTRIBUTE_LIST` (7 entries, the core defect)

```text
0x10 $STANDARD_INFORMATION  start_vcn=0  base=26 seq1      id=0
0x30 $FILE_NAME             start_vcn=0  base=26 seq1      id=1
0x90 $INDEX_ROOT:$R         start_vcn=0  base=26 seq1      id=5
0xA0 $INDEX_ALLOCATION:$R   start_vcn=0  base=892849 seq4  id=0   <- real 108-cluster index
0xA0 $INDEX_ALLOCATION:$R   start_vcn=0  base=26 seq1      id=3   <- duplicate empty 4-cluster extent
0xB0 $BITMAP:$R             start_vcn=0  base=892849 seq4  id=1   <- real bitmap (mostly FF)
0xB0 $BITMAP:$R             start_vcn=0  base=26 seq1      id=4   <- duplicate all-zero bitmap
```

The two `$INDEX_ALLOCATION:$R` extents both start at VCN 0 with overlapping ranges (0–3 vs 0–107), which is impossible for a valid attribute.

### 3.5 Volume `$Bitmap` measured read-only

- `$Bitmap` is MFT 6, attr_id=3, start_vcn=0, last_vcn=7452, allocated=30,527,488, real/init=30,523,800. Runs: VCN0 len 5405 -> LCN 3; VCN5405 len 2048 -> LCN 177,079,377.
- Shell clusters LCN 5597–5600 are all marked allocated: bitmap logical offset 0x2BB was `0xFF` (bits 5–7 = LCN5597–5599), 0x2BC was `0xE1` (bit0 = LCN5600).
- Sampled external index clusters (VCN0, 9, 80, 102, 105 empty block, 106, 107 etc.) are all marked allocated in the volume bitmap. VCN105 having index-bitmap bit 0 while volume bitmap bit is 1 is normal for a preallocated unused block; do not change it.

---

## 4. Root cause and differential diagnosis

- **Structural layer (this case):** duplicate VCN0 extents and duplicate contradictory bitmaps in `$ATTRIBUTE_LIST`. The base bitmap claims nothing used while its nonresident allocation occupies 4 empty clusters; the external bitmap matches 108 clusters/5,757 entries. Event 55 points at MFT 26; symlink deletion fails 1392 because it must update `$Reparse`; chkdsk Stage 2 index check aborts.
- **Likely trigger (inference):** CachyOS ntfs3 + Linux Steam/Proton creating/removing many symlinks on NTFS. ntfs3 has known symlink/attribute-list/truncation issues (a 2026-11 kernel patch fixes stale mapping pairs after truncation that made Windows chkdsk report a corrupted file record). The exact corruption moment was not captured; Linux/ntfs3 is a strong suspect, not proof. Fast Startup ruled out; SSD media errors 0.
- **Comparison of similar cases:**

| Case | Event 55 wording | chkdsk | On-disk structure | Resolution |
|---|---|---|---|---|
| This case | Generic: MFT contains corrupted file record, ref 0x100000000001a | Stage 2 `696e647863686b2e 760`, exit 3 | Duplicate VCN0 extents + duplicate bitmap; real index in external 892849 (108 clusters/5757 entries), base 26 empty 4 clusters | Remove base duplicates + rewrite attr list + free 4 clusters; chkdsk finalized successfully |
| Alexey Sviridov, Sep 2026 | Same reference, generic wording | Reports no problems but dirty repeats | Same kind of duplicate extents; real allocation in external 574762 (1 cluster), base empty shell | Deleted all real reparse points to empty index; `ntfstruncate` + custom `ntfs_attr_record_rm` utilities stripped `$Reparse` to SI/FN/INDEX_ROOT |
| V2EX/Wuyou, Jul 2026 | Index corruption `:$R:$INDEX_ALLOCATION`, Vcn1 offset 352 | Reports no problems but dirty repeats | Entry layer: one symlink entry has nonstandard field, rejected by stricter ntfs.sys after Jul 2026 update | Disappeared after Aug 2026 update; not duplicate extents |
| Samsung T5/T9, Jul 2026 | `:$R:$INDEX_ROOT`, one Mac-driver symlink entry | New Windows shows RAW | Entry field issue | Deleted offending link under older Windows |
| Kaspersky 2020 | Same ref, `:$R:$INDEX_ALLOCATION` | No errors | No dump, unclassified | Quota toggle/forced reboot |

Thus the same MFT reference / same `$Reparse` metadata file has at least two distinct failure modes. This repository's repair targets only the structural duplicate-extent pattern where the real index is external and the base copy is an empty shell.

---

## 5. Repair design and exact byte edits

### 5.1 Principle

Keep the external real 108-cluster index and bitmap in record 892849; delete only the duplicate empty base `$INDEX_ALLOCATION:$R` id3 and all-zero `$BITMAP:$R` id4 from base MFT 26; shrink `$ATTRIBUTE_LIST` from 7 to 5 entries; compact remaining base attributes; update `bytes_in_use` and USA fixup; free the 4 shell clusters LCN5597–5600 in volume `$Bitmap`. Do not manually edit `$LogFile`/`$UsnJrnl`/dirty flags; let Windows chkdsk finalize.

### 5.2 MFT 26 modifications (record-relative offsets, on unprotected logical record)

| Original offset | Original | After repair |
|---|---|---|
| 0x38 | `$STANDARD_INFORMATION` len 0x60 id0 | unchanged |
| 0x98 | `$ATTRIBUTE_LIST` len 0xF8 value_len 0xE0 id6 | len 0xB8, value_len 0xA0; keep 5 entries (drop base=26 id=3 0xA0 entry and base=26 id=4 0xB0 entry) |
| 0x190 | `$FILE_NAME` len 0x70 id1 | moved verbatim to 0x150 |
| 0x200 | `$INDEX_ROOT:$R` len 0x80 id5 | moved verbatim to 0x1C0 |
| 0x280 | base `$INDEX_ALLOCATION:$R` len 0x50 id3 | deleted (old 0x280..0x2CF) |
| 0x2D0 | base `$BITMAP:$R` len 0x28 id4, 8 zero bytes | deleted (old 0x2D0..0x2F7) |
| 0x2F8 | END 8 bytes | moved to 0x240 |
| — | — | 0x248..0x3FF zeroed |

- New layout: SI@0x38 len0x60; ATTR_LIST@0x98 len0xB8; FILE_NAME@0x150 len0x70; INDEX_ROOT:$R@0x1C0 len0x80; END@0x240; `bytes_in_use=0x248`.
- Unchanged: `bytes_allocated=0x400`, `attrs_offset=0x38`, `flags=0xD`, `sequence=1`, `link_count=1`, `base_ref=0`, `record_number=26`, `next_attr_id=7`, LSN `0x040045d9`; ids 0/1/5/6 unchanged.
- USA: USN `0x0520` -> `0x0521`; update USA array at 0x30 and sector trailers 0x1FE/0x3FE (`21 05`).
- Original record SHA256 `1b90b3a8de44bc0d6e8d354f6927e8617cd0e9a67f1aaf6fa93dd81defc76e32`; patched record SHA256 `c83a52afd2fa1d44d0ca4e4a52d586c455f251887661d10f6603c53bdace9850`.
- 275 byte positions differ, mostly relocation/zero-fill; semantic changes are in the table.

### 5.3 Volume `$Bitmap` edits

| Location | Old | New | Effect |
|---|---|---|---|
| `$Bitmap` offset 0x2BB (absolute disk offset 0x1032BB) | 0xFF | 0x1F | clear bits 5–7, free LCN5597–5599 |
| `$Bitmap` offset 0x2BC (absolute disk offset 0x1032BC) | 0xE1 | 0xE0 | clear bit0, free LCN5600 |

Absolute offsets assume partition offset 0x100000 and `$Bitmap` VCN0 at LCN3 (0x100000+3*4096=0x103000). Free space increases by 16,384 bytes. Re-read current bytes before writing; only clear these bits.

### 5.4 Backups and rollback

Original MFT26 record (1024 bytes, SHA above) and original `$Bitmap` cluster (LCN3, 4096 bytes) were saved before writing. Rollback: take disk offline, write these original bytes back to the same offsets, bring online. Never write while mounted.

---

## 6. Test-disk validation before touching the real volume

- Created a dynamic VHD on the desktop NVMe SSD (diskpart max 960,000 MB, ~25 GB actual due to scattered dynamic blocks); changed MBR partition type 0x06 -> 0x07 so Windows mounts NTFS.
- Copied F:'s system metadata plus all nonresident `$INDEX_ALLOCATION` runs (user directory `$I30` indexes): 1.94 GiB total. `$MFT` full 1.53 GiB, `$LogFile` 64 MiB, `$Bitmap` 30 MiB, real `$Reparse` index 432 KiB, `$Secure` extension record 272932 `$SDH/$SII` indexes, root directory extension record 251045, etc.
- First clone omitted user directory indexes: chkdsk saw many "lost" directory entries and crawled reconnecting orphans; adding 25,523 nonresident INDEX_ALLOCATION attributes (79,254 clusters, ~325 MB) fixed the test fidelity. Test disk then finished in 12.27 s. This shows a metadata-only clone must include directory indexes or the test is confounded.
- Applied same MFT26 + bitmap patch offline to VHD; online; `chkdsk H: /f /x`: exit 1, 12.27 s, H: `Healthy / OK`, dirty cleared, repair state 0x00, no new Ntfs 55.

---

## 7. Real F: repair result

- 19:11:22 verified disk 4 model/capacity; took disk offline; verified original MFT26 SHA and bitmap bytes (0xFF/0xE1); backed up originals; wrote patched MFT26 (readback SHA `c83a52af…`) and bitmap cluster (readback 0x1F/0xE0); online at 19:11:29. Free space increased by 16,384 bytes; volume still `Warning / Full Repair Needed` because dirty flag remained.
- Background `chkdsk F: /f /x`: exit code **1**, total **30.40 s**, bad sectors **0 KB**. Summary: total 976,761,543 KB; 679,068 files 486,083,772 KB; 44,028 indexes 317,004 KB; system in use 1,701,503 KB; log file 65,536 KB; 488,659,264 KB free; "Windows has corrected the file system. No further action is required."
- Additional chkdsk fixes: removed 1,194 stale entries from MFT 26 `$R` index; removed 5 invalid `$I30` entries (`c:`, `s:`, `z:`) in two directories; corrected MFT BITMAP attribute and volume bitmap; reported moving 5 unindexed files to `\found.000`, but `F:\found.000` ended empty.
- Post-repair: `Get-Volume F` Healthy/OK (~466 GiB free); `fsutil dirty query F:` not corrupted; `fsutil repair state F:` `0x00 - Clean`; no new Ntfs 55 for F:; checked file `F:\cachyos-clash-verge.txt` SHA256 unchanged (`687b3871…`); previously undeletable `F:\SteamLibrary\steamapps\common\Steam.dll` symlink deleted normally; whole leftover `F:\SteamLibrary` (4,989 entries) removed; test VHDs deleted.

---

## 8. Scripts and reproduction

Repository scripts:

- `scripts/dump_reparse.py`: read-only raw dump of MFT 26, attribute list, extension records, index blocks.
- `scripts/build_patched_mft26.py`: builds and self-checks patched MFT26 from `mft_26_raw.bin`.
- `scripts/apply_patch_offline.py`: verify + backup + write + readback for offline physical drive; `--dry-run`.
- `scripts/verify_volume.ps1`: read-only post-repair checks.

Commands (values are this case's actual values; use only as format example):

```powershell
python .\scripts\dump_reparse.py --volume '\\.\F:' --out .\dump
python .\scripts\build_patched_mft26.py --input .\dump\mft_26_raw.bin --output .\out\mft_26_patched.bin --report .\out\build_report.txt
Set-Disk -Number 4 -IsOffline $true
python .\scripts\apply_patch_offline.py --physical-drive 4 --partition-offset 0x100000 --mft-lcn 132383797 --cluster-size 4096 --record-number 26 --patched-mft26 .\out\mft_26_patched.bin --expect-orig-mft26-sha256 1b90b3a8de44bc0d6e8d354f6927e8617cd0e9a67f1aaf6fa93dd81defc76e32 --bitmap-edit 3:0x2BB:0xFF:0x1F --bitmap-edit 3:0x2BC:0xE1:0xE0 --backup-dir .\backup_before_patch --dry-run
# confirm then run again without --dry-run
Set-Disk -Number 4 -IsOffline $false
chkdsk F: /f /x
.\scripts\verify_volume.ps1 -DriveLetter F
```

**Never copy these disk numbers/LCNs/hashes to another disk.** Different volumes have different MFT LCN, extension record numbers, shell LCNs and bitmap positions. Dump first, confirm structure, then derive your own parameters. Scripts handle only this exact structural pattern, not entry-layer corruption, whole-MFT corruption, bad sectors or hardware failure.

---

## 9. Lessons and limits

- MFT 26 `$Reparse` metadata corruption does not equal user data corruption; this case preserved the real index and file data.
- Do not blindly "rebuild whole MFT" or run `ntfstruncate` to empty `$Reparse`; first determine which extent holds the real index.
- Heavy deletion/writes on a damaged NTFS volume can worsen it; back up, read-only dump, and validate on a test disk first.
- `chkdsk` `696e647863686b2e` is internal `indxchk.` failure, not proof of bad hardware; with SMART media errors 0 suspect filesystem metadata first.
- Prevention: Linux Steam/Proton libraries on ext4/btrfs; NTFS read-only where possible; clean shutdown/unmount; keep Fast Startup off; regular backups to another disk.

---

## 10. References

- Alexey Sviridov same-case repair (Russian): https://asviridov.ru/2026/09/13/ntfs-event-id-55-mft-0x100000000001a-%d0%b8-reparse/
- V2EX entry-layer case: https://www.v2ex.com/t/1230399
- Samsung community entry-layer case: https://community.samsung.com/us/conversations/computers/Windows-update-KB5100998-causes-Samsung-T9-SSD-partitions-to/us_3618282
- ntfs-3g: https://github.com/tuxera/ntfs-3g
- Linux ntfs3 truncation mapping-pairs patch: https://patchew.org/linux/20261125-ntfs3-03-v1@snowrabbit.org/

---

*This report documents one individual disk repair for reference only; it is not a guarantee for other disks.*

---

## 搜索关键词 / Search keywords

**中文：** NTFS 损坏, MFT 损坏, MFT 26, `$Extend\$Reparse`, `$Reparse:$R`, `$INDEX_ALLOCATION:$R`, `$BITMAP:$R`, `$ATTRIBUTE_LIST`, 重复 extent, 重复 VCN 0, 扩展记录, Event ID 55, Ntfs 55, 0x100000000001a, 文件参考编号 0x100000000001a, chkdsk 阶段 2, 阶段 2 检查文件名链接, 出现未指定的错误, 696e647863686b2e, 696e647863686b2e 760, indxchk, chkdsk 退出码 3, chkdsk /f 无法修复, chkdsk /r 失败, fsutil dirty query 已损坏, fsutil repair state 0x11, fsutil repair state 0x15, fsutil reparsepoint delete 错误 1392, 文件或目录损坏且无法读取, 符号链接 无法删除, 重解析点 无法删除, 双系统 NTFS 损坏, Linux 写 NTFS 损坏, CachyOS ntfs3, Steam Proton NTFS 符号链接, 修复 MFT 26, 重建 Reparse 索引, 删除重复属性, 不格式化修复 NTFS, Windows 11 NTFS 修复, 数据恢复, 文件系统修复.

**English:** NTFS corruption, MFT corruption, MFT record 26, `$Extend\$Reparse`, `$Reparse:$R`, `$INDEX_ALLOCATION:$R`, `$BITMAP:$R`, `$ATTRIBUTE_LIST`, duplicate extents, duplicate VCN 0, extension record, Event ID 55, Ntfs Event 55, 0x100000000001a, file reference number 0x100000000001a, chkdsk Stage 2, Examining file name linkage, An unspecified error occurred, 696e647863686b2e, 696e647863686b2e 760, indxchk, chkdsk exit code 3, chkdsk /f cannot repair, chkdsk /r fails, fsutil dirty query corrupted, fsutil repair state 0x11, fsutil repair state 0x15, fsutil reparsepoint delete Error 1392, The file or directory is corrupted and unreadable, cannot delete symbolic link, cannot delete reparse point, dual boot NTFS corruption, Linux wrote NTFS corruption, CachyOS ntfs3, Steam Proton NTFS symlink, repair MFT 26, rebuild Reparse index, remove duplicate attributes, repair NTFS without formatting, Windows 11 NTFS repair, data recovery, filesystem repair, `chkdsk 696e647863686b2e 760`, `$Reparse` duplicate extent, `MFT 0x100000000001a`.
