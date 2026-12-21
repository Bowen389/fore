"""Offline cross-check using frozen T features, constituent opens and separate outcome bars."""
from collections import defaultdict
from pathlib import Path
import argparse
import pandas as pd
from account import blank, make_plan, settle
from strategy import thresholds

def check(folder,industry_file):
    days=pd.read_csv(folder/'recent_market.csv').date.tolist()
    inputs=pd.read_csv(industry_file,dtype={'code':str})
    by_date={date:h.set_index('code').industry.to_dict()
             for date,h in inputs[~inputs.cut].groupby('first_use')}
    event=defaultdict(list)
    columns='t code name price amt oneword posT60 vr5 rate prev_rate vwap_gap n20 turn_diag cap_diag'.split()
    for r in pd.read_parquet(folder/'recent.parquet',columns=columns).itertuples(index=False):
        event[r.t].append(r)
    cohort=defaultdict(dict)
    for r in pd.read_parquet(folder/'cohort.parquet').itertuples(index=False):
        cohort[r.t][r.code]=r
    bars=defaultdict(dict)
    for r in pd.read_parquet(folder/'bars.parquet').itertuples(index=False):
        bars[r.t][r.code]=r._asdict()
    account=blank()
    orders={}
    for i,day in enumerate(days):
        if day<'2024-01-01':
            continue
        t=i-1
        mapping=by_date.get(max((d for d in by_date if d<=days[t]),default=''),{})
        pool=cohort[t]
        sig=dict(date=days[t],universe={c:dict(close=r.close) for c,r in pool.items()},pending=[],candidates=[])
        for x in event[t]:
            if x.oneword or x.amt<1 or not x.rate<40:
                continue
            base=pool[x.code]
            if base.close!=round(x.price*100):
                raise ValueError(f'{day} {x.code} price differs')
            peers=[c for c,r in pool.items() if c!=x.code and base.group and r.group==base.group]
            lead=min((c for c in peers if pool[c].height>=3),key=lambda c:(-pool[c].height,c),default='')
            ind=mapping.get(x.code)
            others=[c for c in pool if c!=x.code and ind and mapping.get(c)==ind]
            quality=sum([x.n20==0,1.5<=x.vr5<4,x.vwap_gap<3])
            v=dict(code=x.code,name=x.name,close=base.close,amount=round(x.amt*1e8),oneword=x.oneword,
                   pos=x.posT60,vr5=x.vr5,quality=quality,turn=x.turn_diag,cap=x.cap_diag,
                   peers=peers,leader=lead,industry_peers=others)
            v['bands']=thresholds(x.rate,x.prev_rate,v)
            if v['bands']:
                sig['candidates'].append(v)
        q={c:dict(name=c,open=r.op,pc=r.pc,cup=0) for c,r in pool.items() if r.normal}
        plan,_=make_plan(sig,q,account)
        account,placed,exits=settle(account,plan,bars[i],day)
        for r in placed:
            orders[day,r['code']]=dict(signal=days[t],buy=day,code=r['code'],source=r['source'],
                    bid=r['price']/100,qty=r['qty'],filled=r['filled'],sell='',sell_price=0.,profit=0.)
        for p in exits:
            orders[p['buy'],p['code']].update(sell=day,sell_price=p['price']/100,profit=p['profit'])
    ref=pd.read_csv(folder/'original.csv',dtype={'code':str})
    ref.source=ref.source.replace({'Mi':'M2','Wh':'W2'})
    ref.sell=ref.sell.fillna('')
    ref.sell_price=ref.sell_price.fillna(0)
    new=pd.DataFrame(list(orders.values()))
    print('days',sum(d>='2024-01-01' for d in days),'orders',account['orders'],'fills',account['fills'],
          'closed',account['closed'],'wins',account['wins'],'net',round(account['equity']-100000,4))
    if list(zip(ref.buy,ref.code))!=list(orders):
        print('missing',sorted(set(zip(ref.buy,ref.code))-set(orders))[:10])
        print('extra',sorted(set(orders)-set(zip(ref.buy,ref.code)))[:10])
    pd.testing.assert_frame_equal(ref[new.columns],new,atol=.0001,rtol=0,check_dtype=False)
    print('PASS • matched signal date, buy date, order rank, module, code, price, qty, fill, exit and P&L')
if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('data',type=Path,help='MW7/data')
    p.add_argument('industry',type=Path,help='next5/results/industry_input.csv')
    a=p.parse_args()
    check(a.data,a.industry)
