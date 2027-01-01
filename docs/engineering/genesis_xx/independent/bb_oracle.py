"""Independent device-day bitmap event accounting from source parquet, no implementation scorer/labels."""
from pathlib import Path
import sys,hashlib,json,time,resource
import pyarrow as pa,pyarrow.compute as pc,pyarrow.parquet as pq
import numpy as np
H=Path(__file__).parent
def check(cache,ledger,receipt,part,startday):
 s=json.loads(receipt.read_text());raw=[]
 for i in range(14):
  nm=f'2025-{startday[0]:02}-{startday[1]+i:02}';p=cache/(nm+'.parquet');mf=json.loads((cache/(nm+'.json')).read_text())
  assert hashlib.file_digest(p.open('rb'),'sha256').hexdigest()==mf['parquet_sha256']
  t=pq.read_table(p,columns=['serial_number','model','failure'],use_threads=False);assert len(t)==mf['rows']
  raw.append(t.append_column('day',pa.array(np.full(len(t),i,np.int8))))
 t=pa.concat_tables(raw);del raw
 sn=pc.dictionary_encode(t['serial_number']).combine_chunks().indices.to_numpy();md=pc.dictionary_encode(t['model']).combine_chunks().indices.to_numpy();day=t['day'].to_numpy();y=t['failure'].to_numpy();perm=np.lexsort((day,sn)); sn,md,day,y=(a[perm] for a in (sn,md,day,y));del t,perm
 assert not ((sn[1:]==sn[:-1]) & (day[1:]==day[:-1])).any()
 # Native index changes at any model transition; same contractual definition, independently implemented bitmap for future data.
 id=np.r_[1,((sn[1:]!=sn[:-1]) | (md[1:]!=md[:-1])).astype(np.int32)].cumsum()-1;N=id[-1]+1
 obs=np.zeros((N,14),np.bool_); obs[id,day]=True
 event=np.zeros((N,14),np.bool_); event[id[y!=0],day[y!=0]]=True
 fd=np.where(event.any(axis=1),event.argmax(axis=1),255)
 mask=(day<11) & (day<fd[id]);ids=id[mask];dy=day[mask].astype(np.int32);span=fd[ids]-dy;pos=(span>=1)&(span<=3)
 complete=obs[ids,dy+1]&obs[ids,dy+2]&obs[ids,dy+3];lbl=np.where(pos,1,np.where(complete,0,-1))
 assert np.unique(ids[pos]).size==s['eligible_events'] and (fd!=255).sum()==s['all_events']
 assert [(lbl==i).sum() for i in (-1,0,1)]==s['origin_labels']
 methods={}
 eventlist=np.sort(np.flatnonzero(fd!=255))
 hitvec={}
 for k,m in s['methods'].items():
  a=np.load(ledger/(part+'_'+k+'.npy'));assert len(a)==len(set(a)); issued=dy[a];p=a[lbl[a]==1]; hits,first=np.unique(ids[p],return_index=True)
  lead=[int(np.count_nonzero(span[p][first]==v)) for v in (1,2,3)]
  got=dict(issued=len(a),known_false=int((lbl[a]==0).sum()),unresolved=int((lbl[a]==-1).sum()),unique_hits=len(hits),duplicate_positive=len(p)-len(hits),all_events=len(eventlist),lead_days=lead)
  for ky,v in got.items():assert v==m[ky],(k,ky,v,m[ky])
  assert m['unconditional_recall']==len(hits)/len(eventlist)
  assert m['precision_lower']==len(hits)/len(a)
  target=s['fixed_slots_per_day'] if k.startswith('fixed') else s['adaptive_slots_per_day']
  assert np.bincount(issued,minlength=14).tolist()==target
  hitvec[k]=set(hits);methods[k]=got
 for k,o in s['paired'].items():
  a,b=k.split('_minus_'); assert o['gained']==len(hitvec[a]-hitvec[b]) and o['lost']==len(hitvec[b]-hitvec[a])
 return dict(origin_rows=len(dy),observations=len(day),devices=int(np.unique(sn).size),model_episodes=int(N),unique_failures=len(eventlist),verified_methods=methods,complete_followup_negative=int((lbl==0).sum()),censored=int((lbl<0).sum()),source_members=len(raw) if 'raw' in locals() else 14)
if __name__=='__main__':
 cpu=time.process_time();wall=time.perf_counter();mode=sys.argv[1]
 s=check(Path(sys.argv[2]),Path(sys.argv[3]),Path(sys.argv[4]),mode,{'december':(12,18),'november':(11,17)}[mode]);s.update(cpu_s=time.process_time()-cpu,wall_s=time.perf_counter()-wall,peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
 (H/('oracle_'+mode+'.json')).write_text(json.dumps(s,sort_keys=True,indent=2)+'\n')
 print(mode,s['unique_failures'],[v['unique_hits'] for v in s['verified_methods'].values()])
