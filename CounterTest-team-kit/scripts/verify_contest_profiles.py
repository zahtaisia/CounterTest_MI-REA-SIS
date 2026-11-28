"""Independent replay of generated task 6-10 countertests using official limits."""
import argparse,collections,hashlib,json,os,resource,sys,zipfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from app import sandbox
from app.contest_profiles import parse,oracle,valid_output,simple_polygon
from app.dataset import load_dataset
from app.storage import atomic_bytes,atomic_json


def reverse_dag_answer(data):
    n,edges,s,t,g=data
    distance=[-1]*n;distance[s]=0;queue=collections.deque([s])
    while queue:
        u=queue.popleft()
        for v in g[u]:
            if distance[v]<0:distance[v]=distance[u]+1;queue.append(v)
    adjacency=[[] for _ in range(n)]
    for index,(u,v) in enumerate(edges):adjacency[u-1].append((v-1,index));adjacency[v-1].append((u-1,index))
    queue=collections.deque([t]);seen={t};used=set()
    while queue:
        u=queue.popleft()
        for v,index in adjacency[u]:
            if distance[v]+1==distance[u]:
                used.add(index)
                if v not in seen:seen.add(v);queue.append(v)
    return str(len(edges)-len(used))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset',type=Path)
    parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--limits',type=Path,required=True)
    parser.add_argument('--runs',type=Path,nargs='+',required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--tasks',default='6,7,8,9,10')
    args=parser.parse_args()
    selected=set(args.tasks.split(','));metadata={r['id']:r for r in json.loads(args.limits.read_text())}
    config=json.loads(args.config.read_text())['tasks'];pool=collections.defaultdict(list);agent_rows={}
    output=args.output.resolve();output.mkdir(parents=True,exist_ok=True)
    report={'confirmed':{},'unconfirmed':{},'rejected':[],'sources':[]}
    for run in args.runs:
        if not (run/'state.json').exists():continue
        state=json.loads((run/'state.json').read_text());report['sources'].append({'run':run.name,'mode':state.get('mode')})
        for pair,row in state['entries'].items():
            task=pair.split('-')[0]
            if task not in selected:continue
            agent_rows[pair]=row
            result=row.get('result') or {}
            if row.get('status')=='done' and result.get('found') and result.get('verified'):
                raw=(run/'tests'/f'{pair}.in').read_bytes()
                assert hashlib.sha256(raw).hexdigest()==result['inputSha256']
                pool[task].append({'origin':pair,'raw':raw,'run':run.name,'method':state.get('mode'),
                                   'claimed':result['verdict'],'case':row.get('case') or result.get('attempts')})
    for task in load_dataset(args.dataset):
        if task.id not in selected:continue
        assert config[task.id]['statement_sha256']==task.statement_hash
        wd=output/'builds'
        author=sandbox.build(task.reference_language,task.reference_code,wd,task.id+'_author')
        cache={}
        for solution in task.solutions:
            pair=task.id+'-'+solution.id;limit=metadata[pair]['tl_threshold_seconds'];cap=metadata[pair]['input_limit_bytes']
            program=sandbox.build(solution.language,solution.code,wd,task.id+'_'+solution.id)
            options=sorted(pool[task.id],key=lambda c:(c['origin']!=pair,{'WA':0,'RE':1,'TLE':2}[c['claimed']],len(c['raw'])))
            for candidate in options:
                raw=candidate['raw'];sha=hashlib.sha256(raw).hexdigest();text=raw.decode()
                if sha not in cache:
                    try:
                        assert len(raw)<=cap
                        data=parse(task.id,text)
                        if task.id=='10':assert simple_polygon(data[1])
                        expected=oracle(task.id,text)
                        if task.id=='8':assert expected==reverse_dag_answer(data)
                        reference=author.run(text,10)
                        assert reference.status=='ok' and valid_output(task.id,text,expected,reference.stdout)
                        cache[sha]=(expected,reference)
                    except (AssertionError,ValueError,IndexError):
                        cache[sha]=None
                if cache[sha] is None:
                    report['rejected'].append({'origin':candidate['origin'],'target':pair,'reason':'validation or author/oracle failure'});continue
                expected,reference=cache[sha];trials=[]
                for _ in range(2):
                    before=resource.getrusage(resource.RUSAGE_CHILDREN)
                    result=program.run(text,min(10,limit*1.5+0.1))
                    after=resource.getrusage(resource.RUSAGE_CHILDREN)
                    cpu=after.ru_utime+after.ru_stime-before.ru_utime-before.ru_stime
                    if result.status=='re':verdict='RE'
                    elif cpu>limit:verdict='TLE'
                    elif result.status=='tle':verdict='UNCONFIRMED_WALL_TIMEOUT'
                    else:verdict='OK' if valid_output(task.id,text,expected,result.stdout) else 'WA'
                    trials.append({'verdict':verdict,'cpu_seconds':round(cpu,6),'wall_ms':result.time_ms,
                        'observed_peak_rss_bytes':result.observed_peak_rss_bytes,'stderr':result.stderr[-1000:],
                        'stdout_preview':result.stdout[:3000]})
                if trials[0]['verdict']==trials[1]['verdict'] and trials[0]['verdict'] in ('WA','RE','TLE'):
                    atomic_bytes(output/'tests'/f'{pair}.in',raw)
                    report['confirmed'][pair]={'verdict':trials[0]['verdict'],'input_sha256':sha,'input_bytes':len(raw),
                        'origin':candidate['origin'],'run':candidate['run'],'method':candidate['method'],'case':candidate['case'],
                        'expected':reference.stdout[:5000],'trials':trials,'official_tle_threshold_s':limit,
                        'independent_oracle':{'6':'budget coverage binary search + exact small cover DP','7':'tournament feasibility and table constraints',
                         '8':'BFS shortest-path DAG with visited vertices','9':'exact integer square tests','10':'simple polygon + winding number'}[task.id]}
                    print(pair,trials[0]['verdict'],candidate['method'],flush=True)
                    atomic_json(output/'verification.json',report)
                    break
            if pair not in report['confirmed']:
                report['unconfirmed'][pair]={'agent_status':agent_rows.get(pair,{}).get('status')}
                print(pair,'NOT CONFIRMED',flush=True)
        report['confirmed_count']=len(report['confirmed']);atomic_json(output/'verification.json',report)
        with zipfile.ZipFile(output/'countertests.zip','w',zipfile.ZIP_DEFLATED) as archive:
            for pair in sorted(report['confirmed']):archive.writestr(pair+'.in',(output/'tests'/f'{pair}.in').read_bytes())
    print('Confirmed:',len(report['confirmed']),'Unconfirmed:',list(report['unconfirmed']),flush=True)

if __name__=='__main__':main()
