"""Dated public data only. Prices in cents, volume in shares, amount in yuan."""
from __future__ import annotations
import datetime as dt
import io
import json
import os
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent
CACHE = Path(os.getenv('FIRSTBOARD_CACHE', ROOT/'.cache'))
CN = ZoneInfo('Asia/Shanghai')
SZSE = 'https://www.szse.cn/api/report/exchange/onepersistenthour/monthList'
TX = 'https://web.ifzq.gtimg.cn/appstock/app/newfqkline/get'
TDX = 'https://www.tdx.com.cn/products/data/data/g4day/'
DAY = dt.timedelta(days=1)
FIELDS = ['pc','open','high','low','close','volume','amount']
COD = np.dtype(dict(names=['code','seq','name','cup','cdn'],formats=['S6','<u2','S32','<f8','<f8'],
                    offsets=[0,32,40,118,126], itemsize=150))
MD = np.dtype(dict(names=FIELDS, formats=['<f8']*5+['<u8','<f8'],
                   offsets=[4,12,20,28,36,56,72], itemsize=512))

def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix+'.tmp')
    temp.write_bytes(content if isinstance(content,bytes) else content.encode('utf8'))
    temp.replace(path)

def get(url, params=None, timeout=18):
    for n in range(3):
        try:
            r = requests.get(url,params=params,timeout=(10,timeout),headers={'User-Agent':'Mozilla/5.0'})
            r.raise_for_status()
            return r.content
        except requests.RequestException as exc:
            if n==2 or (exc.response is not None and exc.response.status_code==404):
                raise
            time.sleep(2**n)

def month(key):
    path=CACHE/'calendar'/(key+'.json')
    if path.exists() and key<dt.datetime.now(CN).strftime('%Y-%m'):
        data=json.loads(path.read_bytes())
    else:
        data=json.loads(get(SZSE,{'month':key}))['data']
    flags={r['jyrq']:str(r['jybz'])=='1' for r in data if r['jyrq'].startswith(key)}
    y,m=map(int,key.split('-'))
    import calendar
    if len(flags)!=calendar.monthrange(y,m)[1]:
        raise ValueError(f'{key} 交易所日历不完整')
    write(path,json.dumps(data))
    return flags

def sessions(end, count=98, previous=False):
    day=dt.date.fromisoformat(end)
    if not previous and day.weekday()>4:
        return [],None
    cal=month(end[:7])
    if not previous and not cal[end]:
        return [],None
    dates=[k for k,v in cal.items() if v and k<=end]
    for _ in range(10):
        if len(dates)>=count:
            break
        day=day.replace(day=1)-DAY
        back=month(day.strftime('%Y-%m'))
        dates.extend(k for k,v in back.items() if v)
        cal.update(back)
    dates=sorted(set(dates))[-count:]
    if len(dates)!=count or (not previous and dates[-1]!=end):
        raise ValueError('交易日历史不足')
    after=sorted(k for k,v in cal.items() if v and k>dates[-1])
    if not after:
        try:
            nxt=(dt.date.fromisoformat(end).replace(day=28)+dt.timedelta(days=5)).strftime('%Y-%m')
            after=sorted(k for k,v in month(nxt).items() if v and k>dates[-1])
        except Exception:
            pass
    return dates,after[0] if after else None

def parse(data, day):
    stocks=[]
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for market,pfx in [('sh',('600','601','603','605')),('sz',('000','001','002','003'))]:
            base=market+day.replace('-','')[2:]
            if any(z.getinfo(base+ext).file_size>80_000_000 for ext in ['.cod','.md1']):
                raise ValueError('日线文件大小异常')
            codes=np.frombuffer(z.read(base+'.cod'),COD)
            bars=np.frombuffer(z.read(base+'.md1'),MD)
            if len(codes)!=len(bars) or codes['seq'].max()>=len(bars):
                raise ValueError('日线序号异常')
            def table(rows):
                values=bars[rows['seq']]
                a=pd.DataFrame(values)
                a['code']=rows['code'].astype(str)
                a['name']=[x.decode('gbk','replace').strip() for x in rows['name']]
                return a
            c=codes['code']
            if market=='sh':
                sec=table(codes[(c>=b'880301')&(c<=b'880497')])
                sec=sec.loc[sec.pc.gt(0)&sec.close.gt(0),['code','name','pc','close']].copy()
            rows=codes[pd.Series(c.astype(str)).str.startswith(pfx).to_numpy()]
            t=table(rows)
            for k in ['cup','cdn']:
                v=rows[k]
                t[k]=np.where((v>0)&(v<1e5),np.rint(v*100),0).astype(int)
            t=t[t[['pc','open','close','volume','amount']].gt(0).all(axis=1)].copy()
            for k in FIELDS[:5]:
                t[k]=(t[k]*100).round().astype(int)
            t['amount']=t.amount.round().astype('int64')
            t['volume']=t.volume.astype('int64')
            stocks.append(t)
    d=pd.concat(stocks,ignore_index=True)
    if (len(d)<2600 or d.code.duplicated().any() or not d.code.str.fullmatch(r'(?:60[0135]|00[0123])\d{3}').all()
        or (d.high<d[['open','close']].max(axis=1)).any() or (d.low>d[['open','close']].min(axis=1)).any()
        or (d.low<=0).any() or len(sec)<40 or sec.code.duplicated().any()):
        raise ValueError(f'{day} 日线/板块不完整')
    return d,sec

def daily(day):
    file=day.replace('-','')+'.zip'
    dest=CACHE/'zip'/file
    if dest.exists():
        try:
            return parse(dest.read_bytes(),day)
        except Exception:
            dest.unlink(missing_ok=True)
    raw=get(TDX+file,timeout=48)
    out=parse(raw,day)
    write(dest,raw)
    return out

def history(days):
    with ThreadPoolExecutor(5) as pool:
        data=list(pool.map(daily,days))
    return tuple(pd.concat([frames[k].assign(t=i) for i,frames in enumerate(data)],ignore_index=True)
                 for k in [0,1])

def turnover(code,day,close):
    key=('sh' if code.startswith('6') else 'sz')+code
    file=CACHE/'turn'/day/(code+'.json')
    if file.exists():
        old=json.loads(file.read_bytes())
        if old[:3]==[day,code,close]:
            return old[3]
    start=(dt.date.fromisoformat(day)-21*DAY).isoformat()
    try:
        b=json.loads(get(TX,{'param':f'{key},day,{start},{day},14,'}))['data'][key]['day']
        row=next(r for r in b if r[0]==day and round(float(r[2])*100)==close)
        val=float(row[7])
        if not 0<val<=150:
            raise ValueError('非法换手率')
    except Exception as exc:
        print('换手待核',day,code,type(exc).__name__)
        return None
    write(file,json.dumps([day,code,close,val]))
    return val

def opening(watch,day):
    """Read only today’s opening auction and reference price. Fail closed on stale responses."""
    codes=sorted(watch)
    out={}
    for i in range(0,len(codes),60):
        keys=[('sh' if c.startswith('6') else 'sz')+c for c in codes[i:i+60]]
        data=get('https://qt.gtimg.cn/q='+','.join(keys)).decode('gbk','replace')
        for line in data.splitlines():
            a=line.split('~')
            if len(a)<49 or a[2] not in watch or not a[30].startswith(day.replace('-','')):
                continue
            if a[30][8:14]<'092500':
                continue
            out[a[2]]=dict(name=a[1],pc=round(float(a[4])*100),open=round(float(a[5])*100),
                           cup=round(float(a[47] or 0)*100),cdn=round(float(a[48] or 0)*100))
    if set(codes)!=set(out):
        raise ValueError('缺少当日开盘报价，暂停排序 '+','.join(sorted(set(codes)-set(out))))
    return out
