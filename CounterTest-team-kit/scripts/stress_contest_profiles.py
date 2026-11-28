"""Automatic offline profiles for the supplied HSE tasks 6-10."""
import argparse,hashlib,json,sys,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from app import sandbox
from app.contest_profiles import cases,oracle,parse,valid_output,simple_polygon
from app.dataset import load_dataset,samples
from app.storage import atomic_bytes,atomic_json
from app.submission import build_submission


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset',type=Path)
    parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--tasks',default='6,7,8,9,10')
    parser.add_argument('--only')
    parser.add_argument('--seconds',type=float,default=120,help='Budget per task')
    parser.add_argument('--min-polygon-vertices',type=int,default=1)
    args=parser.parse_args()
    selected=set(args.only.split(',')) if args.only else None
    tasks=set(args.tasks.split(','));config=json.loads(args.config.read_text())['tasks']
    output=args.output.resolve();output.mkdir(parents=True,exist_ok=True)
    state={'mode':'offline_profiles','entries':{},'cases_by_task':{},'rejected_by_task':{}}
    for task in load_dataset(args.dataset):
        if task.id not in tasks:continue
        solutions=[s for s in task.solutions if selected is None or task.id+'-'+s.id in selected]
        if not solutions:continue
        meta=config[task.id]
        if meta.get('statement_sha256')!=task.statement_hash:raise ValueError('Profile statement mismatch')
        reference=sandbox.build(task.reference_language,task.reference_code,output/'builds',task.id+'_author')
        bugs={task.id+'-'+s.id:sandbox.build(s.language,s.code,output/'builds',task.id+'_'+s.id) for s in solutions}
        remaining=set(bugs);seen=set();start=time.monotonic();checked=0;rejected=0
        stream=((f'published sample {i}',inp) for i,(inp,_) in enumerate(samples(task.statement),1))
        import itertools
        for name,text in itertools.chain(stream,cases(task.id)):
            if not remaining or time.monotonic()-start>args.seconds:break
            raw=text.encode();sha=hashlib.sha256(raw).hexdigest()
            if sha in seen:continue
            seen.add(sha)
            try:
                data=parse(task.id,text)
                if task.id=='10' and (len(data[1])<args.min_polygon_vertices or not simple_polygon(data[1])):continue
                expected=oracle(task.id,text)
            except (ValueError,AssertionError,IndexError):rejected+=1;continue
            ref=reference.run(text,10)
            if ref.status!='ok' or not valid_output(task.id,text,expected,ref.stdout):
                print(task.id,'unusable author or oracle disagreement:',name,flush=True);rejected+=1;continue
            checked+=1
            for pair in sorted(remaining):
                r=bugs[pair].run(text,meta['tle_threshold_s'])
                verdict='TLE' if r.status=='tle' else 'RE' if r.status=='re' else ('OK' if valid_output(task.id,text,expected,r.stdout) else 'WA')
                if verdict=='OK':continue
                repeat=bugs[pair].run(text,meta['tle_threshold_s'])
                v2='TLE' if repeat.status=='tle' else 'RE' if repeat.status=='re' else ('OK' if valid_output(task.id,text,expected,repeat.stdout) else 'WA')
                if verdict!=v2:continue
                atomic_bytes(output/'tests'/f'{pair}.in',raw)
                state['entries'][pair]={'status':'done','result':{'found':True,'verified':True,'verdict':verdict,
                    'inputSha256':sha,'inputBytes':len(raw),'input':text[:3000],'inputTruncated':len(text)>3000,
                    'expected':ref.stdout[:3000],'actual':r.stdout[:3000] if r.status=='ok' else r.stderr[-1000:],
                    'attempts':[{'name':name,'kind':'offline_profiles','status':verdict.lower()}],
                    'tests':checked,'timeMs':int((time.monotonic()-start)*1000)},'error':None,
                    'case':name,'observed_peak_rss_bytes':r.observed_peak_rss_bytes}
                remaining.remove(pair)
                atomic_json(output/'state.json',state);build_submission(output,state['entries'],output/'submission.zip')
                print(pair,verdict,'on',name,flush=True)
            if checked%100==0:print(task.id,'cases',checked,'remaining',sorted(remaining),flush=True)
        for pair in remaining:state['entries'][pair]={'status':'done','result':{'found':False,'verified':False,'verdict':'OK'},'error':None}
        state['cases_by_task'][task.id]=checked;state['rejected_by_task'][task.id]=rejected
        atomic_json(output/'state.json',state);build_submission(output,state['entries'],output/'submission.zip')
        print('Task',task.id,'found',len(bugs)-len(remaining),'/',len(bugs),'cases',checked,flush=True)
    found=sum((r.get('result') or {}).get('verified',False) for r in state['entries'].values())
    atomic_json(output/'summary.json',{'mode':'offline_profiles','confirmed_candidates':found,'total_pairs':len(state['entries']),
                                     'cases_by_task':state['cases_by_task'],'model_calls':0})

if __name__=='__main__':main()
