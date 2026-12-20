#!/usr/bin/env python3
"""Build a repaired 1024-byte MFT record 26 ($Extend/$Reparse) from a raw dump.

This handles ONE specific structural defect:
  * $ATTRIBUTE_LIST is resident and has 7 entries.
  * The base MFT record contains two duplicate attributes that overlap the real
    attributes stored in an extension record:
        - $INDEX_ALLOCATION:$R  id=3  non-resident, lowest VCN 0 (empty shell)
        - $BITMAP:$R            id=4  resident, all zero bytes
  * The real $INDEX_ALLOCATION:$R and $BITMAP:$R live in an extension record
    referenced by $ATTRIBUTE_LIST (base_record != 26).

The script only writes an output file. It never opens a disk or volume.
"""
import argparse
import hashlib
import os
import struct
import sys


def u16(b, o):
    return struct.unpack_from('<H', b, o)[0]


def u32(b, o):
    return struct.unpack_from('<I', b, o)[0]


def u64(b, o):
    return struct.unpack_from('<Q', b, o)[0]


def apply_fixup(raw, sector=512):
    rec = bytearray(raw)
    usa_off, usa_cnt = u16(rec, 4), u16(rec, 6)
    usn = bytes(rec[usa_off:usa_off + 2])
    for i in range(1, usa_cnt):
        pos = i * sector - 2
        if bytes(rec[pos:pos + 2]) != usn:
            raise ValueError(f'sector {i} trailer mismatch')
        rec[pos:pos + 2] = rec[usa_off + 2 * i:usa_off + 2 * i + 2]
    return bytes(rec), usn


def protect_fixup(logical, usn, sector=512):
    rec = bytearray(logical)
    usa_off, usa_cnt = u16(rec, 4), u16(rec, 6)
    rec[usa_off:usa_off + 2] = struct.pack('<H', usn)
    for i in range(1, usa_cnt):
        pos = i * sector - 2
        orig = bytes(rec[pos:pos + 2])
        rec[usa_off + 2 * i:usa_off + 2 * i + 2] = orig
        rec[pos:pos + 2] = struct.pack('<H', usn)
    return bytes(rec)


def parse_attrs(rec):
    attrs = []
    off = u16(rec, 0x14)
    end_marker = None
    while off + 4 <= len(rec):
        t = u32(rec, off)
        if t == 0xFFFFFFFF:
            end_marker = off
            break
        if off + 16 > len(rec):
            raise ValueError('truncated attribute header')
        ln = u32(rec, off + 4)
        if ln < 16 or off + ln > len(rec):
            raise ValueError(f'bad attribute length {ln} at 0x{off:x}')
        nr = rec[off + 8]
        nlen = rec[off + 9]
        noff = u16(rec, off + 10)
        name = bytes(rec[off + noff:off + noff + 2 * nlen]).decode('utf-16le') if nlen else ''
        a = {'off': off, 'len': ln, 'type': t, 'nr': bool(nr), 'name': name, 'id': u16(rec, off + 14)}
        if not nr:
            vlen = u32(rec, off + 16)
            voff = u16(rec, off + 20)
            a['value_len'] = vlen
            a['value_off'] = voff
            a['value'] = bytes(rec[off + voff:off + voff + vlen])
        else:
            a['start_vcn'] = u64(rec, off + 16)
            a['last_vcn'] = u64(rec, off + 24)
            a['alloc'] = u64(rec, off + 40)
        attrs.append(a)
        off += ln
    if end_marker is None:
        raise ValueError('END marker not found')
    return attrs, end_marker


def parse_attrlist(val):
    out = []
    p = 0
    while p + 26 <= len(val):
        ln = u16(val, p + 4)
        if ln < 26 or p + ln > len(val):
            raise ValueError(f'bad attribute-list entry at {p}')
        t = u32(val, p)
        nlen = val[p + 6]
        noff = val[p + 7]
        name = val[p + noff:p + noff + 2 * nlen].decode('utf-16le') if nlen else ''
        ref = u64(val, p + 16)
        out.append({'raw': bytes(val[p:p + ln]), 'type': t, 'name': name,
                    'start_vcn': u64(val, p + 8), 'base_record': ref & 0xFFFFFFFFFFFF,
                    'base_seq': ref >> 48, 'attr_id': u16(val, p + 24)})
        p += ln
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--input', required=True, help='raw 1024-byte MFT 26 record (e.g. mft_26_raw.bin)')
    ap.add_argument('--output', required=True, help='patched 1024-byte MFT 26 record to write')
    ap.add_argument('--report', default=None, help='optional text report path')
    args = ap.parse_args()

    raw = open(args.input, 'rb').read()
    if len(raw) != 1024 or raw[:4] != b'FILE':
        raise SystemExit('input is not a 1024-byte FILE record')
    logical, old_usn = apply_fixup(raw)
    if u16(logical, 0x10) != 1 or u32(logical, 0x2c) != 26:
        raise SystemExit('input is not MFT record 26 sequence 1')
    attrs, end_off = parse_attrs(logical)
    end8 = bytes(logical[end_off:end_off + 8])
    al = next((a for a in attrs if a['type'] == 0x20), None)
    if al is None or al['nr']:
        raise SystemExit('resident $ATTRIBUTE_LIST not found')
    entries = parse_attrlist(al['value'])
    if len(entries) != 7:
        raise SystemExit(f'expected 7 attribute-list entries, got {len(entries)}')

    def is_bad(e):
        return (e['base_record'] == 26 and e['base_seq'] == 1 and e['name'] == '$R' and
                ((e['type'] == 0xA0 and e['attr_id'] == 3 and e['start_vcn'] == 0) or
                 (e['type'] == 0xB0 and e['attr_id'] == 4 and e['start_vcn'] == 0)))

    removed_entries = [e for e in entries if is_bad(e)]
    kept_entries = [e for e in entries if not is_bad(e)]
    if len(removed_entries) != 2 or len(kept_entries) != 5:
        raise SystemExit('attribute list does not match the expected duplicate-extent pattern')

    def is_bad_attr(a):
        if a['name'] != '$R':
            return False
        if a['type'] == 0xA0 and a['id'] == 3 and a['nr'] and a['start_vcn'] == 0:
            return True
        if a['type'] == 0xB0 and a['id'] == 4 and not a['nr'] and a['value'] == b'\0' * 8:
            return True
        return False

    bad_attrs = [a for a in attrs if is_bad_attr(a)]
    if len(bad_attrs) != 2:
        raise SystemExit('base record does not contain the expected two duplicate attributes')

    new_val = b''.join(e['raw'] for e in kept_entries)
    new = bytearray(1024)
    new[:0x38] = logical[:0x38]
    out_off = 0x38
    for a in attrs:
        if is_bad_attr(a):
            continue
        data = bytearray(logical[a['off']:a['off'] + a['len']])
        if a['type'] == 0x20:
            data = data[:0x18] + new_val
            struct.pack_into('<I', data, 4, len(data))
            struct.pack_into('<I', data, 16, len(new_val))
        new[out_off:out_off + len(data)] = data
        out_off += len(data)
    new[out_off:out_off + 8] = end8
    out_off += 8
    struct.pack_into('<I', new, 0x18, out_off)
    new_usn = (old_usn_value := struct.unpack('<H', old_usn)[0]) + 1 & 0xFFFF
    disk = protect_fixup(new, new_usn)

    # self-verification round trip
    chk, usn2 = apply_fixup(disk)
    attrs2, end2 = parse_attrs(chk)
    al2 = next(a for a in attrs2 if a['type'] == 0x20)
    entries2 = parse_attrlist(al2['value'])
    if len(entries2) != 5 or any(is_bad_attr(a) for a in attrs2):
        raise SystemExit('self-check failed')
    if [hex(a['type']) for a in attrs2] != ['0x10', '0x20', '0x30', '0x90']:
        raise SystemExit('self-check: unexpected remaining attributes')

    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    open(args.output, 'wb').write(disk)
    sha = hashlib.sha256(disk).hexdigest()
    lines = [
        f'input_sha256={hashlib.sha256(raw).hexdigest()}',
        f'output_sha256={sha}',
        f'bytes_in_use=0x{out_off:x}',
        f'usn=0x{new_usn:04x}',
        'kept attribute-list entries:',
    ] + [f"  type=0x{e['type']:x} name={e['name']!r} base={e['base_record']} seq={e['base_seq']} id={e['attr_id']}" for e in entries2]
    text = '\n'.join(lines) + '\n'
    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        open(args.report, 'w', encoding='utf-8').write(text)
    sys.stdout.write(text)


if __name__ == '__main__':
    main()
