"""Deterministic File Manager stress without LLM calls; semantic checking required."""
import argparse
import hashlib
import itertools
import json
from pathlib import Path
import random
import string
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from app import sandbox
from app.checker import file_manager_input,file_manager_costs,check_output
from app.dataset import load_dataset,samples
from app.storage import atomic_bytes,atomic_json
from app.submission import build_submission


def encode(i):
    result=''
    while True:
        result=chr(97+i%26)+result;i=i//26-1
        if i<0:return result


def render(names,targets):
    return str(len(names))+'\n'+'\n'.join(names)+'\n'+str(len(targets))+'\n'+' '.join(map(str,targets))+'\n'


def collision_case(seed=20261128):
    # Birthday search targets the small rolling-hash modulus found in a submitted implementation.
    rng=random.Random(seed)
    seen={}
    length=8
    while True:
        word=''.join(rng.choice(string.ascii_lowercase) for _ in range(length))
        value=0
        for c in word:value=(7727*value+ord(c))%99733
        old=seen.get(value)
        if old is not None and old[0]!=word[0]:
            first,second=old,word
            break
        seen[value]=word
    # The first binary-search pivot compares exactly this colliding prefix length.
    names=[first+'a'*(length-1)]
    available=[c for c in string.ascii_lowercase if c not in (first[0],second[0])]
    for i in range(7):names.append(available[i]+'b'*(2*length-2))
    names[4]=second+'c'*(length-1)
    return render(names,[5])


def cases(statement):
    for i,(inp,_) in enumerate(samples(statement)):
        yield 'published sample '+str(i+1),inp
    # Complete small sizes; repeat visits and cycle boundaries.
    for n in range(1,11):
        names=[encode(i) for i in range(n)]
        yield f'small size {n}',render(names,list(range(1,n+1)))
    for seed in range(20261128,20261138):
        yield "rolling-hash collision seed "+str(seed),collision_case(seed)
    rng=random.Random(20261128)
    for trial in range(5000):
        if trial in (10,30,60,100,200,500):
            n=1000;prefix='a'*1996
            names=[prefix+encode(i) for i in range(n)]
            rng.shuffle(names)
            yield 'maximum shared prefix '+str(trial),render(names,[1,500,1000,2,999,501,1,1,500,1000])
        n=rng.randint(2,35)
        family=trial%5
        if family==0:
            names=[encode(i) for i in range(n)]
        elif family==1:
            prefix='a'*rng.choice([1,2,8,20,100])
            names=[prefix+encode(i) for i in range(n)]
        elif family==2:
            names=['a'*(i+1) for i in range(n)]
        else:
            chosen=set()
            while len(chosen)<n:
                chosen.add(''.join(rng.choice('abc') for _ in range(rng.randint(1,8))))
            names=sorted(chosen)
        rng.shuffle(names)
        targets=[rng.randint(1,n) for _ in range(rng.randint(1,10))]
        yield f'prefix stress seed {trial}',render(names,targets)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset',type=Path)
    parser.add_argument('--task',default='3')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--seconds',type=float,default=180)
    parser.add_argument('--timeout',type=float,default=1)
    parser.add_argument('--only',help='Comma-separated pair IDs')
    args=parser.parse_args()
    task=next(t for t in load_dataset(args.dataset) if t.id==args.task)
    output=args.output.resolve();output.mkdir(parents=True,exist_ok=True)
    wd=output/'builds'
    reference=sandbox.build(task.reference_language,task.reference_code,wd,'author')
    bugs={task.id+'-'+s.id:sandbox.build(s.language,s.code,wd,'bug'+s.id) for s in task.solutions}
    state={'mode':'offline_stress','generator_seed':20261128,'entries':{},'cases':0}
    selected=set(args.only.split(',')) if args.only else set(bugs)
    if not selected<=set(bugs):parser.error('Unknown pair ID')
    bugs={p:b for p,b in bugs.items() if p in selected}
    remaining=set(bugs);start=time.monotonic();seen=set()
    for name,text in cases(task.statement):
        if not remaining or time.monotonic()-start>args.seconds:break
        raw=text.encode();sha=hashlib.sha256(raw).hexdigest()
        if sha in seen:continue
        seen.add(sha)
        assert file_manager_input(text) is not None,name
        ref=reference.run(text,10)
        if ref.status!='ok' or file_manager_costs(text,ref.stdout) is None:
            print('Rejected unusable author result:',name,flush=True);continue
        state['cases']+=1
        for pair in sorted(remaining):
            b=bugs[pair].run(text,args.timeout)
            verdict='TLE' if b.status=='tle' else 'RE' if b.status=='re' else ('OK' if check_output(text,ref.stdout,b.stdout,'file_manager') else 'WA')
            if verdict=='OK':continue
            repeat=bugs[pair].run(text,args.timeout)
            again='TLE' if repeat.status=='tle' else 'RE' if repeat.status=='re' else ('OK' if check_output(text,ref.stdout,repeat.stdout,'file_manager') else 'WA')
            if again!=verdict:continue
            result={'found':True,'verified':True,'verdict':verdict,'inputSha256':sha,'inputBytes':len(raw),
                    'input':text[:3000],'inputTruncated':len(text)>3000,'expected':ref.stdout[:3000],
                    'actual':b.stdout[:3000] if b.status=='ok' else b.stderr[-1000:],
                    'attempts':[{'name':name,'kind':'offline_stress','status':verdict.lower()}],
                    'tests':state['cases'],'timeMs':int((time.monotonic()-start)*1000)}
            atomic_bytes(output/'tests'/f'{pair}.in',raw)
            state['entries'][pair]={'status':'done','result':result,'error':None,'generator_case':name}
            atomic_json(output/'state.json',state)
            build_submission(output,state['entries'],output/'submission.zip')
            remaining.remove(pair)
            print(pair,verdict,'on',name,flush=True)
        if state['cases']%25==0:print('cases',state['cases'],'remaining',sorted(remaining),flush=True)
    for pair in remaining:
        state['entries'][pair]={'status':'done','result':{'found':False,'verified':False,'verdict':'OK'},'error':None}
    atomic_json(output/'state.json',state)
    atomic_json(output/'summary.json',{'mode':'offline_stress','total_pairs':len(bugs),'verified_countertests':len(bugs)-len(remaining),
          'not_found':len(remaining),'cases':state['cases'],'seconds':round(time.monotonic()-start,1),'model_calls':0})
    build_submission(output,state['entries'],output/'submission.zip')
    print('Found',len(bugs)-len(remaining),'/',len(bugs),'without model calls',flush=True)

if __name__=='__main__':main()
