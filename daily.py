"""Independent first-board scanner and simulation. Never sends orders."""
from __future__ import annotations
import argparse
import datetime as dt
from pathlib import Path
import feed
from report import OUT,read,publish
from strategy import prepare,snapshot,check_open
from account import as_open,make_plan,blank,settle

def replay(days,nxt,d,s,out,first,turn=feed.turnover):
    d=prepare(d)
    idx=days.index(first)
    before=out/(days[idx-1]+'.json')
    if before.exists():
        prior=read(before)
        start=prior.get('start',prior['date'])
        sig=prior['signal']
        a=prior['account']
        warnings=prior.get('history_issues',[])[:]
        if sig['date']!=days[idx-1] or prior['date']!=sig['date']:
            raise ValueError('上一交易日档案日期错误')
    else:
        # Baseline account starts flat on the session before first.
        start=first
        if (out/'latest.json').exists() and read(out/'latest.json').get('start')!=first:
            raise ValueError('缺少上一交易日档案，禁止重置模拟账户')
        sig=snapshot(d,s,days,idx-1,turn)
        a=blank()
        warnings=[]
    for i in range(idx,len(days)):
        day=days[i]
        bars=d.loc[d.t==i].set_index('code').to_dict('index')
        plan,reason=make_plan(sig,as_open(bars),a)
        if sig['pending'] and reason.startswith('补充模块待核验'):
            warnings.append(day)
        a,orders,exits=settle(a,plan,bars,day)
        sig=snapshot(d,s,days,i,turn)
        data=dict(schema=1,start=start,date=day,next_session=days[i+1] if i+1<len(days) else nxt,
                  signal=sig,account=a,orders=orders,exits=exits,reason=reason,complete=not sig['pending'])
        if warnings:
            data['history_issues']=warnings[:]
        if not data['complete'] and (out/(day+'.json')).exists() and read(out/(day+'.json'))['complete']:
            raise ValueError('本次输入不全，保留已有完整结果')
        publish(out,data)
        if not data['complete']:
            print(day,'补充模块待核验',sig['pending'],flush=True)
        m=sig['market']
        print(day,'封板',m['sealed'],'炸板',m['failed'],'候选',len(sig['candidates']),'完整',data['complete'],flush=True)
    return data

def morning(day,out,now,force):
    if now.date().isoformat()!=day or not dt.time(9,26)<=now.time()<dt.time(15,10):
        print('不在当日开盘核对窗口，跳过')
        return 0
    if now.weekday()>4 or not feed.month(day[:7])[day]:
        return 0
    dest=out/'open'/(day+'.json')
    if dest.exists() and read(dest)['complete'] and not force:
        print(day,'已有开盘核对')
        return 0
    latest=read(out/'latest.json')
    if latest['next_session']!=day or latest['date']>=day:
        raise ValueError('上一交易日预选缺失或已过期，停止开盘排序')
    sig=latest['signal']
    codes=set()
    blocked=any(x['source']=='C' for x in latest['account']['held'])
    for x in sig['candidates']:
        if blocked and 'C' not in x['bands']:
            continue
        codes.add(x['code'])
        if not blocked and 'M2' in x['bands']:
            codes.update(x['industry_peers'])
        if not blocked and 'W2' in x['bands']:
            codes.update(x['peers'])
    q=feed.opening(codes,day)
    plan,reason=make_plan(sig,q,latest['account'])
    ranked=check_open(sig,q,blocked)
    passed={(x['code'],x['source']) for x in ranked}
    selected={(x['code'],x['source']) for x in plan}
    rows=[]
    for x in sig['candidates']:
        c=x['code']
        data=q.get(c,{})
        op=data.get('open')
        for mod,(lo,hi) in x['bands'].items():
            key=(c,mod)
            if mod!='C' and blocked:
                status='上日持有 C，暂停补位'
            elif mod!='C' and reason=='优先 C':
                status='当日 C 优先'
            elif data.get('pc')!=x['close'] or not op:
                status='参考价变化或无开盘'
            elif not lo<=op<=hi:
                status='区间外'
            elif key in selected:
                status='入选模拟委托'
            elif key not in passed:
                status='未通过交易或同伴条件'
            elif sig['pending'] and mod!='C':
                status='补充模块待核'
            else:
                status='排序或仓位限制'
            rows.append(dict(code=c,name=x['name'],source=mod,close=x['close'],open=op,
                             low=lo,high=hi,status=status))
    checked=dt.datetime.now(feed.CN)
    if checked.date()!=now.date():
        checked=now
    publish(out,dict(date=day,checked=checked.isoformat(timespec='seconds'),signal_date=sig['date'],
                     orders=plan,reason=reason,complete=not sig['pending'],rows=rows,quotes=q,
                     held=[{k:p.get(k) for k in ('code','name','source','qty','buy')} for p in latest['account']['held']]),
            opening=True)
    print(day,'开盘报价',len(q),'模拟委托',len(plan),reason)
    return 0 if latest['complete'] else 2

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--out',type=Path,default=OUT)
    p.add_argument('--date',help='指定收盘日，YYYY-MM-DD')
    p.add_argument('--open',action='store_true')
    p.add_argument('--force',action='store_true')
    a=p.parse_args()
    now=dt.datetime.now(feed.CN)
    if a.open:
        return morning(now.date().isoformat(),a.out,now,a.force)
    end=now.date()-dt.timedelta(days=int(now.hour<16))
    if not a.date and now.hour<16:
        while end.weekday()>4:
            end-=dt.timedelta(days=1)
    if a.date:
        ref=dt.date.fromisoformat(a.date)
        if ref>end or a.date!=ref.isoformat():
            p.error('指定日期尚未收盘或格式错误')
        end=ref
    key=end.isoformat()
    latest=a.out/'latest.json'
    last=read(latest) if latest.exists() else None
    if last and key<last['date']:
        if a.date:
            p.error('较早日期复算请指定新的 --out 路径')
        return 0
    if last and last['date']==key and last['complete'] and last.get('next_session') and not a.force:
        print(key,'已有完整结果')
        return 0
    if not a.date and end.weekday()>4 and last:
        return 0
    days,nxt=feed.sessions(key,previous=(not a.date and not last))
    if not days:
        print('交易所休市，跳过',key)
        return 0
    first=days[-1]
    if last:
        if last['date'] not in days:
            raise ValueError('账本断档超过回补范围，先逐段补齐')
        if last['date']!=days[-1]:
            idx=days.index(last['date'])
            first=days[idx+int(last['complete'])]
        if days.index(first)<67:
            raise ValueError('补算区间较长，请指定中间交易日分段补齐')
    if days[days.index(first)-1]<'2025-04-21':
        p.error('在线版按 2024H2 的可用日期限制。更早日期请用历史快照复核。')
    d,s=feed.history(days)
    result=replay(days,nxt,d,s,a.out,first)
    return 0 if result['complete'] and result['next_session'] else 2

if __name__=='__main__':
    raise SystemExit(main())
