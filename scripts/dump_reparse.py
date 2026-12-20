import ctypes, ctypes.wintypes as wt, struct, os, sys, traceback, binascii, json

ap = argparse.ArgumentParser(description="Read-only NTFS raw dump of MFT 26 ($Extend/$Reparse) and its extension records. Run as Administrator.")
ap.add_argument("--volume", default=r"\\\\.\\F:", help="raw volume path, e.g. \\\\.\\F:")
ap.add_argument("--out", default="ntfs-dump", help="output directory")
args = ap.parse_args()
VOL = args.volume
OUT = os.path.abspath(args.out)
os.makedirs(OUT, exist_ok=True)
REPORT = os.path.join(OUT, 'report.txt')
lines = []
def P(s=''):
    lines.append(str(s))

GENERIC_READ = 0x80000000
FILE_SHARE_READ = 1; FILE_SHARE_WRITE = 2; FILE_SHARE_DELETE = 4
OPEN_EXISTING = 3
k32 = ctypes.WinDLL('kernel32', use_last_error=True)
k32.CreateFileW.restype = wt.HANDLE
k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE]
k32.ReadFile.argtypes = [wt.HANDLE, wt.LPVOID, wt.DWORD, ctypes.POINTER(wt.DWORD), wt.LPVOID]
k32.ReadFile.restype = wt.BOOL
k32.SetFilePointerEx.argtypes = [wt.HANDLE, ctypes.c_longlong, ctypes.POINTER(ctypes.c_longlong), wt.DWORD]
k32.SetFilePointerEx.restype = wt.BOOL
k32.CloseHandle.argtypes = [wt.HANDLE]

class RawVol:
    def __init__(self, path):
        self.h = k32.CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, None, OPEN_EXISTING, 0, None)
        if self.h == wt.HANDLE(-1).value or self.h is None or self.h == 0xFFFFFFFFFFFFFFFF:
            raise OSError(ctypes.get_last_error(), 'CreateFile failed')
        self.sector = 512
    def read(self, offset, length):
        # raw volume reads must be sector aligned
        start = offset - (offset % self.sector)
        end = offset + length
        end = end + ((self.sector - (end % self.sector)) % self.sector)
        buf = ctypes.create_string_buffer(end - start)
        pos = ctypes.c_longlong(start)
        if not k32.SetFilePointerEx(self.h, pos, None, 0):
            raise OSError(ctypes.get_last_error(), 'SetFilePointerEx failed')
        got = wt.DWORD(0)
        if not k32.ReadFile(self.h, buf, end - start, ctypes.byref(got), None):
            raise OSError(ctypes.get_last_error(), 'ReadFile failed')
        data = buf.raw[:got.value]
        return data[offset - start: offset - start + length]
    def close(self):
        k32.CloseHandle(self.h)

def u8(b, o): return b[o]
def u16(b, o): return struct.unpack_from('<H', b, o)[0]
def u32(b, o): return struct.unpack_from('<I', b, o)[0]
def u64(b, o): return struct.unpack_from('<Q', b, o)[0]
def i64(b, o): return struct.unpack_from('<q', b, o)[0]

TYPE_NAMES = {0x10:'$STANDARD_INFORMATION',0x20:'$ATTRIBUTE_LIST',0x30:'$FILE_NAME',0x40:'$OBJECT_ID',0x50:'$SECURITY_DESCRIPTOR',0x60:'$VOLUME_NAME',0x70:'$VOLUME_INFORMATION',0x80:'$DATA',0x90:'$INDEX_ROOT',0xA0:'$INDEX_ALLOCATION',0xB0:'$BITMAP',0xC0:'$REPARSE_POINT',0x100:'$LOGGED_UTILITY_STREAM'}

def hexdump(data, base=0, width=16):
    out=[]
    for i in range(0, len(data), width):
        chunk=data[i:i+width]
        hx=' '.join(f'{x:02x}' for x in chunk)
        asc=''.join(chr(x) if 32<=x<127 else '.' for x in chunk)
        out.append(f'{base+i:08x}  {hx:<{width*3}}  {asc}')
    return '\n'.join(out)

def decode_runs(data):
    runs=[]; pos=0; lcn=0; vcn=0
    while pos < len(data):
        h=data[pos]; pos+=1
        if h==0: break
        l=h&0x0f; o=h>>4
        if l==0 or pos+l+o>len(data):
            runs.append({'error':f'bad run header at {pos-1}'}); break
        length=int.from_bytes(data[pos:pos+l],'little'); pos+=l
        if o==0:
            runs.append({'vcn':vcn,'len':length,'lcn':None,'sparse':True}); lcn_delta=0
        else:
            raw=data[pos:pos+o]; pos+=o
            delta=int.from_bytes(raw,'little',signed=True); lcn+=delta
            runs.append({'vcn':vcn,'len':length,'lcn':lcn,'sparse':False})
        vcn+=length
    return runs

def runs_str(runs):
    parts=[]
    for r in runs:
        if 'error' in r: parts.append('ERR:'+r['error']); continue
        if r.get('sparse'): parts.append(f"VCN {r['vcn']} len {r['len']} -> SPARSE")
        else: parts.append(f"VCN {r['vcn']} len {r['len']} -> LCN {r['lcn']} (0x{r['lcn']:x})")
    return '; '.join(parts) if parts else '(none)'

def parse_record(raw, sector_size=512, label=''):
    info={'label':label,'size':len(raw),'errors':[]}
    if len(raw) < 48:
        info['errors'].append('record too short'); return info, None
    rec=bytearray(raw)
    info['magic']=bytes(rec[0:4])
    if rec[0:4] != b'FILE':
        info['errors'].append('bad magic'); return info, None
    usa_off=u16(rec,4); usa_cnt=u16(rec,6); usa_num=u16(rec,usa_off) if usa_off+2<=len(rec) else None
    info['usa_offset']=usa_off; info['usa_count']=usa_cnt; info['usa_usn']=usa_num
    fix_errors=[]
    for i in range(1, usa_cnt):
        pos=i*sector_size-2
        if pos+2>len(rec) or usa_off+2*i+2>len(rec):
            fix_errors.append(f'usa out of range i={i}'); break
        orig=bytes(rec[pos:pos+2]); repl=bytes(rec[usa_off+2*i:usa_off+2*i+2])
        if orig != bytes(rec[usa_off:usa_off+2]):
            fix_errors.append(f'sector {i} trailer {orig.hex()} != USN {bytes(rec[usa_off:usa_off+2]).hex()}')
        rec[pos:pos+2]=repl
    info['fixup_errors']=fix_errors
    info['lsn']=u64(rec,8); info['sequence']=u16(rec,16); info['link_count']=u16(rec,18)
    info['attrs_offset']=u16(rec,20); info['flags']=u16(rec,22)
    info['bytes_in_use']=u32(rec,24); info['bytes_allocated']=u32(rec,28)
    info['base_ref']=u64(rec,32); info['base_record']=info['base_ref'] & 0xFFFFFFFFFFFF; info['base_seq']=info['base_ref']>>48
    info['next_attr_id']=u16(rec,40); info['record_number']=u32(rec,44)
    attrs=[]; off=info['attrs_offset']; guard=0
    while off+4 <= len(rec) and guard<100:
        guard+=1
        t=u32(rec,off)
        if t==0xFFFFFFFF: break
        if off+16>len(rec): info['errors'].append(f'attr header truncated at {off}'); break
        length=u32(rec,off+4)
        if length<16 or off+length>len(rec): info['errors'].append(f'attr bad length {length} at {off}'); break
        nonres=rec[off+8]; nlen=rec[off+9]; noff=u16(rec,off+10); flags=u16(rec,off+12); aid=u16(rec,off+14)
        name=''
        if nlen:
            try: name=bytes(rec[off+noff:off+noff+2*nlen]).decode('utf-16le','replace')
            except Exception: name='?'
        a={'type':t,'type_name':TYPE_NAMES.get(t,hex(t)),'offset':off,'length':length,'nonresident':bool(nonres),'name':name,'flags':flags,'id':aid,'raw':bytes(rec[off:off+length])}
        if nonres:
            a['start_vcn']=u64(rec,off+16); a['last_vcn']=u64(rec,off+24)
            a['run_offset']=u16(rec,off+32); a['compression_unit']=u16(rec,off+34)
            a['allocated_size']=u64(rec,off+40); a['real_size']=u64(rec,off+48); a['initialized_size']=u64(rec,off+56)
            if a['run_offset'] and off+a['run_offset']<off+length:
                a['runs']=decode_runs(bytes(rec[off+a['run_offset']:off+length]))
            else:
                a['runs']=[]
            a['mapping_pairs_hex']=bytes(rec[off+a['run_offset']:off+length]).hex() if a['run_offset'] else ''
        else:
            vlen=u32(rec,off+16); voff=u16(rec,off+20)
            a['value_length']=vlen; a['value_offset']=voff; a['indexed_flag']=rec[off+22]
            a['value']=bytes(rec[off+voff:off+voff+vlen]) if voff+vlen<=length else b''
        attrs.append(a); off+=length
    info['attrs']=attrs
    return info, bytes(rec)

def parse_attrlist(val):
    out=[]; pos=0
    while pos+26<=len(val):
        t=u32(val,pos); length=u16(val,pos+4); nlen=u8(val,pos+6); noff=u8(val,pos+7)
        if length<26 or pos+length>len(val):
            out.append({'error':f'bad entry length {length} at {pos}'}); break
        start_vcn=u64(val,pos+8); ref=u64(val,pos+16); aid=u16(val,pos+24)
        name=''
        if nlen:
            name=val[pos+noff:pos+noff+2*nlen].decode('utf-16le','replace')
        out.append({'type':t,'type_name':TYPE_NAMES.get(t,hex(t)),'length':length,'name':name,'start_vcn':start_vcn,'base_record':ref & 0xFFFFFFFFFFFF,'base_seq':ref>>48,'attr_id':aid,'raw':val[pos:pos+length].hex()})
        pos+=length
    return out

def parse_index_entries(buf, start, total, limit=200):
    entries=[]; pos=start; end=min(len(buf), start+total)
    n=0
    while pos+16<=end and n<limit:
        n+=1
        mref=u64(buf,pos); length=u16(buf,pos+8); klen=u16(buf,pos+10); flags=u16(buf,pos+12)
        if length<16:
            entries.append({'error':f'bad entry length {length} at {pos}'}); break
        key=buf[pos+16:pos+16+klen]
        e={'mref':mref,'mref_record':mref & 0xFFFFFFFFFFFF,'mref_seq':mref>>48,'length':length,'key_len':klen,'flags':flags,'key_hex':key.hex()}
        if len(key)>=12:
            r=u64(key,4); e['key_ref']=r; e['key_ref_record']=r & 0xFFFFFFFFFFFF; e['key_ref_seq']=r>>48
            if len(key)>=16: e['key_unknown_u32']=u32(key,12)
        entries.append(e)
        if flags & 2: break
        pos+=length
    return entries

def parse_index_root(val):
    if len(val)<32: return {'error':'too short','hex':val.hex()}
    d={'indexed_attr_type':hex(u32(val,0)),'collation_rule':hex(u32(val,4)),'index_alloc_entry_size':u32(val,8),'clusters_per_index_record':val[12],'reserved':val[13:16].hex(),
       'first_entry_offset':u32(val,16),'total_entry_size':u32(val,20),'allocated_size':u32(val,24),'index_flags':hex(u32(val,28))}
    start=16+d['first_entry_offset']; d['entries']=parse_index_entries(val,start,d['total_entry_size'])
    return d

def parse_indx(block, sector_size=512):
    if block[0:4]!=b'INDX': return {'error':'bad magic '+block[0:4].hex()}
    usa_off=u16(block,4); usa_cnt=u16(block,6); rec=bytearray(block)
    fix=[]
    for i in range(1,usa_cnt):
        pos=i*sector_size-2
        if pos+2>len(rec) or usa_off+2*i+2>len(rec): fix.append('usa oob'); break
        if bytes(rec[pos:pos+2]) != bytes(rec[usa_off:usa_off+2]): fix.append(f'sector{i} trailer mismatch')
        rec[pos:pos+2]=rec[usa_off+2*i:usa_off+2*i+2]
    d={'magic':'INDX','usa_offset':usa_off,'usa_count':usa_cnt,'fixup_errors':fix,'lsn':u64(rec,8),'vcn':u64(rec,16),
       'first_entry_offset':u32(rec,24),'total_entry_size':u32(rec,28),'allocated_size':u32(rec,32),'index_flags':hex(u32(rec,36))}
    d['entries']=parse_index_entries(rec,24+d['first_entry_offset'],d['total_entry_size'])
    return d

def stream_read(vol, runs, cluster_size, offset, length):
    out=bytearray(); remaining=length; cur=offset
    while remaining>0:
        vcn=cur//cluster_size; in_cl=cur%cluster_size
        found=None
        for r in runs:
            if r.get('sparse'): 
                if r['vcn']<=vcn<r['vcn']+r['len']: found=('sparse',r); break
            elif r['vcn']<=vcn<r['vcn']+r['len']: found=('run',r); break
        if not found: raise ValueError(f'vcn {vcn} not in runs')
        kind,r=found
        avail=(r['vcn']+r['len']-vcn)*cluster_size - in_cl
        take=min(remaining,avail)
        if kind=='sparse': out+=b'\0'*take
        else:
            lcn=r['lcn']+(vcn-r['vcn'])
            out+=vol.read(lcn*cluster_size+in_cl, take)
        cur+=take; remaining-=take
    return bytes(out)

def fmt_attr(a, indent='  '):
    base=f"{indent}type=0x{a['type']:x} {a['type_name']} name='{a['name']}' id={a['id']} off=0x{a['offset']:x} len=0x{a['length']:x} flags=0x{a['flags']:x} {'NONRESIDENT' if a['nonresident'] else 'resident'}"
    out=[base]
    if a['nonresident']:
        out.append(f"{indent}  start_vcn={a['start_vcn']} last_vcn={a['last_vcn']} allocated={a['allocated_size']} real={a['real_size']} init={a['initialized_size']} run_off=0x{a['run_offset']:x} comp_unit={a['compression_unit']}")
        out.append(f"{indent}  runs: {runs_str(a.get('runs',[]))}")
        out.append(f"{indent}  mapping_pairs_hex: {a.get('mapping_pairs_hex','')[:200]}")
    else:
        out.append(f"{indent}  value_len={a['value_length']} value_off=0x{a['value_offset']:x} indexed_flag={a.get('indexed_flag')}")
    return out

try:
    P('=== NTFS READ-ONLY RAW DUMP ===')
    P('volume: '+VOL+'  time: '+__import__('datetime').datetime.now().isoformat())
    vol=RawVol(VOL)
    boot=vol.read(0,512)
    with open(os.path.join(OUT,'boot_sector.bin'),'wb') as f: f.write(boot)
    P('--- Boot sector (first 512 bytes) ---')
    P(hexdump(boot[:128]))
    oem=boot[3:11]
    bps=u16(boot,11); spc=boot[13]; cs=bps*spc; total_sectors=u64(boot,40); mft_lcn=u64(boot,48); mftmirr_lcn=u64(boot,56)
    rsv=struct.unpack_from('<b',boot,64)[0]; rec_size=rsv*cs if rsv>0 else 1<<(-rsv)
    P(f'OEM="{oem}" bytes_per_sector={bps} sectors_per_cluster={spc} cluster_size={cs} total_sectors={total_sectors} ({total_sectors*bps} bytes)')
    P(f'MFT LCN={mft_lcn} (0x{mft_lcn:x}) MFTMirr LCN={mftmirr_lcn} (0x{mftmirr_lcn:x}) clusters_per_mft_record_raw={rsv} mft_record_size={rec_size}')
    P(f'volume serial={u64(boot,72):016x}')

    # record 0 to get $MFT data runs
    raw0=vol.read(mft_lcn*cs, rec_size)
    info0,_=parse_record(raw0,bps,'MFT#0')
    mft_runs=[]
    for a in info0.get('attrs',[]):
        if a['type']==0x80 and a['name']=='' and a['nonresident']:
            mft_runs=a['runs']; P('--- $MFT $DATA runs (from record 0) ---'); P(runs_str(mft_runs))
    if not mft_runs:
        mft_runs=[{'vcn':0,'len':max(1,total_sectors//spc),'lcn':mft_lcn,'sparse':False}]
        P('WARN: no $MFT $DATA runs parsed; fallback single run from LCN')

    def read_mft_record(n):
        raw=stream_read(vol,mft_runs,cs,n*rec_size,rec_size)
        return raw

    def dump_record(n, tag, dump_blocks=True):
        raw=read_mft_record(n)
        info,fixed=parse_record(raw,bps,tag)
        with open(os.path.join(OUT,f'mft_{n}_raw.bin'),'wb') as f: f.write(raw)
        with open(os.path.join(OUT,f'mft_{n}_raw.txt'),'w',encoding='utf-8') as f: f.write(hexdump(raw)+'\n')
        P(f'===== MFT record {n} ({tag}) =====')
        P(f"magic={info.get('magic')} seq={info.get('sequence')} link_count={info.get('link_count')} flags=0x{info.get('flags',0):x} attrs_off=0x{info.get('attrs_offset',0):x} bytes_in_use={info.get('bytes_in_use')} bytes_allocated={info.get('bytes_allocated')} base_ref=0x{info.get('base_ref',0):x} (base_record={info.get('base_record')} base_seq={info.get('base_seq')}) next_attr_id={info.get('next_attr_id')} record_number={info.get('record_number')}")
        P(f"usa_offset={info.get('usa_offset')} usa_count={info.get('usa_count')} usa_usn={info.get('usa_usn')} fixup_errors={info.get('fixup_errors')} errors={info.get('errors')}")
        for a in info.get('attrs',[]):
            for l in fmt_attr(a): P(l)
            if a['type']==0x30 and not a['nonresident'] and len(a['value'])>=66:
                v=a['value']; nl=v[64]; ns=v[65]; nm=v[66:66+2*nl].decode('utf-16le','replace')
                P(f"    FILE_NAME: parent_ref=0x{u64(v,0):x} (parent_record={u64(v,0)&0xFFFFFFFFFFFF}) namespace={ns} name='{nm}'")
            if a['type']==0x20:
                val=a.get('value') if not a['nonresident'] else stream_read(vol,a['runs'],cs,0,a['real_size'])
                if val is None: val=b''
                P(f"    ATTRIBUTE_LIST value_len={len(val)}")
                al=parse_attrlist(val)
                for e in al:
                    if 'error' in e: P('      AL ERR '+e['error'])
                    else: P(f"      AL: type=0x{e['type']:x} {e['type_name']} name='{e['name']}' start_vcn={e['start_vcn']} base_record={e['base_record']} base_seq={e['base_seq']} attr_id={e['attr_id']} len={e['length']}")
                info['attrlist']=al
            if a['type']==0x90 and not a['nonresident']:
                ir=parse_index_root(a['value'])
                P(f"    INDEX_ROOT parsed: {json.dumps({k:v for k,v in ir.items() if k!='entries'},ensure_ascii=False)}")
                for e in ir.get('entries',[]):
                    if 'error' in e: P('      IR ERR '+e['error'])
                    else: P(f"      IR entry: mref=0x{e['mref']:x} (rec={e['mref_record']} seq={e['mref_seq']}) len={e['length']} key_len={e['key_len']} flags=0x{e['flags']:x} key_ref={e.get('key_ref_record')} key_ref_seq={e.get('key_ref_seq')} key_hex={e['key_hex'][:160]}")
                info['index_root']=ir
            if a['type']==0xB0 and not a['nonresident']:
                P(f"    resident BITMAP value hex: {a['value'].hex()}")
            if dump_blocks and a['type']==0xA0 and a['nonresident'] and a.get('runs'):
                total_clusters=sum(r['len'] for r in a['runs'] if not r.get('sparse'))
                P(f"    INDEX_ALLOCATION blocks: attr start_vcn={a['start_vcn']} last_vcn={a['last_vcn']} total_clusters={total_clusters} block_size_guess={cs}")
                for r in a['runs']:
                    if r.get('sparse'): continue
                    for j in range(r['len']):
                        lcn=r['lcn']+j; vcn=r['vcn']+j
                        block=vol.read(lcn*cs,cs)
                        d=parse_indx(block,bps)
                        if 'error' in d:
                            P(f"      block VCN={vcn} LCN={lcn}: {d['error']}")
                        else:
                            P(f"      block VCN={d['vcn']} LCN={lcn}: usa_cnt={d['usa_count']} fixup_errors={d['fixup_errors']} first_entry_off={d['first_entry_offset']} total_entry_size={d['total_entry_size']} alloc_size={d['allocated_size']} index_flags={d['index_flags']}")
                            for e in d.get('entries',[]):
                                if 'error' in e: P('        INDX ERR '+e['error'])
                                else: P(f"        INDX entry: mref=0x{e['mref']:x} (rec={e['mref_record']} seq={e['mref_seq']}) len={e['length']} key_len={e['key_len']} flags=0x{e['flags']:x} key_ref={e.get('key_ref_record')} key_ref_seq={e.get('key_ref_seq')} key_hex={e['key_hex'][:160]}")
                        with open(os.path.join(OUT,f'indx_vcn{vcn}_lcn{lcn}.bin'),'wb') as f: f.write(block)
        return info

    info26=dump_record(26,'$Extend/$Reparse')
    ext=set()
    for e in info26.get('attrlist',[]):
        if 'error' not in e and e['base_record']!=26 and e['base_record']>0:
            ext.add(e['base_record'])
    P('')
    P('=== external MFT records referenced by ATTRIBUTE_LIST: '+str(sorted(ext))+' ===')
    for n in sorted(ext):
        try:
            dump_record(n,f'extension referenced by 26')
        except Exception as ex:
            P(f'ERROR dumping external record {n}: {ex}')
    vol.close()
    P('')
    P('DONE')
except Exception as e:
    P('FATAL: '+repr(e))
    P(traceback.format_exc())
finally:
    with open(REPORT,'w',encoding='utf-8') as f:
        f.write('\n'.join(lines)+'\n')
