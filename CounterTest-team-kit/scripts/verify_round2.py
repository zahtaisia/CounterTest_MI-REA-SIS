"""Independent verification of task 2-5 tests; alternate solutions are checked semantically."""
import argparse,collections,heapq,hashlib,json,math,os,re,sys,zipfile
from pathlib import Path
if Path('/opt/homebrew/bin/g++-16').exists(): os.environ.setdefault('CXX','/opt/homebrew/bin/g++-16')
BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
from app import sandbox
from app.checker import check_output,file_manager_input,file_manager_costs
from app.storage import atomic_bytes,atomic_json
from app.dataset import load_dataset


def oracle(task,text):
    a=list(map(int,text.split()))
    if task=='2':return str(math.gcd(*a))
    if task=='4':
        n,m=a[:2];weights=a[2:2+n];costs=a[2+n:]
        inf=sum(weights)+1;dp=[0]+[inf]*sum(costs);total=0
        for weight,cost in zip(weights,costs):
            for value in range(total,-1,-1):
                dp[value+cost]=min(dp[value+cost],dp[value]+weight)
            total+=cost
        return str(max(v for v,w in enumerate(dp) if w<=m))
    if task=='5':
        n=a[0];common=(1<<1440)-1
        for i in range(n):
            sh,sm,eh,em=a[1+4*i:5+4*i];start=sh*60+sm;end=eh*60+em
            if start==end:mask=(1<<1440)-1
            elif start<end:mask=((1<<(end-start))-1)<<start
            else:mask=(((1<<(1440-start))-1)<<start)|((1<<end)-1)
            common&=mask
        return str(common.bit_count())
    raise ValueError(task)


def small_file_manager_optima(text):
    names,targets=file_manager_input(text);n=len(names)
    if n>30:return None
    max_prefix=max(0,n//2-1)
    prefixes={s[:i] for s in names for i in range(1,min(len(s),max_prefix)+1)}
    graph=[]
    for start in range(n):
        edges={(start+1)%n:1,(start-1)%n:1}
        for prefix in prefixes:
            for distance in range(n):
                end=(start+distance)%n
                if names[end].startswith(prefix):
                    edges[end]=min(edges.get(end,10**9),len(prefix)+1);break
        graph.append(edges)
    result=[];start=0
    for destination in targets:
        target=destination-1;dist=[10**9]*n;dist[start]=0;queue=[(0,start)]
        while queue:
            cost,v=heapq.heappop(queue)
            if cost!=dist[v]:continue
            for to,w in graph[v].items():
                if cost+w<dist[to]:dist[to]=cost+w;heapq.heappush(queue,(cost+w,to))
        result.append(dist[target]);start=target
    return result


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--only');args=parser.parse_args()
    allowed=set(args.only.split(',')) if args.only else {'2','3','4','5'}
    configs=json.loads((BASE/'configs/hse-2026.json').read_text())['tasks']
    dataset={t.id:t for t in load_dataset(BASE/'datasets/problems.zip')}
    pool=collections.defaultdict(list);rows_by_pair={};sources=[]
    for label in ['round2-qwen','round3-qwen','round2-offline','round3-hash-offline','round3-time-offline']:
        folder=BASE/'verification'/label
        if not (folder/'state.json').exists():continue
        state=json.loads((folder/'state.json').read_text());sources.append({'run':label,'mode':state.get('mode')})
        for pair,row in state['entries'].items():
            task=pair.split('-')[0]
            if task not in allowed:continue
            rows_by_pair[pair]=row
            result=row.get('result') or {}
            if row.get('status')=='done' and result.get('found') and result.get('verified'):
                raw=(folder/'tests'/f'{pair}.in').read_bytes();assert hashlib.sha256(raw).hexdigest()==result['inputSha256']
                pool[task].append({'origin':pair,'raw':raw,'run':label,'method':state.get('mode','qwen')})
    output=BASE/'verification/rechecked/tests';output.mkdir(parents=True,exist_ok=True)
    report={'sources':sources,'confirmed':{},'rejected':[],'pending':{},'checked_candidates':0}
    wd=BASE/'verification/rechecked/builds';wd.mkdir(parents=True,exist_ok=True)
    for task in sorted(allowed):
        definition=dataset[task]
        reference=sandbox.build(definition.reference_language,definition.reference_code,wd,task+'_author')
        validator=sandbox.build('python',configs[task]['validator_code'],wd,task+'_validator',1024)
        bugs={task+'-'+s.id:sandbox.build(s.language,s.code,wd,task+'_'+s.id) for s in definition.solutions}
        for pair,program in bugs.items():
            candidates=sorted(pool[task],key=lambda c:c['origin']!=pair)
            for candidate in candidates:
                raw=candidate['raw'];text=raw.decode('utf-8');report['checked_candidates']+=1
                valid=validator.run(text,5)
                if valid.status!='ok':
                    report['rejected'].append({'origin':candidate['origin'],'target':pair,'reason':'invalid input'});continue
                ref=reference.run(text,10)
                if ref.status!='ok':
                    report['rejected'].append({'origin':candidate['origin'],'target':pair,'reason':'author failed'});continue
                if task!='3':
                    expected=oracle(task,text)
                    oracle_ok=ref.stdout.split()==expected.split();mode='tokens'
                else:
                    expected=file_manager_costs(text,ref.stdout);mode='file_manager'
                    independent=small_file_manager_optima(text)
                    oracle_ok=expected is not None and (independent is None or expected==independent)
                if not oracle_ok:
                    report['rejected'].append({'origin':candidate['origin'],'target':pair,'reason':'author/independent oracle disagree'});continue
                outcomes=[];times=[];actual=[]
                for _ in range(2):
                    result=program.run(text,configs[task].get('tle_threshold_s',configs[task]['time_limit_s']*2))
                    verdict='TLE' if result.status=='tle' else 'RE' if result.status=='re' else ('OK' if check_output(text,ref.stdout,result.stdout,mode) else 'WA')
                    outcomes.append(verdict);times.append(result.time_ms);actual.append(result.stdout[:3000] if result.status=='ok' else result.stderr[-1000:])
                if outcomes[0]==outcomes[1] and outcomes[0]!='OK':
                    atomic_bytes(output/f'{pair}.in',raw)
                    report['confirmed'][pair]={'verdict':outcomes[0],'origin':candidate['origin'],'method':candidate['method'],'run':candidate['run'],
                        'input_sha256':hashlib.sha256(raw).hexdigest(),'input_bytes':len(raw),'expected':ref.stdout[:3000],
                        'actual':actual[0],'repeat_verdicts':outcomes,'repeat_time_ms':times,'author_time_ms':ref.time_ms,
                        'independent_oracle':('value DP' if task=='4' else '1440-minute intersection' if task=='5' else 'math.gcd' if task=='2' else
                          'route simulation + independent shortest paths' if independent is not None else 'route simulation + author optimal costs')}
                    print(pair,outcomes[0],candidate['run'],flush=True);break
            if pair not in report['confirmed']:
                prior=rows_by_pair.get(pair,{});report['pending'][pair]={'agent_status':prior.get('status','not_run'),'error':prior.get('error')}
                print(pair,'not independently confirmed',flush=True)
    report['confirmed_count']=len(report['confirmed'])
    atomic_json(BASE/'verification/rechecked/verification.json',report)
    archive=BASE/'verification/rechecked/countertests.zip'
    if report['confirmed']:
        with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
            for pair in sorted(report['confirmed']):z.writestr(pair+'.in',(output/(pair+'.in')).read_bytes())
    print('Confirmed',report['confirmed_count'],'Pending',len(report['pending']),flush=True)

if __name__=='__main__':main()
