#!/usr/bin/env python3
"""新卒採用アシスタント。Python 標準ライブラリのみ。"""
import argparse
import csv
import html
import json
import os
from pathlib import Path
import sqlite3
import sys
import ledger as L
import google_bridge as G

VERSION="0.1.0"
BASE=Path(__file__).resolve().parents[1]
WRITES=("import","event","bind","gmail","reserve","receipt")
QUERIES=("status","today","show","find","agency","stats","history","operations","mail-plan","calendar-plan","slots")
LOCAL=("task","stage","withdraw","document","approve","reviewers","evaluation","reply","thread","cancel","publish")

def daily(db,at,year):
    d=L.brief(db,at,year)
    d['外部結果の確認待ち']=[dict(r) for r in db.execute(
        "SELECT app,kind,opid FROM operations WHERE state='pending' ORDER BY created")]
    return d

def demo(at=None):
    fixture=json.loads((BASE/'assets'/'demo.json').read_text(encoding='utf-8'))
    db=L.connect()
    try:
        L.load(db,fixture["rows"],L.stamp(fixture['base']))
        at=L.stamp(at or fixture["now"])
        for e in fixture["events"]:
            if L.stamp(e["at"])<=at:
                L.update(db,e["app"],e["event"],L.stamp(e["at"]),e["kind"],e["data"])
        d=daily(db,at,None)
        d.update({"デモ":fixture["company"],"担当":fixture["owner"]})
        if any(x['候補日時'] for x in d['社内で対応']):
            d["面接候補 A-106"]=G.check_slots(db,fixture["meet"],at)
        return d
    finally:
        db.close()

def web(d,path):
    esc=lambda x:html.escape(str(x),quote=True)
    L.require(path.suffix.lower()=='.html',"保存先は .html を指定してください。")
    content="""<!DOCTYPE html><html lang="ja"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>本日の採用業務</title><style>
*{box-sizing:border-box}body{margin:0;background:#f2f5fa;color:#11294b;font:15px/1.65 system-ui,sans-serif}
main{max-width:1000px;margin:auto;padding:24px}header{border-radius:16px;background:#102f57;color:white;padding:24px 28px}
h1{font-size:26px;margin:6px 0}h2{font-size:17px;margin:24px 0 8px}section{background:white;border:1px solid #dce4f0;
border-radius:12px;padding:4px 18px;overflow-wrap:anywhere}article{display:grid;grid-template-columns:29% 1fr;
border-bottom:1px solid #dee5ef;gap:12px;padding:12px 0;break-inside:avoid}article:last-child{border:0}
small{display:block;color:#506883}strong{font-size:21px}aside{background:#e2f6ef;padding:15px;border-radius:12px}
@media(max-width:620px){main{padding:12px}article{grid-template-columns:1fr;gap:0}}
@media print{body{background:white;font-size:10pt}main{padding:0}header{color:#11294b;border:1px solid #11294b}
h2{break-after:avoid}article{padding:6px 0}}</style><main>"""
    content+=f"<header>{esc(d.get('デモ','新卒採用'))} ｜ {esc(L.datefmt(d['基準時刻']))} 時点（日本時間）<h1>本日の採用業務</h1>"
    content+=f"応募者 <strong>{d['応募者数']}</strong> 名　応募 <strong>{d['応募件数']}</strong> 件　本人への連絡 <strong>{len(d[L.ACTIONS[0]])}</strong> 件</header>"
    if d["外部結果の確認待ち"]:
        content+="<p>外部操作の結果が未確認です。再送前に照合してください。</p>"
    for category,color in zip(L.ACTIONS,('#ac4212','#154dbc','#086d61')):
        content+=f'<h2 style="color:{color}">{category}　{len(d[category])}件</h2><section>'
        for r in d[category]:
            due=L.datefmt(r['期限']) if r['期限'] else ''
            left=esc(r['氏名'])+"<small>"+esc(r['応募番号'])+' ｜ '+esc(r['職種'])+'</small>'
            right=esc(r['対応'])+'<small>'+esc(r['段階'])+'　'+esc(due)+'</small>'
            content+=f'<article><div><b>{left}</b></div><div>{right}</div></article>'
        content+=('</section>' if d[category] else '<p>該当なし</p></section>')
    if "面接候補 A-106" in d:
        content+="<h2>中村さんの面接候補</h2><aside>"
        for item in d["面接候補 A-106"]:
            content+=esc(L.datefmt(item['start']))+' 〜 '+esc(L.parse(item['end']).strftime('%H:%M'))+'　'+esc(item["状態"])+"<br>"
        content+="</aside>"
    content+="<p>社内用　｜　台帳の集計です。メール送信・予定登録は行っていません。</p></main></html>"
    with path.open("x",encoding="utf-8") as f:
        f.write(content)

def apply_event(db,p):
    L.require(p["kind"] in LOCAL,"許可された更新種別を指定してください。")
    L.require(type(p.get('rev')) is int, "show で最新の rev を確認してください。")
    app=L.key(p['app'])
    change=p['data']
    at=L.stamp(p['at'])
    L.require(at<=L.stamp(),"将来の記録は使用できません。予定は期限に指定してください。")
    if p['kind']=='thread':
        tid=L.key(change['thread_id'])
        L.require(not any(tid in q['threads'] for q in L.all_rows(db,'9999') if q['app']!=app),
                  "別の応募に紐づいたスレッドです。")
    if p['kind']=='cancel':
        L.check_fields(change,['id'])
        L.key(change['id'])
    return L.update(db,app,"manual:"+L.key(p['event']),at,p['kind'],change,p['rev'])

def perform(db,args,p):
    op=args.command
    when=L.stamp(args.at)
    if op=='import':
        L.require(when<=L.stamp(),"取込基準日時が未来です。")
        return L.load(db,L.read_rows(args.file) if args.file else p['rows'],when)
    if op=='event':
        return apply_event(db,p)
    if op=='status':
        return {"版":VERSION,"DB検査":db.execute("PRAGMA quick_check").fetchone()[0],
                "応募件数":db.execute("SELECT COUNT(*) FROM applications").fetchone()[0],
                "アカウント設定":bool(db.execute("SELECT 1 FROM settings WHERE k='account'").fetchone()),
                "注意":"接続の成否はCodexで別途確認してください。"}
    if op=='today':
        return daily(db,when,args.year)
    if op=='find':
        needle=''.join(L.clean(p['name']).split())
        return [{"応募番号":r['app'],"氏名":r['name'],"職種":r['role'],"選考段階":r['stage'],"卒年":r["year"]}
                for r in L.all_rows(db,when,args.year) if needle in ''.join(r["name"].split())]
    if op=='agency':
        company=L.clean(p['source'])
        return [{"応募番号":r['app'],"職種":r['role'],"公開済みの進捗":r["public"]}
                for r in L.all_rows(db,when,args.year) if r["source"]==company and r.get("public")]
    if op=='stats':
        return L.summary(db,when,args.year)
    if op=='show':
        return L.current(db,args.app or p['app'],when)
    if op=='history':
        return [dict(r) for r in db.execute("SELECT seq,app,at,event,kind,patch FROM history WHERE app=? AND at<=? ORDER BY seq",
            (L.key(args.app or p['app']),when))]
    if op=='operations':
        return [dict(r) for r in db.execute("SELECT opid,app,rev,kind,state,created,remote_id,finished FROM operations ORDER BY created")]
    if op=='calendar-plan':
        G.verify(db,p)
        return G.calendar_query(p)
    if op=='slots':
        G.verify(db,p)
        return G.check_slots(db,p,when)
    return {'mail-plan':G.mail_plan,'gmail':G.gmail,'reserve':G.reserve,'receipt':G.receipt,'bind':G.bind}[op](db,p)

def run(args,p):
    if args.command=="demo":
        return demo(args.at)
    root=L.home_path(args.home)
    db=L.connect(root,create=args.command=="start")
    try:
        if args.command=="start":
            return {"版":VERSION,"台帳":str(root/"hiring.sqlite3"),
                    "応募件数":db.execute("SELECT count(*) FROM applications").fetchone()[0],
                    "接続":"別途CodexでGmailとGoogleカレンダーを確認","実演":demo()}
        if args.command=="backup":
            return {"検証済みバックアップ":L.backup(db,root)}
        write=args.command in WRITES
        db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        result=perform(db,args,p)
        if write and args.apply:
            db.commit()
            return {"実行":"確定","結果":result}
        db.rollback()
        if write:
            if args.command=="reserve":
                result.pop('opid',None)
                result["状態"]="確認用。外部操作は禁止"
            return {"実行":"プレビュー・未保存","結果":result}
        return result
    finally:
        db.close()

def main():
    os.umask(0o077)
    for stream in [sys.stdin,sys.stdout,sys.stderr]:
        if hasattr(stream,"reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap=argparse.ArgumentParser(description="日本国内の新卒採用台帳")
    ap.add_argument("command",choices=("start","demo","backup")+QUERIES+WRITES)
    ap.add_argument("--home",help="台帳用フォルダー")
    ap.add_argument("--file",help="取込用CSV")
    ap.add_argument("--app",help="応募番号")
    ap.add_argument("--year",type=int,help="卒年")
    ap.add_argument("--at",help="集計・取込の基準日時。時差省略時は日本時間")
    ap.add_argument("--stdin",action="store_true",help="JSONを標準入力から受け取る")
    ap.add_argument("--apply",action="store_true",help="確認済みの更新を確定")
    ap.add_argument("--html",type=Path,help="新規の社内用HTMLに出力")
    args=ap.parse_args()
    try:
        L.require(not args.apply or args.command in WRITES,"この処理に --apply は使えません。")
        L.require(not args.html or args.command in ("demo","today"),"HTMLはdemo・todayのみです。")
        L.require(not args.file or args.command=="import","CSV取込はimportです。")
        L.require(not args.at or args.command in ("demo","import","today","stats","show","history","slots"),
                  "この処理では基準日時を指定できません。")
        p=json.load(sys.stdin) if args.stdin else {}
        L.require(isinstance(p,dict),"JSONオブジェクトで指定してください。")
        result=run(args,p)
        if args.html:
            web(result,args.html)
        print(json.dumps(result,ensure_ascii=False,indent=2))
    except (KeyError,ValueError,TypeError,AttributeError,IndexError,OverflowError,csv.Error,OSError,sqlite3.Error) as e:
        print(json.dumps({"エラー":str(e) if isinstance(e,ValueError) else
              "入力・権限・台帳を確認してください。"+type(e).__name__,"状態":"処理中止"},ensure_ascii=False),file=sys.stderr)
        return 2
    return 0

if __name__=="__main__":
    sys.exit(main())
