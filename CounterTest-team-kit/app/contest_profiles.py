"""Programmatic HSE online-task generators and independent oracles (tasks 6-10)."""
from __future__ import annotations
import collections
import itertools
import math
import random
import re
import sys
from .checker import tournament_input,tournament_valid

if hasattr(sys,'set_int_max_str_digits'):sys.set_int_max_str_digits(10000)


def parse(task,text):
    rows=text.strip().splitlines()
    if task=='6':
        assert len(rows)==2
        m=int(rows[0]);a=list(map(int,rows[1].split()))
        assert 1<=m<=10**9 and len(a)==31 and all(1<=x<=10**9 for x in a)
        return m,a
    if task=='7':
        answer=tournament_input(text);assert answer is not None
        return answer
    if task=='8':
        n,m=map(int,rows[0].split());assert 2<=n<=100000 and 1<=m<=100000 and len(rows)==m+2
        edges=[tuple(map(int,row.split())) for row in rows[1:m+1]]
        assert all(len(e)==2 and 1<=e[0]<=n and 1<=e[1]<=n and e[0]!=e[1] for e in edges)
        s,t=map(int,rows[-1].split());assert 1<=s<=n and 1<=t<=n and s!=t
        g=[[] for _ in range(n)]
        for u,v in edges:g[u-1].append(v-1);g[v-1].append(u-1)
        seen={0};queue=collections.deque([0])
        while queue:
            for w in g[queue.popleft()]:
                if w not in seen:seen.add(w);queue.append(w)
        assert len(seen)==n
        return n,edges,s-1,t-1,g
    if task=='9':
        assert len(text.encode())<=1000000
        n=int(rows[0]);assert 1<=n<=1000000 and len(rows)==n+1
        assert all(re.fullmatch(r'[+-]?[0-9]{1,5000}',row) for row in rows[1:])
        return list(map(int,rows[1:]))
    if task=='10':
        n,x,y=map(int,rows[0].split());assert 1<=n<=90000 and len(rows)==n+1
        points=[tuple(map(int,row.split())) for row in rows[1:]]
        assert abs(x)<=10000 and abs(y)<=10000 and all(len(p)==2 and max(map(abs,p))<=10000 for p in points)
        assert len(set(points))==n
        return (x,y),points
    raise ValueError(task)


def cross(a,b,c):return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])
def on_segment(a,b,p):return cross(a,b,p)==0 and min(a[0],b[0])<=p[0]<=max(a[0],b[0]) and min(a[1],b[1])<=p[1]<=max(a[1],b[1])

def simple_polygon(points):
    n=len(points)
    if n<=2:return True
    if len(set(points))!=n:return False
    # Exported geometric attacks are small; large inputs need a separate proof of shape.
    if n>2000:return False
    for i in range(n):
        a,b=points[i],points[(i+1)%n]
        for j in range(i+1,n):
            if j==(i+1)%n or (j+1)%n==i:continue
            c,d=points[j],points[(j+1)%n]
            u,v,w,z=cross(a,b,c),cross(a,b,d),cross(c,d,a),cross(c,d,b)
            if ((u>0 and v<0 or u<0 and v>0) and (w>0 and z<0 or w<0 and z>0)):
                return False
            if u==0 and on_segment(a,b,c) or v==0 and on_segment(a,b,d) or w==0 and on_segment(c,d,a) or z==0 and on_segment(c,d,b):
                return False
    return True


def oracle(task,text):
    data=parse(task,text)
    if task=='6':
        m,a=data;b=a[:]
        for i in range(1,31):b[i]=max(b[i],2*b[i-1])
        lo,hi=0,m
        while lo<hi:
            money=(lo+hi)//2
            coverage=sum(value for i,value in enumerate(b) if money>>i&1)
            if coverage>=m:hi=money
            else:lo=money+1
        # Check against exact unbounded cover DP on small instances.
        if m<=300:
            dp=[0]*(m+1)
            for t in range(1,m+1):dp[t]=min((1<<i)+dp[max(0,t-a[i])] for i in range(31))
            assert lo==dp[m]
        return str(lo)
    if task=='7':return None
    if task=='8':
        n,edges,s,t,g=data
        def bfs(start):
            d=[-1]*n;d[start]=0;q=collections.deque([start])
            while q:
                v=q.popleft()
                for w in g[v]:
                    if d[w]<0:d[w]=d[v]+1;q.append(w)
            return d
        a,b=bfs(s),bfs(t);distance=a[t]
        return str(sum(a[u-1]+1+b[v-1]!=distance and a[v-1]+1+b[u-1]!=distance for u,v in edges))
    if task=='9':
        def fib(x):
            if x<=0:return False
            for y in [5*x*x+4,5*x*x-4]:
                r=math.isqrt(y)
                if r*r==y:return True
            return False
        return '\n'.join('Yes' if fib(x) else 'No' for x in data)
    if task=='10':
        p,points=data;assert simple_polygon(points),'Non-simple or unverified polygon'
        if len(points)==1:return 'YES' if p==points[0] else 'NO'
        winding=0
        for a,b in zip(points,points[1:]+points[:1]):
            if on_segment(a,b,p):return 'YES'
            if a[1]<=p[1]<b[1] and cross(a,b,p)>0:winding+=1
            elif b[1]<=p[1]<a[1] and cross(a,b,p)<0:winding-=1
        return 'YES' if winding else 'NO'


def valid_output(task,text,expected,actual):
    return tournament_valid(text,actual) if task=='7' else expected.split()==actual.split()


def fib_pair(n):
    if n==0:return 0,1
    a,b=fib_pair(n//2);c=a*(2*b-a);d=a*a+b*b
    return (d,c+d) if n%2 else (c,d)


def hull(points):
    p=sorted(set(points))
    if len(p)<3:return p
    lower=[]
    for v in p:
        while len(lower)>=2 and cross(lower[-2],lower[-1],v)<=0:lower.pop()
        lower.append(v)
    upper=[]
    for v in reversed(p):
        while len(upper)>=2 and cross(upper[-2],upper[-1],v)<=0:upper.pop()
        upper.append(v)
    return lower[:-1]+upper[:-1]


def cases(task,seed=20261128):
    rng=random.Random(seed)
    if task=='6':
        def fmt(m,a):return str(m)+'\n'+' '.join(map(str,a))+'\n'
        for m in [1,2,3,30,31,32,63,64,65,10**9]:
            for family in range(4):
                a=[1]*31 if family==0 else [min(10**9,1<<i) for i in range(31)] if family==1 else [rng.randint(1,30) for _ in range(31)] if family==2 else [rng.randint(1,10**9) for _ in range(31)]
                yield 'price/coverage boundaries',fmt(m,a)
        for trial in range(10000):
            m=rng.randint(1,300);a=[rng.randint(1,rng.choice([10,30,100,300])) for _ in range(31)]
            yield f'unbounded-cover seed {trial}',fmt(m,a)
    elif task=='7':
        def fmt(scores):
            a=sorted(scores,reverse=True)
            return str(len(a))+'\n'+' '.join(map(str,a))+'\n'
        seen=set()
        for n in range(1,6):
            edges=list(itertools.combinations(range(n),2))
            for outcomes in itertools.product(range(3),repeat=len(edges)):
                scores=[0]*n
                for (i,j),v in zip(edges,outcomes):scores[i]+=v;scores[j]+=2-v
                key=tuple(sorted(scores,reverse=True))
                if key in seen:continue
                seen.add(key);yield f'exhaustive feasible scores n={n}',fmt(key)
        for trial in range(5000):
            n=rng.choice([3,4,5,8,20,100]);scores=[0]*n
            for i,j in itertools.combinations(range(n),2):
                v=rng.choice([0,1,2] if trial%3==0 else [0,2] if trial%3==1 else [1,1,0,2])
                scores[i]+=v;scores[j]+=2-v
            yield f'constructed tournament seed {trial}',fmt(scores)
    elif task=='8':
        def fmt(n,edges,s,t):return f'{n} {len(edges)}\n'+''.join(f'{u} {v}\n' for u,v in edges)+f'{s} {t}\n'
        for trial in range(50):
            n=rng.randint(2,20);order=list(range(1,n+1));rng.shuffle(order)
            edges=[(order[v],order[rng.randrange(v)]) for v in range(1,n)]
            for _ in range(rng.randint(0,30)):
                u,v=rng.sample(range(1,n+1),2);edges.append((u,v))
            rng.shuffle(edges);s,t=rng.sample(range(1,n+1),2)
            yield f'connected multigraph seed {trial}',fmt(n,edges,s,t)
        yield 'maximum parallel edges',fmt(2,[(1,2)]*100000,1,2)
        yield 'maximum depth path',fmt(100000,[(i,i+1) for i in range(1,100000)],1,100000)
        for layers in [10,20,28,36,50]:
            groups=[[1]]+[[2+2*i,3+2*i] for i in range(layers)]+[[2*layers+2]]
            edges=[(u,v) for a,b in zip(groups,groups[1:]) for u in a for v in b]
            yield f'layered shortest-path multiplicity {layers}',fmt(2*layers+2,edges,1,2*layers+2)
        for trial in range(1000):
            n=rng.randint(2,50);edges=[(i,rng.randrange(1,i)) for i in range(2,n+1)]
            for _ in range(rng.randrange(100)):
                u,v=rng.sample(range(1,n+1),2);edges.append((u,v))
            yield f'random tree with chords {trial}',fmt(n,edges,*rng.sample(range(1,n+1),2))
    elif task=='9':
        def fmt(values):return str(len(values))+'\n'+'\n'.join(map(str,values))+'\n'
        yield 'small integer membership',fmt(range(1,101))
        for moduli in [(1000000007,),(1000000007,1000000009)]:
            modulus=math.prod(moduli)
            yield 'modular-hash collisions',fmt([modulus*k+f for k in range(1,4) for f in [1,2,3,5,8,13]])
        for index in [100,1000,2000,10001,12000,15000,21000,23000,23920]:
            x=fib_pair(index)[0]
            yield f'large exact Fibonacci index {index}',fmt([x,x+1,x-1])
        x=fib_pair(23920)[0];raw=str(x);count=min(1000000,(999900-8)//(len(raw)+1))
        yield 'maximum-size repeated large Fibonacci queries',fmt([raw]*count)
        for trial in range(1000):
            x=fib_pair(rng.randint(2,23920))[0]
            yield f'Fibonacci neighbours seed {trial}',fmt([x-1,x,x+1])
    elif task=='10':
        def fmt(p,poly):return f'{len(poly)} {p[0]} {p[1]}\n'+''.join(f'{x} {y}\n' for x,y in poly)
        for n in [1,2]:
            for trial in range(20):
                points=list(dict.fromkeys((rng.randint(-20,20),rng.randint(-20,20)) for _ in range(n*3)))[:n]
                if len(points)!=n:continue
                queries=points+[(rng.randint(-25,25),rng.randint(-25,25)) for _ in range(3)]
                for p in queries:yield f'explicit degenerate size {n}',fmt(p,points)
        for trial in range(2000):
            if trial%2:
                w,h=rng.randint(4,30),rng.randint(4,30);x,y=rng.randint(1,w-1),rng.randint(1,h-1)
                poly=[(0,0),(w,0),(w,h),(x,h),(x,y),(0,y)]
                dx,dy=rng.randint(-50,50),rng.randint(-50,50);poly=[(a+dx,b+dy) for a,b in poly]
            else:
                poly=hull([(rng.randint(-30,30),rng.randint(-30,30)) for _ in range(12)])
            if len(poly)<3:continue
            if rng.randrange(2):poly.reverse()
            xs=[p[0] for p in poly];ys=[p[1] for p in poly]
            queries=poly+[(rng.randint(min(xs)-10,max(xs)+10),rng.randint(min(ys)-10,max(ys)+10)) for _ in range(10)]
            for p in queries:yield f'convex/concave boundary seed {trial}',fmt(p,poly)
