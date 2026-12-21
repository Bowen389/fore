import datetime as dt
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from strategy import thresholds, check_open
from account import blank, make_plan, settle, fee, as_open
from report import read
import daily
import feed

def item(code='600001',**kw):
    x=dict(code=code,name='样本',amount=200000000,oneword=False,quality=2,turn=8.,cap=50.,
           close=1000,pos=30,vr5=2.,peers=['600010','600011'],leader='600010',
           industry_peers=['600010','600011'])
    x.update(kw)
    x['bands']=thresholds(25,30,x)
    return x

def op(price,**kw):
    return dict(dict(name='样本',pc=1000,open=price,cup=1100),**kw)

def signal(*xs):
    return dict(date='2026-12-21',pending=[],candidates=list(xs),
                universe={c:dict(close=1000) for c in [x['code'] for x in xs]+['600010','600011']})

class Gates(unittest.TestCase):
    def test_bands(self):
        x=item()
        self.assertEqual(x['bands'],{'C':[950,969],'W2':[1000,1050],'M2':[980,990]})
        self.assertEqual(thresholds(39,40,x)['C'],[950,979])
        self.assertNotIn('C',thresholds(20,30,x))
        self.assertIn('C',thresholds(20,30,item(vr5=2.5)))
        self.assertFalse(thresholds(40,41,x))
        self.assertFalse(item(oneword=True)['bands'])
        self.assertFalse(item(amount=99999999)['bands'])
        self.assertEqual(item(close=97)['bands']['C'],[93,94])
        for k in [dict(quality=1),dict(turn=15),dict(cap=150),dict(industry_peers=[])]:
            self.assertNotIn('M2',item(**k)['bands'])
        self.assertEqual(list(item(pos=40)['bands']),['M2'])

    def test_confirmation(self):
        sig=signal(item())
        for target,lead,peer,want in [(1000,1020,990,'W2'),(1050,1020,980,''),(1050,1019,1100,''),
                                      (980,1000,1001,'M2'),(990,999,1001,''),(991,1090,1090,'')]:
            q={'600001':op(target),'600010':op(lead),'600011':op(peer)}
            r=check_open(sig,q)
            self.assertEqual(r[0]['source'] if r else '',want)
            self.assertEqual(check_open(sig,q,blocked=True),[])

    def test_nontradable(self):
        for b in [op(950,pc=999),op(950,name='*ST风险'),op(950,cup=1050),op(0),op(1100)]:
            self.assertEqual(check_open(signal(item()),{'600001':b}),[])

    def test_core_priority(self):
        s=signal(item(),item('600002',amount=999999999))
        q={'600001':op(950),'600002':op(985),'600010':op(1010)}
        a=blank()
        plan,_=make_plan(s,q,a)
        self.assertEqual([x['code'] for x in plan],['600001'])
        q['600001']=op(999)
        self.assertEqual(make_plan(s,q,a)[0][0]['source'],'M2')
        a['held']=[dict(code='600099',source='C')]
        self.assertFalse(make_plan(s,q,a)[0])
        q['600001']=op(960)
        self.assertEqual(make_plan(s,q,a)[0][0]['source'],'C')
        a['held']=[]
        s['pending']=['missing']
        q['600001']=op(999)
        self.assertFalse(make_plan(s,q,a)[0])

    def test_c_slots(self):
        xs=[item(f'60000{i}',amount=2*10**8+i) for i in range(1,4)]
        for x in xs:
            x['bands']=thresholds(35,42,x)
        q={'600001':op(960),'600002':op(950),'600003':op(979)}
        a=blank()
        plan,_=make_plan(signal(*xs),q,a)
        self.assertEqual([x['code'] for x in plan],['600002','600001'])
        bars={c:dict(v,low=v['open'],close=980) for c,v in q.items()}
        state,orders,_=settle(a,plan,bars,'2026-12-22')
        self.assertEqual(state['cash'],100000)
        self.assertEqual(len(orders),2)
        self.assertEqual(state['fills'],0)
        self.assertEqual(as_open(bars),q)
        a['cash']=19000
        self.assertEqual(len(make_plan(signal(*xs),q,a)[0]),0)
        a['cash']=100000
        a['held']=[dict(code=str(i),source='W2') for i in range(4)]
        self.assertEqual(len(make_plan(signal(*xs),q,a)[0]),1)

    def test_ledger(self):
        c='600001'
        a=blank()
        bid,_=make_plan(signal(item()),{c:op(960)},a)
        state,orders,exits=settle(a,bid,{c:dict(op(960),low=959,close=1000)},'2026-12-22')
        self.assertEqual(orders[0]['qty'],2000)
        self.assertFalse(exits)
        self.assertEqual(a['cash'],100000)
        held,_,_=settle(state,[],{},'2026-12-23')
        self.assertEqual(held['equity'],state['equity'])
        held,_,exits=settle(held,[],{c:dict(pc=500,close=450,cdn=450)},'2026-12-24')
        self.assertFalse(exits)
        self.assertEqual(held['held'][0]['value'],18000)
        end,_,exits=settle(held,[],{c:dict(pc=450,close=495,cdn=405)},'2026-12-25')
        self.assertEqual(len(exits),1)
        self.assertFalse(end['held'])
        self.assertAlmostEqual(end['cash'],100000+19800-fee(19800,True)-19200-fee(19200))

class Operations(unittest.TestCase):
    def test_open_staleness(self):
        with patch.object(feed,'get',return_value=b'v_sh600001="";'):
            with self.assertRaises(ValueError):
                feed.opening({'600001'},'2026-12-22')

    def test_opening_and_idempotence(self):
        day='2026-12-22'
        import json
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            data=dict(signal=signal(item()),date='2026-12-21',next_session=day,account=blank(),complete=True)
            (root/'latest.json').write_text(json.dumps(data))
            at=dt.datetime(2026,12,22,9,32,tzinfo=feed.CN)
            with patch.object(feed,'month',return_value={day:True}),patch.object(feed,'opening',return_value={'600001':op(950)}) as get:
                self.assertEqual(daily.morning(day,root,at.replace(hour=8),False),0)
                self.assertEqual(daily.morning(day,root,at,False),0)
                self.assertEqual(daily.morning(day,root,at,False),0)
                self.assertEqual(get.call_count,1)
                self.assertEqual(read(root/'open/latest.json')['orders'][0]['source'],'C')
                self.assertEqual(read(root/'latest.json')['account'],blank())
                data['next_session']='2026-12-23'
                (root/'latest.json').write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    daily.morning(day,root,at,True)
if __name__=='__main__':
    unittest.main()
