"""Local simulated portfolio. Only auction data is read before orders are frozen."""
from __future__ import annotations
import copy
from strategy import check_open, lower

def blank():
    return {'cash':100000.,'held':[],'equity':100000.,'orders':0,'fills':0,'closed':0,'wins':0}

def fee(gross,sell=False):
    return max(5.,gross*.0003)+gross*(.00001+(.0005 if sell else 0))

def make_plan(signal,openings,account):
    old=account['held']
    blocked=any(p['source']=='C' for p in old)
    ranked=check_open(signal,openings,blocked)
    core=bool(ranked and ranked[0]['source']=='C')
    # A partial peer list must not silently promote lower-ranked substitutes.
    if signal['pending'] and not (core or blocked):
        return [],'补充模块待核验，未排模拟委托'
    free=account['cash']
    used={p['code'] for p in old}
    plan=[]
    for r in ranked:
        if len(plan)>=2 or len(old)+len(plan)>=5:
            break
        if r['code'] in used:
            continue
        qty=(19990//r['price'])*100
        gross=qty*r['price']/100
        debit=gross+fee(gross)
        if qty<=0 or free<debit:
            continue
        free-=debit
        used.add(r['code'])
        plan.append(dict(r,qty=qty,cost=debit))
    reason=('优先 C' if core else '上日持有 C，暂停补位' if blocked else
            'M2 与 W2 合并排序' if ranked else '未触发')
    return plan,reason

def settle(previous,plan,bars,day):
    a=copy.deepcopy(previous)
    orders=[];exits=[];held=[]
    for r in plan:
        b=bars[r['code']]
        if b['open']!=r['price'] or b['low']>r['price'] or b['low']<=0:
            raise ValueError('委托与当日日线不符')
        a['orders']+=1
        filled=b['low']<r['price']
        orders.append(dict(r,filled=filled))
        if not filled:
            continue
        a['fills']+=1
        a['cash']-=r['cost']
        held.append(dict(r,buy=day,last=b['close'],factor=1.,value=r['qty']*b['close']/100))
    if a['cash'] < -1e-5 or len(plan)>2 or len(held)+len(a['held'])>5:
        raise ValueError('模拟资金或持仓上限异常')
    # Never spend a same-day exit before the close. Newly filled shares cannot exit today.
    for p in a['held']:
        b=bars.get(p['code'])
        if not b:
            held.append(dict(p,delay='停牌或缺行情，沿用前值'))
            continue
        if not p['buy']<day or min(b['pc'],b['close'])<=0:
            raise ValueError('持仓日期或价格异常')
        p['factor']*=p['last']/b['pc']
        p['last']=b['close']
        p['value']=p['qty']*p['last']*p['factor']/100
        if b['close']<=(b.get('cdn',0) or lower(b['pc'])):
            held.append(dict(p,delay='收盘跌停顺延'))
            continue
        credit=p['value']-fee(p['value'],True)
        a['cash']+=credit
        net=credit-p['cost']
        a['closed']+=1
        a['wins']+=int(net>0)
        exits.append(dict(code=p['code'],name=p['name'],buy=p['buy'],source=p['source'],
                          sell=day,price=p['last'],qty=p['qty'],profit=round(net,4)))
    a['held']=held
    a['equity']=a['cash']+sum(p['value'] for p in held)
    return a,orders,exits

def as_open(bars):
    return {k:{col:r[col] for col in ['open','pc','cup','name']} for k,r in bars.items()}
