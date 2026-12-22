from __future__ import annotations
import json
from pathlib import Path
from feed import ROOT,write

OUT=ROOT/'reports'

def read(path):
    return json.loads(path.read_text(encoding='utf8'))

def money(cents):
    return f'{cents/100:.2f}'

def fmt_orders(rows,opening=False):
    if not rows:
        return ['本次没有模拟委托。']
    lines=['| 顺序 | 代码 | 名称 | 模块 | 限价 | 股数 | 状态 |','|---:|---|---|---|---:|---:|---|']
    for i,r in enumerate(rows,1):
        state='仅开盘核对' if opening else ('模拟成交' if r['filled'] else '未成交')
        lines.append(f"| {i} | {r['code']} | {r['name']} | {r['source']} | {money(r['price'])} | {r['qty']} | {state} |")
    return lines

def render(d):
    day=d['date'];s=d['signal'];m=s['market'];a=d['account']
    blocked=any(p['source']=='C' for p in a['held'])
    gate='通过' if m['gate'] else '关闭'
    status='完整' if d['complete'] else '部分数据待核'
    lines=[f"# 首板 C / M2 / W2 · {day} 收盘", '', f"**下一交易日 {d['next_session'] or '日期待确认'}　|　{status}　|　情绪门控{gate}**",'',
        f"沪深主板触板 {m['touched']} 只，封住 {m['sealed']} 只，炸板 {m['failed']} 只。炸板率 **{m['rate']:.2f}%**，上日 {m['prev_rate']:.2f}%。首板 {m['first']} 只。",
        '',f"情绪分 {m['score'] if m['score'] is not None else '缺失'} / 5，仅观察。最高 {m['height']} 板，上涨占比 {m['breadth']:.2f}%。",'']
    if not m['gate']:
        lines+=['炸板率未低于 40%，下一交易日不新开仓。','']
    if blocked:
        lines+=['**收盘仍持有 C，下一交易日 M2 和 W2 仅展示，暂停补位。**','']
    else:
        lines+=['C 有开盘候选时只做 C。无 C 候选且上日未持有 C 时，M2 和 W2 才参与合并排序。','']
    if s.get('unmapped'):
        lines+=['> 历史行业表未覆盖，以下股票跳过 M2 初筛，保留其他模块的独立判断。'+'、'.join(s['unmapped']),'']
    if s['pending']:
        lines+=['> 待核验项　'+'、'.join(s['pending']),'']
    for mod,label in [('C','低位低开'),('M2','温和低开'),('W2','弱转强')]:
        pool=[r for r in s['candidates'] if mod in r['bands']]
        lines += [f"## {mod} {label} · {len(pool)} 只",'']
        if not pool:
            lines+=['无已确认候选。','']
            continue
        lines+=['| 序 | 股票 | 收盘 | 次日开盘区间（元） | 成交额（亿） | 60 日位置 | 5 日量比 | 附加条件 |',
                '|---:|---|---:|---|---:|---:|---:|---|']
        for i,r in enumerate(pool,1):
            lo,hi=r['bands'][mod]
            check='核对开盘缺口'
            if mod=='M2':
                check=f"换手 {r['turn']:.2f}% · 流通 {r['cap']:.2f} 亿 · 行业 {r['industry']} 其他封板股开盘中位数为正"
            if mod=='W2':
                lead=r['leader']
                check=f"{lead} {s['universe'][lead]['name']} 高开至少 2%，同组其他封板股中位数为正"
            if r['close']<100:
                check+=' · **收盘低于 1 元，须核对终止上市风险**'
            if day=='2026-12-21' and r['code']=='002506':
                check+=' · [立案公告](https://static.cninfo.com.cn/finalpage/2026-12-16/1225728698.PDF)'
            if day=='2026-12-21' and r['code']=='002482':
                check+=' · [风险公告](https://static.cninfo.com.cn/finalpage/2026-12-21/1225734157.PDF)'
            lines.append(f"| {i} | {r['code']} {r['name']} | {money(r['close'])} | **{money(lo)}～{money(hi)}** | {r['amount']/1e8:.2f} | {r['pos']:.2f}% | {r['vr5']:.2f} | {check} |")
        lines+=['']
    lines+=['区间按分取整，含两端。只核对正式开盘价，参考前收改变或风险警示、停牌、开盘涨跌停均跳过。以上为机械预选，未自动过滤全部监管公告。','',
            '## 当日模拟账本','',d['reason'],'']+fmt_orders(d['orders'])+['']
    for r in d['exits']:
        lines+=[f"- 已退出 {r['code']} {r['name']}，{r['qty']} 股，收盘 {money(r['price'])} 元，净盈亏 {r['profit']:+,.2f} 元。"]
    for r in a['held']:
        lines+=[f"- 持有 {r['source']} · {r['code']} {r['name']}，{r['buy']} 模拟买入 {r['qty']} 股，成本价未含费 {money(r['price'])} 元。{r.get('delay','下一可卖交易日收盘退出')}。"]
    if d.get('history_issues'):
        lines+=['','> 以下日期补充模块行情未补齐，已暂停当日补位。模拟账本保留这些缺口。'+'、'.join(d['history_issues'])]
    lines+=['',f"模拟现金 {a['cash']:,.2f} 元，权益 {a['equity']:,.2f} 元。累计委托 {a['orders']}，成交 {a['fills']}，平仓 {a['closed']}，盈利 {a['wins']}。",'',
        '只用于研究。盘后账本以通达信日线独立回放，未连接券商。M2 以历史行业快照为准，未映射的同伴不参与行业中位数。']
    return '\n'.join(lines)+'\n'

def publish(out,d,opening=False):
    out=Path(out)
    if opening:
        title=f"# 首板开盘核对 · {d['date']}"
        note=f"使用 {d['signal_date']} 的收盘预选。北京时间 {d['checked']} 复核。{d['reason']}。"
        if not d['complete']:
            note+=' 部分数据待核，补充模块暂停。'
        lines=[title,'',note,'']+fmt_orders(d['orders'],True)
        for p in d['held']:
            lines+=['',f"上日模拟持仓 {p['code']} {p['name']}，{p['qty']} 股。按收盘退出规则处理，停牌或收盘跌停顺延。"]
        if d['rows']:
            lines+=['','## 逐只核对','','| 模块 | 股票 | 首板收盘 | 开盘区间 | 正式开盘 | 结果 |',
                    '|---|---|---:|---|---:|---|']
            for r in sorted(d['rows'],key=lambda x:x['source']):
                op=money(r['open']) if r['open'] else '—'
                lines.append(f"| {r['source']} | {r['code']} {r['name']} | {money(r['close'])} | {money(r['low'])}～{money(r['high'])} | {op} | {r['status']} |")
        lines+=['','仅核对正式开盘价。暂停补位的候选无需取价，以横线标记。盘后用日线确认模拟成交，未成交不替补。','']
        md='\n'.join(lines)
        out=out/'open'
    else:
        md=render(d)
    js=json.dumps(d,ensure_ascii=False,allow_nan=False,indent=2)+'\n'
    latest=out/'latest.json'
    keys=[d['date']]
    if not latest.exists() or read(latest)['date']<=d['date']:
        keys+=['latest']
    for key in keys:
        write(out/(key+'.md'),md)
        write(out/(key+'.json'),js)
