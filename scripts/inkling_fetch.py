import os, json, hashlib, subprocess, urllib.request, time, pathlib, sys
os.umask(0o077)
base=pathlib.Path.home()/'Models'
def pressure():
    if subprocess.check_output(['sysctl','-n','kern.memorystatus_vm_pressure_level']).strip()!=b'1':
        sys.exit('STOP: memory pressure')
def get(url,start=0):
    req=urllib.request.Request(url,headers={'Range':f'bytes={start}-'} if start else {})
    r=urllib.request.urlopen(req,timeout=60)
    if start and not r.headers.get('Content-Range','').startswith(f'bytes {start}-'):
        r.close()
        raise ValueError('bad resume')
    return r
def fetch(repo,rev,folder,files):
    base.mkdir(mode=0o700,exist_ok=True)
    folder=base/folder
    folder.mkdir(exist_ok=True)
    for attempt in range(10):
        try:
            with get(f'https://huggingface.co/api/models/{repo}/revision/{rev}?blobs=true') as r:
                data=json.load(r)
            break
        except Exception as e:
            print(type(e).__name__,flush=True)
            time.sleep(2)
    else:sys.exit('metadata unavailable')
    if data['sha']!=rev:sys.exit('revision mismatch')
    for name in files:
        entry=next(x for x in data['siblings'] if x['rfilename']==name)
        length=entry['size']
        dst=folder/name
        dst.parent.mkdir(exist_ok=True)
        part=dst.with_suffix(dst.suffix+'.part')
        if dst.is_symlink() or part.is_symlink():sys.exit('unexpected symlink: '+name)
        if not dst.exists():
            for attempt in range(20):
                pressure()
                start=part.stat().st_size if part.exists() else 0
                if start==length:break
                if start>length:sys.exit('oversized partial file: '+name)
                try:
                    with get(f'https://huggingface.co/{repo}/resolve/{rev}/{name}',start) as r,part.open('ab') as out:
                        while True:
                            b=r.read(1024*1024)
                            if not b:break
                            if out.tell()+len(b)>length:sys.exit('invalid length')
                            out.write(b)
                            if out.tell()//33554432!=(out.tell()-len(b))//33554432:pressure()
                except Exception as e:
                    print(name,start,type(e).__name__,getattr(e,'code',''),flush=True)
                    time.sleep(2)
        src=dst if dst.exists() else part
        if not src.is_file() or src.stat().st_size!=length:sys.exit('incomplete file: '+name)
        h=hashlib.sha256() if 'lfs' in entry else hashlib.sha1(f'blob {length}\0'.encode())
        with src.open('rb') as f:
            for i,b in enumerate(iter(lambda:f.read(1024*1024),b'')):
                if i%64==0:pressure()
                h.update(b)
        if h.hexdigest()!=entry.get('lfs',{}).get('sha256',entry['blobId']):sys.exit('checksum mismatch: '+name)
        if src==part:
            os.link(part,dst)
            part.unlink()
        print(name,length,h.hexdigest(),flush=True)
if len(sys.argv)!=2 or sys.argv[1] not in ('qwen38','base','adapter','zun-base'):
    sys.exit('usage: python3 -I scripts/inkling_fetch.py qwen38|base|zun-base|adapter')
if sys.argv[1]=='qwen38':
    model='Qwen3.8-27B-Uncensored-OptiQ-4bit'
    shards=[f'model-{i:05d}-of-00004.safetensors' for i in range(1,5)]
    files=['config.json','generation_config.json','kv_config.json','chat_template.jinja','tokenizer_config.json','tokenizer.json','optiq/metadata.json','optiq/mtp.safetensors',*shards,'model.safetensors.index.json']
    fetch('mlx-community/'+model,'815f8e8231aea0300803d43964a94915e16329a0',model,files)
    root=base/model
    index=json.loads((root/files[-1]).read_text())['weight_map']
    assert set(index.values())==set(shards)
    for name in shards+['optiq/mtp.safetensors']:
        pressure()
        with (root/name).open('rb') as f:
            size=int.from_bytes(f.read(8),'little')
            assert 0<size<64*1024*1024
            h=json.loads(f.read(size))
            h.pop('__metadata__',None)
            assert h
            if name in shards:assert set(h)=={k for k,v in index.items() if v==name}
            last=0
            for start,end in sorted(v['data_offsets'] for v in h.values()):
                assert start==last and end>=start
                last=end
            assert last+8+size==(root/name).stat().st_size
            print(name,len(h),'tensors verified',flush=True)
    print('Verified',len(files),'files',sum((root/name).stat().st_size for name in files),'bytes')
elif sys.argv[1] in ('base','zun-base'):
    files=['config.json','model.safetensors','tokenizer.json','LICENSE']
    if sys.argv[1]=='base':
        files.extend(['speculator/config.json','speculator/shapes.json','speculator/model.safetensors'])
    fetch('trymirai/Inkling-2-Mini-M','24a59330a7ca7a67bd88d061a6f1e48f4209c387','Inkling-2-Mini-M',files)
else:
    fetch('OpenUncensored/Inkling-2-Mini-Uncensored-LoRA','b328f8112173024d0f097aba1ea09e5f475ca7f9','Inkling-2-Mini-Uncensored-LoRA',['adapter_config.json','adapter_model.safetensors'])
