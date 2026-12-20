#!/usr/bin/env python3
"""Apply a pre-built MFT 26 patch and volume-$Bitmap edits to an OFFLINE Windows disk.

WINDOWS ONLY. Run from an elevated prompt. The target disk/volume MUST be taken
offline first (e.g. Set-Disk -Number N -IsOffline $true). This script refuses to
guess: every original byte/hash is checked before anything is written, and the
original bytes are saved to --backup-dir for rollback.

Example (values are from ONE real case; do not copy blindly):
  python apply_patch_offline.py --physical-drive 4 --partition-offset 0x100000 ^
    --mft-lcn 132383797 --cluster-size 4096 --record-number 26 ^
    --patched-mft26 out/mft_26_patched.bin ^
    --expect-orig-mft26-sha256 1b90b3a8de44bc0d6e8d354f6927e8617cd0e9a67f1aaf6fa93dd81defc76e32 ^
    --bitmap-edit 3:0x2BB:0xFF:0x1F --bitmap-edit 3:0x2BC:0xE1:0xE0 ^
    --backup-dir backup_before_patch
"""
import argparse
import ctypes
import ctypes.wintypes as wt
import hashlib
import os
import sys
import time

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
SHARE = 7
OPEN_EXISTING = 3
k32 = ctypes.WinDLL('kernel32', use_last_error=True)
k32.CreateFileW.restype = wt.HANDLE
k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE]
k32.ReadFile.argtypes = [wt.HANDLE, wt.LPVOID, wt.DWORD, ctypes.POINTER(wt.DWORD), wt.LPVOID]
k32.ReadFile.restype = wt.BOOL
k32.WriteFile.argtypes = [wt.HANDLE, wt.LPVOID, wt.DWORD, ctypes.POINTER(wt.DWORD), wt.LPVOID]
k32.WriteFile.restype = wt.BOOL
k32.SetFilePointerEx.argtypes = [wt.HANDLE, ctypes.c_longlong, ctypes.POINTER(ctypes.c_longlong), wt.DWORD]
k32.SetFilePointerEx.restype = wt.BOOL
k32.CloseHandle.argtypes = [wt.HANDLE]


class RawDrive:
    def __init__(self, path, write=False):
        access = GENERIC_READ | (GENERIC_WRITE if write else 0)
        self.h = k32.CreateFileW(path, access, SHARE, None, OPEN_EXISTING, 0, None)
        if self.h in (None, 0, 0xFFFFFFFFFFFFFFFF, wt.HANDLE(-1).value):
            raise OSError(ctypes.get_last_error(), 'CreateFile failed: ' + path)

    def read(self, off, ln):
        buf = ctypes.create_string_buffer(ln)
        if not k32.SetFilePointerEx(self.h, ctypes.c_longlong(off), None, 0):
            raise OSError(ctypes.get_last_error(), 'seek')
        got = wt.DWORD(0)
        if not k32.ReadFile(self.h, buf, ln, ctypes.byref(got), None) or got.value != ln:
            raise OSError(ctypes.get_last_error(), 'read')
        return buf.raw

    def write(self, off, data):
        buf = ctypes.create_string_buffer(data, len(data))
        if not k32.SetFilePointerEx(self.h, ctypes.c_longlong(off), None, 0):
            raise OSError(ctypes.get_last_error(), 'seek')
        put = wt.DWORD(0)
        if not k32.WriteFile(self.h, buf, len(data), ctypes.byref(put), None) or put.value != len(data):
            raise OSError(ctypes.get_last_error(), 'write')

    def close(self):
        k32.CloseHandle(self.h)


def main():
    ap = argparse.ArgumentParser(description='Apply a validated MFT 26 + $Bitmap patch to an offline Windows physical drive.')
    ap.add_argument('--physical-drive', type=int, required=True, help=r'PhysicalDrive number N (opens \\.\PhysicalDriveN)')
    ap.add_argument('--partition-offset', type=lambda s: int(s, 0), default=0x100000)
    ap.add_argument('--mft-lcn', type=lambda s: int(s, 0), required=True)
    ap.add_argument('--cluster-size', type=lambda s: int(s, 0), default=4096)
    ap.add_argument('--record-number', type=lambda s: int(s, 0), default=26)
    ap.add_argument('--record-size', type=lambda s: int(s, 0), default=1024)
    ap.add_argument('--patched-mft26', required=True)
    ap.add_argument('--expect-orig-mft26-sha256', required=True)
    ap.add_argument('--bitmap-edit', action='append', default=[], metavar='LCN:OFFSET:EXPECTED:NEW',
                    help='edit one byte inside the cluster at absolute LCN; OFFSET/EXPECTED/NEW accept 0x hex; repeatable')
    ap.add_argument('--backup-dir', default='backup_before_patch')
    ap.add_argument('--dry-run', action='store_true', help='verify only, write nothing')
    args = ap.parse_args()

    patched = open(args.patched_mft26, 'rb').read()
    if len(patched) != args.record_size:
        raise SystemExit('patched MFT record has wrong size')
    edits = []
    for spec in args.bitmap_edit:
        parts = spec.split(':')
        if len(parts) != 4:
            raise SystemExit('bad --bitmap-edit: ' + spec)
        lcn, off, exp, new = (int(x, 0) for x in parts)
        if not (0 <= off < args.cluster_size) or not (0 <= exp <= 255 and 0 <= new <= 255):
            raise SystemExit('bad --bitmap-edit range: ' + spec)
        edits.append((lcn, off, exp, new))
    os.makedirs(args.backup_dir, exist_ok=True)
    log_path = os.path.join(args.backup_dir, 'apply_patch.log')
    log = []

    def L(s):
        log.append(str(s))
        open(log_path, 'w', encoding='utf-8').write('\n'.join(log) + '\n')
        print(s)

    drive = RawDrive(f'\\\\.\\PhysicalDrive{args.physical_drive}', write=not args.dry_run)
    try:
        mft_off = args.partition_offset + args.mft_lcn * args.cluster_size + args.record_number * args.record_size
        cur = drive.read(mft_off, args.record_size)
        sha = hashlib.sha256(cur).hexdigest()
        L(f'MFT record disk offset = {mft_off} (0x{mft_off:x})')
        L('original MFT record sha256 = ' + sha)
        if sha.lower() != args.expect_orig_mft26_sha256.lower():
            raise SystemExit('ABORT: original MFT record hash does not match --expect-orig-mft26-sha256')
        open(os.path.join(args.backup_dir, f'mft_{args.record_number}_orig.bin'), 'wb').write(cur)

        clusters = {}
        for lcn, off, exp, new in edits:
            if lcn not in clusters:
                clusters[lcn] = bytearray(drive.read(args.partition_offset + lcn * args.cluster_size, args.cluster_size))
            if clusters[lcn][off] != exp:
                raise SystemExit(f'ABORT: bitmap byte LCN {lcn} offset 0x{off:x} is 0x{clusters[lcn][off]:02x}, expected 0x{exp:02x}')
        for lcn, data in clusters.items():
            open(os.path.join(args.backup_dir, f'bitmap_lcn{lcn}_orig.bin'), 'wb').write(bytes(data))

        if args.dry_run:
            L('DRY RUN: all preconditions verified; nothing written')
            return

        drive.write(mft_off, patched)
        back = drive.read(mft_off, args.record_size)
        if back != patched:
            raise SystemExit('FAIL: MFT readback mismatch')
        L('patched MFT record written and verified, sha256 = ' + hashlib.sha256(back).hexdigest())

        for lcn, data in clusters.items():
            for lcn2, off, exp, new in edits:
                if lcn2 == lcn:
                    data[off] = new
            drive.write(args.partition_offset + lcn * args.cluster_size, bytes(data))
            back = drive.read(args.partition_offset + lcn * args.cluster_size, args.cluster_size)
            if bytes(back) != bytes(data):
                raise SystemExit('FAIL: bitmap readback mismatch')
            L(f'bitmap cluster LCN {lcn} written and verified; changed offsets: ' + ', '.join(f'0x{o:x} {e:02x}->{n:02x}' for l2, o, e, n in edits if l2 == lcn))
        L('PATCH DONE ' + time.strftime('%Y-%m-%d %H:%M:%S'))
    finally:
        drive.close()


if __name__ == '__main__':
    main()
