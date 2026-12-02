"""Risk-only pretrained dense inference. No optimization, fine-tuning or fusion."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import time
import zipfile

MODEL='BAAI/bge-base-en-v1.5'
REVISION='a5beb1e3e68b9ab74eb54cfd186867f64f240e1a'


def chunks(ids,size):
    if size<1:raise ValueError('Chunk size must be positive')
    return [ids[i:i+size] for i in range(0,len(ids),size)]


def normalize_mean(vectors,lengths):
    if not vectors or len(vectors)!=len(lengths) or any(w<=0 for w in lengths):raise ValueError('Invalid chunk vectors/lengths')
    if any(len(v)!=len(vectors[0]) for v in vectors):raise ValueError('Inconsistent vector dimensions')
    mean=[sum(v[i]*w for v,w in zip(vectors,lengths))/sum(lengths) for i in range(len(vectors[0]))]
    norm=math.sqrt(sum(v*v for v in mean))
    if not math.isfinite(norm) or norm==0:raise ValueError('Nonfinite or zero document vector')
    return [v/norm for v in mean]


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--manifest',type=Path,required=True)
    p.add_argument('--risk-zip',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--batch-size',type=int,default=32)
    p.add_argument('--chunk-tokens',type=int,default=480)
    p.add_argument('--limit',type=int,default=0,help='Smoke-test subset only; zero means full manifest')
    p.add_argument('--target-gvkey',type=int,default=7343)
    p.add_argument('--device',choices=['cuda','cpu'],default='cuda')
    a=p.parse_args()
    if not 1<=a.chunk_tokens<=510 or a.batch_size<1 or a.limit<0:p.error('Invalid chunk size, batch size or limit')
    import numpy as np
    import torch
    import transformers
    from transformers import AutoModel,AutoTokenizer
    if a.device=='cuda' and not torch.cuda.is_available():raise RuntimeError('CUDA GPU unavailable; refusing silent CPU fallback')
    records=[json.loads(line) for line in a.manifest.read_text().splitlines() if line.strip()]
    if a.limit:records=records[:a.limit]
    if not records:raise ValueError('Empty manifest')
    if any(r['section']!='risk' for r in records) or len({(r['year'],r['gvkey']) for r in records})!=len(records):raise ValueError('Manifest must contain unique Risk company-years')
    a.output.mkdir(parents=True,exist_ok=True)
    config=dict(model=MODEL,revision=REVISION,section='risk',manifest_sha256=hashlib.sha256(a.manifest.read_bytes()).hexdigest(),chunk_tokens=a.chunk_tokens,overlap=0,pooling='normalized CLS per chunk; content-token-weighted mean; document L2 normalization',instruction='none; symmetric company-to-company comparison',limit=a.limit,records=len(records),batch_size=a.batch_size,device=a.device)
    identity=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()
    config_file=a.output/'config.json'
    if config_file.exists() and json.loads(config_file.read_text())!=config:raise ValueError('Output configuration differs; use a new output directory')
    config_file.write_text(json.dumps(config,indent=2)+'\n')
    tokenizer=AutoTokenizer.from_pretrained(MODEL,revision=REVISION,trust_remote_code=False)
    model=AutoModel.from_pretrained(MODEL,revision=REVISION,trust_remote_code=False,use_safetensors=True).to(a.device).eval()
    db=sqlite3.connect(a.output/'risk_dense.sqlite')
    db.execute('CREATE TABLE IF NOT EXISTS vectors(year INTEGER,gvkey INTEGER,adsh TEXT,filed TEXT,sha256 TEXT,chunks INTEGER,tokens INTEGER,vector BLOB,run_id TEXT,PRIMARY KEY(year,gvkey))')
    start=time.time()
    with zipfile.ZipFile(a.risk_zip) as archive:
        lookup={}
        for name in archive.namelist():
            if name.endswith('.txt'):
                stem=Path(name).stem
                if stem in lookup:raise ValueError('Duplicate accession in Risk ZIP: '+stem)
                lookup[stem]=name
        for index,r in enumerate(records,1):
            prior=db.execute('SELECT run_id,sha256 FROM vectors WHERE year=? AND gvkey=?',(r['year'],r['gvkey'])).fetchone()
            if prior:
                if prior!=(identity,r['sha256']):raise ValueError('Checkpoint mismatch')
                continue
            raw=archive.read(lookup[r['adsh']])
            if hashlib.sha256(raw).hexdigest()!=r['sha256']:raise ValueError('Source hash mismatch: '+r['adsh'])
            text=raw.decode('utf-8-sig',errors='replace')
            ids=tokenizer(text,add_special_tokens=False,truncation=False,verbose=False)['input_ids']
            blocks=chunks(ids,a.chunk_tokens)
            if not blocks:raise ValueError('Empty tokenized text')
            vectors=[]
            for offset in range(0,len(blocks),a.batch_size):
                group=blocks[offset:offset+a.batch_size]
                prepared=[tokenizer.prepare_for_model(b,add_special_tokens=True,truncation=False,return_attention_mask=True) for b in group]
                batch=tokenizer.pad(prepared,padding=True,return_tensors='pt').to(a.device)
                with torch.inference_mode():
                    # Float32 inference avoids cross-GPU mixed-precision differences in the first baseline.
                    out=model(**batch).last_hidden_state[:,0,:].float()
                    out=torch.nn.functional.normalize(out,p=2,dim=1)
                vectors.extend(out.cpu().tolist())
            vector=np.asarray(normalize_mean(vectors,[len(b) for b in blocks]),dtype='<f4')
            db.execute('INSERT INTO vectors VALUES (?,?,?,?,?,?,?,?,?)',(r['year'],r['gvkey'],r['adsh'],r['filed'],r['sha256'],len(blocks),len(ids),vector.tobytes(),identity));db.commit()
            if index%25==0 or index==len(records):print(json.dumps(dict(done=index,total=len(records),elapsed_seconds=round(time.time()-start))),flush=True)
    rows=db.execute('SELECT year,gvkey,adsh,filed,chunks,tokens,vector FROM vectors ORDER BY year,gvkey').fetchall()
    if len(rows)!=len(records):raise ValueError('Incomplete output cohort')
    labels={(r['year'],r['gvkey']):r for r in records};rankings=[]
    for year in sorted({r[0] for r in rows}):
        cohort=[r for r in rows if r[0]==year];focal=next((r for r in cohort if r[1]==a.target_gvkey),None)
        if not focal:continue
        target=np.frombuffer(focal[6],dtype='<f4');scores=[]
        for r in cohort:
            if r[1]!=a.target_gvkey:scores.append((float(target@np.frombuffer(r[6],dtype='<f4')),r[1],r[2],r[3]))
        scores.sort(key=lambda v:(-v[0],v[1]))
        rankings.append(dict(year=year,gvkey=a.target_gvkey,candidates=len(scores),peers=[dict(rank=i,gvkey=g,name=labels[year,g].get('name'),score=s,adsh=adsh,filed=filed) for i,(s,g,adsh,filed) in enumerate(scores[:10],1)]))
    (a.output/'target_top10.json').write_text(json.dumps(rankings,indent=2)+'\n')
    report=dict(config=config,run_id=identity,completed=True,documents=len(rows),dimensions=len(np.frombuffer(rows[0][6],dtype='<f4')),chunks=sum(r[4] for r in rows),tokens=sum(r[5] for r in rows),elapsed_seconds=time.time()-start,torch=torch.__version__,transformers=transformers.__version__,numpy=np.__version__,gpu=torch.cuda.get_device_name(0) if a.device=='cuda' else None,status='risk_only_single_embedding_no_fusion_descriptive_not_finetuned',caveat='Pretrained checkpoint knowledge may postdate historical filings. No predictive evaluation or point-in-time claim.')
    (a.output/'audit.json').write_text(json.dumps(report,indent=2)+'\n');db.close()
    print(json.dumps(dict(completed=True,documents=len(rows),output=str(a.output))),flush=True)

if __name__=='__main__':main()
