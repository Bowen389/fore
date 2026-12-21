"""The original C / M2 / W2 policy. No future OHLC in selection or scoring."""
from __future__ import annotations
import math
from statistics import median
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict
import numpy as np
import pandas as pd
import feed

def lower(pc): return (9*pc+5)//10
def upper(pc): return (11*pc+5)//10

def thresholds(rate, previous, x):
    """Return inclusive bounds in cents, before any peer or inventory checks."""
    c=int(x['close'])
    if not (rate<40 and x['amount']>=100_000_000 and not x['oneword']):
        return {}
    bands={}
    if x['pos']<40:
        if previous>=40 or abs(round(rate-previous,9))<10 or x['vr5']>=2.5:
            bands['C']=((95*c+99)//100, ((98 if previous>=40 else 97)*c-1)//100)
        if len(x['peers'])>=2 and x['leader']:
            bands['W2']=(c,105*c//100)
    if (x['quality']>=2 and x['turn'] is not None and 8<=x['turn']<15 and
        50<=x['cap']<150 and x['industry_peers']):
        bands['M2']=((98*c+99)//100,99*c//100)
    return {k:list(v) for k,v in bands.items() if v[0]<=v[1]}

def sector_map(d,sec,idx,sealed):
    # For each sealed stock, regress market-adjusted returns on the best related
    # industry index using only the 60 sessions ending on the day before T.
    dates=range(idx-60,idx)
    v=d[d.t.between(idx-60,idx-1)&d.regular]
    rr=v.assign(r=100*(v.close/v.pc-1)).pivot(index='t',columns='code',values='r').reindex(dates)
    mean=rr.mean(axis=1)
    s=sec[sec.t.between(idx-60,idx-1)]
    sr=s.assign(r=100*(s.close/s.pc-1)).pivot(index='t',columns='code',values='r').reindex(dates)
    if sr.shape[1]<40 or sr.isna().any().any():
        raise ValueError('板块指数历史有空缺，W2 暂停')
    b=sr.sub(mean,axis=0).to_numpy()
    r=rr.reindex(columns=sealed).sub(mean,axis=0).to_numpy()
    mask=np.isfinite(r).astype(float)
    n=mask.sum(0)
    x=np.nan_to_num(r)
    x-=mask*(x.sum(0)/np.maximum(1,n))
    den=(x*x).sum(0)[:,None]*(mask.T@(b*b)-(mask.T@b)**2/np.maximum(n[:,None],1))
    corr=(x.T@b)/np.sqrt(np.maximum(den,1e-15))
    return {key:str(sr.columns[i]) for (key,i,count,c) in zip(sealed,corr.argmax(1),n,corr.max(1)) if count>=50 and c>=.30}

def prepare(d):
    d=d.sort_values(['code','t']).reset_index(drop=True)
    d['up']=(11*d.pc+5)//10
    d['age']=d.groupby('code').cumcount()
    d['regular']=(~d.name.str.contains(r'ST|退|^S|^N|^C',case=False)&d.age.ge(5)&
        (d.cup.eq(0)|d.cup.eq(d.up))&d.high.le(d.up)&d.low.ge((9*d.pc+5)//10))
    d['touch']=d.regular&d.high.eq(d.up)
    d['seal']=d.touch&d.close.eq(d.up)
    return d

def snapshot(d,s,days,t,turn=feed.turnover,mapping=None):
    if t<65:
        raise ValueError('历史天数不足')
    day=days[t]
    if mapping is None:
        mapping=pd.read_csv(feed.ROOT/'industries.csv',dtype=str).set_index('code').industry.to_dict()
    last=d[d.t.between(t-2,t)]
    chain=d[d.seal&d.t.le(t)].pivot(index='t',columns='code',values='seal').reindex(range(t+1)).eq(True)
    def market(i):
        bar=last[last.t==i]
        sealed=bar[bar.seal]
        prev=last[(last.t==i-1)&last.seal].code
        valid=bar[bar.regular]
        yes=valid[valid.code.isin(prev)]
        n=int(bar.touch.sum())
        if len(valid)<2300 or n==0:
            raise ValueError(f'{days[i]} 有效样本不足')
        return dict(touched=n,sealed=len(sealed),failed=n-len(sealed),rate=(n-len(sealed))/n*100,
                    height=int(chain.iloc[:i+1].iloc[::-1].cumprod().sum().max()),
                    breadth=100*float((valid.close>valid.pc).mean()),
                    premium=float((100*(yes.close/yes.pc-1)).mean()) if len(yes) else None)
    m=market(t);prev=market(t-1)
    m['prev_rate']=prev['rate']
    m['score']=sum([m['rate']<prev['rate'],m['sealed']>prev['sealed'],
        m['height']>=max(3,prev['height']),m['premium']>0,m['breadth']>=55]) if m['premium'] is not None else None
    m['gate']=m['rate']<40
    bar=last[(last.t==t)&last.seal].sort_values('code')
    old=last[(last.t==t-1)&last.regular&~last.seal]
    first=bar[bar.code.isin(old.code)&bar.age.ge(60)]
    m['first']=len(first)
    pending=[]
    info={r.code:dict(close=int(r.close),name=r.name.strip()) for r in bar.itertuples()}
    if not m['gate']:
        return dict(date=day,market=m,universe=info,candidates=[],pending=pending)
    heights=chain.iloc[::-1].cumprod().sum().to_dict()
    try:
        groups=sector_map(d,s,t,bar.code.tolist())
    except ValueError as e:
        pending.append('W2 '+str(e))
        groups={}
    records=[]
    for r in first.itertuples():
        if r.high==r.low or r.amount<100_000_000:
            continue
        h=d.iloc[r.Index-60:r.Index+1]
        if len(h)!=61 or h.code.nunique()!=1 or h.t.iloc[-1]!=t:
            raise ValueError('个股交易日索引不连续')
        a=(h.close.shift()/h.pc).fillna(1.).cumprod()
        low=(h.low*a).iloc[-60:].min()
        high=(h.high*a).iloc[-60:].max()
        pos=100*(r.close*a.iloc[-1]-low)/max(1e-9,high-low)
        vr5=float(r.volume/h.volume.iloc[-6:-1].mean())
        vwap=(r.close*r.volume/r.amount-100)
        quality=sum(map(int,[not h.seal.iloc[-21:-1].any(),1.5<=vr5<4,vwap<3]))
        family=groups.get(r.code)
        peers=[c for c in info if c!=r.code and family and groups.get(c)==family]
        leader=min((c for c in peers if heights[c]>=3),key=lambda c:(-heights[c],c),default='')
        ind=mapping.get(r.code)
        others=[c for c in info if c!=r.code and ind and mapping.get(c)==ind]
        records.append(dict(code=r.code,name=r.name.strip(),close=int(r.close),amount=int(r.amount),
            oneword=False,pos=float(pos),vr5=vr5,quality=quality,industry=ind,industry_peers=others,
            group=family,peers=peers,leader=leader,turn=None,cap=None,vol=int(r.volume)))
    def add_turn(x):
        if x['quality']>=2 and (x['industry_peers'] or not x['industry']):
            try:
                v=turn(x['code'],day,x['close'])
                if v is not None and math.isfinite(v) and v>0:
                    x.update(turn=float(v),cap=x['vol']*x['close']/1e8/v)
            except Exception as exc:
                print(day,x['code'],'换手待核',type(exc).__name__)
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(add_turn,records))
    choices=[]
    for x in records:
        if x['quality']>=2 and (x['industry_peers'] or not x['industry']):
            if x['turn'] is None:
                pending.append('M2 换手缺失 '+x['code'])
            elif 8<=x['turn']<15 and 50<=x['cap']<150 and not x['industry']:
                pending.append('M2 行业未覆盖 '+x['code'])
        x['bands']=thresholds(m['rate'],m['prev_rate'],x)
        if x['bands']:
            choices.append(x)
    return dict(date=day,market=m,universe=info,candidates=sorted(choices,key=lambda x:(-x['amount'],x['code'])),pending=pending)

def check_open(data,q,blocked=False):
    """Only opens, reference prices and risk flags. Do not inspect lows or closes."""
    info=data['universe']
    def gap(c):
        a=q.get(c)
        if not a or not a['open'] or a['pc']!=info[c]['close']:
            return None
        n=a['name'].strip().upper()
        if not n or 'ST' in n or '退' in n or n.startswith(('S','C','N')) or a.get('cup',0) not in (0,upper(a['pc'])):
            return None
        return 100*(a['open']-a['pc'])/a['pc']
    def positive(peers):
        vals=[v for v in map(gap,peers) if v is not None]
        return bool(vals) and median(vals)>0
    entries=[]
    for x in data['candidates']:
        code=x['code']
        delta=gap(code)
        if delta is None:
            continue
        op=int(q[code]['open'])
        if not lower(x['close'])<op<upper(x['close']) or op>19990:
            continue
        for src,(l,h) in x['bands'].items():
            if not l<=op<=h:
                continue
            if src=='M2' and not positive(x['industry_peers']):
                continue
            if src=='W2':
                lg=gap(x['leader'])
                if lg is None or lg<2 or not positive(x['peers']):
                    continue
            entries.append(dict(code=code,name=x['name'],source=src,price=op,amount=x['amount'],
                                priority=int(src=='C' and op*100<97*x['close'])))
    core=[a for a in entries if a['source']=='C']
    chosen=core if core else ([] if blocked else entries)
    return sorted(chosen,key=lambda a:(-a['priority'],-a['amount'],a['code']))
