"""オフラインの動作試験。実アカウント・実台帳への接続なし。"""
from datetime import datetime,timedelta
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parent
SCRIPT=ROOT/"skills/shinsotsu-hire/scripts"
sys.path.insert(0,str(SCRIPT))
import ledger as L
import google_bridge as G
import hire

HR='hr@example.invalid'
ADDR='a@example.invalid'
A='A-101'
B='A-102'
DATE='2020-01-01T07:00:00+09:00'
BASE=dict(app=A,person="U1",name="山田 花",email=ADDR,role="営業",year=2028,source="紹介A",
          stage="書類選考",task="連絡",due=DATE,detail="フリガナの確認")

class Cases(unittest.TestCase):
    def setUp(self):
        self.db=L.connect()
        self.addCleanup(self.db.close)
        L.load(self.db,[BASE],L.stamp(DATE))
        G.bind(self.db,dict(gmail=HR,calendar=HR))

    def event(self,kind,tok="u1",at="2020-01-01T08:00",**kw):
        return L.update(self.db,A,tok,L.stamp(at),kind,kw)

    def cur(self):
        return L.current(self.db,A)

    def attach(self):
        self.event("thread",thread_id="th1")

    def msg(self):
        return dict(app=A,account=HR,rev=self.cur()["rev"],
                    message={"id":"xyz","thread_id":"th1","from":"山田 花 <a@example.invalid>",
                             "received_at":"2020-01-01T07:30:00+09:00","label_ids":["INBOX"]},
                    kind='reply',data=dict(detail="面接候補",choices=["2035-03-01T15:00"]))

    def prepare(self,kind="draft"):
        return dict(app=A,account=HR,kind=kind,rev=self.cur()["rev"],authorized=True,to=ADDR,
                    subject="お名前の確認",inbox_checked=True,thread_id="th1")

    def slot(self):
        day=(datetime.now(L.JST)+timedelta(days=20)).strftime("%Y-%m-%dT")
        return dict(app=A,account=HR,rev=self.cur()["rev"],kind="calendar",authorized=True,
            choices=[day+"14:00:00+09:00"],panel=["primary","panel@example.invalid"],minutes=45,
            panel_confirmed=True,student_confirmed=True,invite_student=True,checked_at=L.stamp(),
            availability=dict(time_min=day+"13:00:00+09:00",time_max=day+"16:00:00+09:00",
                calendars=[dict(calendar_id="primary",busy=[dict(start=day+"04:30:00Z",end=day+"05:00:00Z")]),
                           dict(calendar_id="panel@example.invalid",busy=[])]))

    def test_demo(self):
        morning=hire.demo()
        later=hire.demo("2027-06-14T10:00")
        self.assertEqual((morning["応募者数"],morning["応募件数"]),(6,7))
        self.assertEqual([len(morning[k]) for k in L.ACTIONS],[1,3,3])
        self.assertEqual([len(later[k]) for k in L.ACTIONS],[0,4,3])
        self.assertTrue(any("ヒナ" in x["対応"] for x in later["社内で対応"]))
        self.assertEqual([s["状態"] for s in morning["面接候補 A-106"]],["重複","候補（未確定）"])

    def test_duplicate_people(self):
        L.load(self.db,[BASE,dict(BASE,app=B,role="開発"),
                        dict(BASE,app="A-103",person="U2",email="b@example.invalid")],L.stamp())
        self.event("withdraw",reason="本人から辞退")
        d=L.brief(self.db,L.stamp())
        self.assertEqual((d["応募者数"],d["応募件数"],len(d[L.ACTIONS[0]])),(2,3,2))

    def test_conflicting_identity(self):
        for record in (dict(BASE,name="別人"),dict(BASE,app=B),dict(BASE,person="U2",app=B)):
            with self.assertRaises(ValueError):
                L.load(self.db,[record],L.stamp())

    def test_rev_and_out_of_order(self):
        self.attach()
        with self.assertRaises(ValueError):
            L.update(self.db,A,"c",L.stamp(),"task",dict(task="なし"),expected=1)
        self.event("withdraw","w",reason="本人が辞退")
        with self.assertRaises(ValueError):
            self.event("stage","s",stage="入社",reason="確認")

    def test_reviewer(self):
        self.event("reviewers",reviewers=["鈴木","青木"],due=DATE)
        self.event("evaluation","u2",reviewer="鈴木")
        self.assertEqual(self.cur()['pending'],["青木"])
        with self.assertRaises(ValueError):
            self.event("stage","s",stage="入社",reason="決定")
        self.assertNotIn("鈴木",L.classify(self.cur(),L.stamp())[1])

    def test_doc(self):
        self.event("document",document="履歴書",version=1)
        self.event("approve","d1",document="履歴書",version=1)
        for _ in range(2):
            self.event("document","d2",document="履歴書",version=2)
        self.assertEqual(self.cur()["docs"]["履歴書"],dict(received=2,approved=1,note=""))
        with self.assertRaises(ValueError):
            self.event("document","d2",document="履歴書",version=3)

    def test_no_early_nudge(self):
        self.event("task",task="回答待ち",detail="承諾を確認",due="2030-01-02T18:00")
        self.assertEqual(L.classify(self.cur(),L.stamp("2030-01-02T17:59"))[0],2)
        self.assertEqual(L.classify(self.cur(),L.stamp("2030-01-02T18:00"))[0],0)

    def test_query_jst(self):
        q=G.mail_plan(self.db,dict(account=HR,app=A,since="2020-01-01T09:00",until="2020-01-02T09:00"))
        self.assertEqual(q["query"],"from:a@example.invalid after:1577836799 before:1577923200")

    def test_duplicate_gmail(self):
        self.attach()
        p=self.msg()
        G.gmail(self.db,p)
        self.assertEqual(G.gmail(self.db,p)["処理"],"反映済み")
        self.assertEqual(self.cur()["task"],"社内確認")
        self.assertEqual(len(self.cur()["choices"]),1)
        with self.assertRaises(ValueError):
            G.gmail(self.db,dict(p,kind="withdraw",data={"reason":"違う解釈"}))

    def test_block_bad_gmail(self):
        with self.assertRaises(ValueError):
            G.gmail(self.db,self.msg())
        self.attach()
        for diff in ({"from":"not@example.invalid"},{"thread_id":"bad"},{"label_ids":["DRAFT"]}):
            p=self.msg()
            p["message"].update(diff)
            with self.assertRaises(ValueError):
                G.gmail(self.db,p)
        with self.assertRaises(ValueError):
            G.gmail(self.db,dict(self.msg(),account="other@example.invalid"))

    def test_stale_gmail(self):
        self.attach()
        self.event("stage","later",stage="一次面接",reason="人事が確認")
        with self.assertRaises(ValueError):
            G.gmail(self.db,self.msg())

    def test_missing_availability(self):
        for issue in ("missing","errors","partial"):
            p=self.slot()
            d=p["availability"]
            if issue=="missing":
                d["calendars"].pop()
            elif issue=="errors":
                d["calendars"][0]["errors"]=[{"reason":"forbidden"}]
            else:
                d["time_max"]=p["choices"][0]
            with self.assertRaises(ValueError):
                G.check_slots(self.db,p)

    def test_touching_boundaries(self):
        p=self.slot()
        self.assertFalse(G.check_slots(self.db,p)[0]["重複"])
        p["buffer"]=1
        self.assertTrue(G.check_slots(self.db,p)[0]["重複"])

    def test_unconfirmed_calendar(self):
        for changes in ({"student_confirmed":False},{"panel_confirmed":False},{"authorized":False},{"checked_at":DATE}):
            with self.assertRaises(ValueError):
                G.reserve(self.db,dict(self.slot(),**changes))

    def test_cross_application(self):
        L.load(self.db,[dict(BASE,app=B,role="開発")],L.stamp(DATE))
        p=self.slot()
        out=G.reserve(self.db,p)
        cross=dict(p,app=B,rev=L.current(self.db,B)["rev"])
        with self.assertRaises(ValueError):
            G.reserve(self.db,cross)
        G.receipt(self.db,dict(account=HR,opid=out["opid"],state="done",remote_id="calendar77"))
        self.assertTrue(G.check_slots(self.db,cross)[0]["重複"])

    def test_mail_receipt(self):
        self.attach()
        p=self.prepare()
        oid=G.reserve(self.db,p)["opid"]
        with self.assertRaises(ValueError):
            G.reserve(self.db,p)
        self.assertEqual(len(L.brief(self.db,L.stamp())["本人に連絡"]),0)
        receipt=dict(account=HR,opid=oid,state="done",remote_id="draft01")
        G.receipt(self.db,receipt)
        self.assertEqual(G.receipt(self.db,receipt)["状態"],"反映済み")
        with self.assertRaises(ValueError):
            G.reserve(self.db,p)
        oid=G.reserve(self.db,self.prepare('send'))["opid"]
        G.receipt(self.db,dict(receipt,opid=oid,remote_id="sent01",thread_id="th1"))
        self.assertEqual(self.cur()["task"],"なし")

    def test_wrong_recipient(self):
        self.attach()
        for changes in ({"to":"oops@example.invalid"},{"inbox_checked":False},{"authorized":False}):
            with self.assertRaises(ValueError):
                G.reserve(self.db,dict(self.prepare(),**changes))

    def test_external_failure(self):
        self.attach()
        oid=G.reserve(self.db,self.prepare())["opid"]
        p=dict(account=HR,opid=oid,state="failed")
        with self.assertRaises(ValueError):
            G.receipt(self.db,p)
        G.receipt(self.db,dict(p,confirmed_absent=True))
        self.assertTrue(G.reserve(self.db,self.prepare())["opid"])

    def test_start_and_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            def cli(*args,payload=None,ok=True):
                cmd=[sys.executable,'-B',str(SCRIPT/'hire.py'),*args]
                if payload is not None:
                    cmd.append("--stdin")
                p=subprocess.run(cmd,cwd=tmp,capture_output=True,input=json.dumps(payload).encode())
                self.assertEqual(p.returncode,0 if ok else 2,p.stderr)
                return json.loads(p.stdout if ok else p.stderr)
            self.assertEqual(cli("start")["応募件数"],0)
            cli("import",payload=dict(rows=[BASE]))
            self.assertEqual(cli("status")["応募件数"],0)
            cli("import","--apply",payload=dict(rows=[BASE,dict(BASE,name="矛盾")]),ok=False)
            self.assertEqual(cli("status")["応募件数"],0)
            for _ in range(2):
                cli("import","--apply",payload=dict(rows=[BASE]))
            self.assertEqual(cli("start")["応募件数"],1)
            self.assertFalse(cli("agency",payload=dict(source="紹介A")))
            cli("event","--apply",payload=dict(app=A,rev=1,event="P-1",at=L.stamp(),kind="publish",data={"status":"書類選考"}))
            self.assertEqual(cli("agency",payload=dict(source="紹介A")),[{"応募番号":A,"職種":"営業","公開済みの進捗":"書類選考"}])
            self.assertFalse(cli("agency",payload=dict(source="紹介B")))
            self.assertEqual(len(cli("find",payload=dict(name="山田花"))),1)
            b=cli("backup")["検証済みバックアップ"]
            con=L.sqlite3.connect(b)
            self.assertEqual(L.current(con_with_rows(con),A)['name'],BASE['name'])
            con.close()
            self.assertEqual(cli('status')['DB検査'],'ok')
            self.assertFalse((root/'hiring.sqlite3').exists())

    def test_html(self):
        d=hire.demo()
        d[L.ACTIONS[0]][0]['氏名']='<script>bad</script>'
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'sample.html'
            hire.web(d,p)
            self.assertNotIn('<script>',p.read_text(encoding='utf8'))
            with self.assertRaises(FileExistsError):
                hire.web(d,p)

    def test_cp932(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"input.csv"
            p.write_bytes((','.join(L.HEADERS)+'\n'+','.join(str(BASE[k]) for k in L.KEYS)).encode("cp932"))
            self.assertEqual(L.read_rows(p)[0]["name"],BASE['name'])

def con_with_rows(con):
    con.row_factory=L.sqlite3.Row
    return con

if __name__=='__main__':
    unittest.main()
