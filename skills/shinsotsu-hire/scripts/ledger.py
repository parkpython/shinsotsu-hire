"""新卒採用台帳。日時は日本時間に正規化し、更新履歴を残す。"""
import csv
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import re
import sqlite3

JST = timezone(timedelta(hours=9))
STAGES = ("応募受付", "説明会予約", "説明会参加", "書類選考", "適性検査", "一次面接",
          "二次面接", "最終面接", "内々定", "内々定承諾", "内定", "内定承諾", "入社", "辞退", "不合格")
FINAL = ("辞退", "入社", "不合格")
ACTIONS = ("本人に連絡", "社内で対応", "本日の対応なし")
KINDS = ("連絡", "面接調整", "提出依頼", "評価回収", "社内確認", "回答待ち", "なし")
HEADERS = "応募番号,応募者番号,氏名,メール,卒年,職種,経路,選考段階,タスク,期限,内容".split(",")
KEYS = "app person name email year role source stage task due detail".split()
SCHEMA = """
CREATE TABLE IF NOT EXISTS persons(
 person TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS contact ON persons(email);
CREATE TABLE IF NOT EXISTS applications(
 app TEXT PRIMARY KEY, person TEXT NOT NULL REFERENCES persons(person),
 year INTEGER NOT NULL, role TEXT NOT NULL, source TEXT NOT NULL, initial TEXT NOT NULL,
 UNIQUE(person,year,role));
CREATE TABLE IF NOT EXISTS history(
 seq INTEGER PRIMARY KEY, event TEXT UNIQUE NOT NULL, app TEXT NOT NULL REFERENCES applications(app),
 at TEXT NOT NULL, kind TEXT NOT NULL, patch TEXT NOT NULL, snapshot TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS timeline ON history(app,at,seq);
CREATE TABLE IF NOT EXISTS operations(
 opid TEXT PRIMARY KEY, app TEXT NOT NULL REFERENCES applications(app), rev INTEGER NOT NULL,
 kind TEXT NOT NULL, state TEXT NOT NULL, created TEXT NOT NULL,
 params TEXT NOT NULL, remote_id TEXT, finished TEXT, UNIQUE(kind,remote_id));
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT NOT NULL);
PRAGMA user_version=1;
"""

def require(cond, msg):
    if not cond:
        raise ValueError(msg)

def clean(x, n=150, required=True):
    require(isinstance(x,str), "文字列が必要です。")
    x=x.strip()
    require((x or not required) and len(x)<=n and not re.search(r"[\x00-\x1f\x7f]",x),
            "項目が空、長すぎる、または制御文字を含みます。")
    return x

def key(s):
    s=clean(s,180)
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:@+-]*",s), "識別子の形式を確認してください。")
    return s

def address(s):
    s=clean(s,254).lower()
    require(re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+",s),
            "メールアドレスを確認してください。")
    return s

def parse(t):
    t=clean(t,40)
    require(re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d\d:\d\d(:\d\d(\.\d{1,6})?)?(Z|[+-]\d\d:\d\d)?",t),
            "日時には年月日と時刻を指定してください。")
    d=datetime.fromisoformat(t.replace("Z","+00:00"))
    return d.astimezone(JST) if d.tzinfo else d.replace(tzinfo=JST)

def stamp(t=None):
    return (parse(t) if t is not None else datetime.now(JST)).isoformat(timespec="microseconds")

def datefmt(t):
    dt=parse(t)
    return f"{dt.month}月{dt.day}日（{'月火水木金土日'[dt.weekday()]}）{dt:%H:%M}"

def pack(obj):
    return json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(",",":"))

def home_path(custom=None):
    root=Path(custom or os.environ.get("SHINSOTSU_HOME") or Path.cwd()/".shinsotsu-hire").expanduser()
    require(not root.is_symlink() and not (root/"hiring.sqlite3").is_symlink(), "台帳のリンク先を確認してください。")
    return root

def connect(root=None, create=False):
    target=":memory:"
    if root is not None:
        target=root/"hiring.sqlite3"
        if create:
            root.mkdir(mode=0o700,parents=True,exist_ok=True)
        else:
            require(target.is_file(),"台帳がありません。作業フォルダーを確認し、初回は start を実行してください。")
    db=sqlite3.connect(str(target),timeout=8,isolation_level=None)
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    version=db.execute("PRAGMA user_version").fetchone()[0]
    if not version and (create or root is None):
        require(not db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchone(),"既存の台帳を確認してください。")
        db.executescript("BEGIN IMMEDIATE;"+SCHEMA+"COMMIT;")
    else:
        require(version==1,"未対応の台帳バージョンです。")
    return db

def backup(db,root):
    folder=root/"backups"
    require(not folder.is_symlink(),"バックアップ先を確認してください。")
    folder.mkdir(exist_ok=True,mode=0o700)
    dest=folder/(datetime.now(JST).strftime("%Y%m%d-%H%M%S-%f")+".sqlite3")
    with dest.open('xb'):
        pass
    clone=sqlite3.connect(str(dest))
    try:
        db.backup(clone)
        require(clone.execute("PRAGMA integrity_check").fetchone()[0]=="ok","バックアップ検証失敗")
    finally:
        clone.close()
    return str(dest)

def read_rows(path):
    raw=Path(path).read_bytes()
    try:
        s=raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        s=raw.decode("cp932")
    reader=csv.DictReader(io.StringIO(s,newline=""),strict=True)
    require(sorted(reader.fieldnames or [])==sorted(HEADERS),"CSVの見出しは「"+"、".join(HEADERS)+"」です。")
    rows=[]
    for i,r in enumerate(reader,2):
        require(None not in r and None not in r.values(), f"CSV {i}行目の列数が不正です。")
        rows.append(dict(zip(KEYS,[r[h].strip() for h in HEADERS])))
    return rows

def check_fields(d,allowed):
    require(isinstance(d,dict) and set(d)<=set(allowed),"入力形式またはフィールド名を確認してください。")

def task_data(row):
    k=row['task']
    require(k in KINDS, "タスクを確認してください。")
    due=stamp(row['due']) if row.get('due') else None
    require(k=='なし' or due,"タスクには期限が必要です。")
    return dict(task=k,due=due,detail=clean(row.get("detail",""),480,k!="なし"))

def save(db,app,event,at,kind,patch,state):
    db.execute("INSERT INTO history(event,app,at,kind,patch,snapshot) VALUES(?,?,?,?,?,?)",
               (event,app,at,kind,pack(patch),pack(state)))

def load(db,rows,at):
    count=0
    for index,r in enumerate(rows,1):
        try:
            check_fields(r,KEYS)
            a,person=key(r['app']),key(r['person'])
            name=clean(r['name'])
            email=address(r['email']) if r.get('email') else ""
            year=int(r['year'])
            require(2000<=year<=2199,"卒年を確認してください。")
            core=dict(person=person,year=year,role=clean(r['role']),source=clean(r['source']))
            require(r['stage'] in STAGES,"選考段階を確認してください。")
            initial=dict(**core,stage=r['stage'],**task_data(r))
            stored=db.execute("SELECT name,email FROM persons WHERE person=?",(person,)).fetchone()
            if stored:
                require(tuple(stored)==(name,email),"同じ応募者番号に異なる氏名またはアドレスがあります。")
            else:
                if email:
                    require(not db.execute("SELECT 1 FROM persons WHERE email=?",(email,)).fetchone(),
                            "同じアドレスに別の応募者番号があります。名寄せを確認してください。")
                db.execute("INSERT INTO persons VALUES(?,?,?)",(person,name,email))
            old=db.execute("SELECT initial FROM applications WHERE app=?",(a,)).fetchone()
            if old:
                require(old[0]==pack(initial),"既存の応募番号と内容が異なります。変更は event で記録してください。")
                continue
            require(not db.execute("SELECT 1 FROM applications WHERE person=? AND year=? AND role=?",
                                   (person,year,core['role'])).fetchone(),"同卒年・同職種の重複応募を確認してください。")
            db.execute("INSERT INTO applications VALUES(?,?,?,?,?,?)",
                       (a,person,year,core['role'],core['source'],pack(initial)))
            save(db,a,"new:"+a,at,"登録",{},dict(initial,docs={},threads=[],choices=[],pending=[]))
            count+=1
        except (ValueError,KeyError) as ex:
            raise ValueError(f"{index}件目の取込を中止。{ex}") from ex
    return {"新規":count,"登録済み":len(rows)-count}

def current(db,app,asof=None):
    row=db.execute("""SELECT h.*,p.name,p.email FROM history h JOIN applications a USING(app)
        JOIN persons p USING(person) WHERE h.app=? AND h.at<=? ORDER BY h.at DESC,h.seq DESC LIMIT 1""",
        (key(app),asof or '9999')).fetchone()
    require(row, "この時点で該当する応募がありません。")
    return dict(json.loads(row["snapshot"]),app=app,name=row['name'],email=row['email'],rev=row['seq'],updated=row['at'])

def all_rows(db,at,year=None):
    ids=db.execute("SELECT DISTINCT app FROM history WHERE at<=? ORDER BY app",(at,))
    records=[current(db,r[0],at) for r in ids]
    return [r for r in records if year is None or r['year']==year]

def duplicates(db,event,app,at,kind,patch):
    old=db.execute("SELECT app,at,kind,patch FROM history WHERE event=?",(event,)).fetchone()
    if not old:
        return False
    require(tuple(old)==(app,at,kind,pack(patch)),"同じ記録番号に異なるデータがあります。要照合。")
    return True

def update(db,app,event,at,kind,patch,expected=None):
    require(isinstance(patch,dict),'変更内容を確認してください。')
    require(kind in ("task","reply","withdraw","document","approve","reviewers","evaluation",
                     "stage","thread","booking","sent","cancel","publish"),"未対応の処理です。")
    key(event)
    original_at=at
    if event.startswith("gmail:"):
        logged=db.execute("SELECT at FROM history WHERE event=?",(event,)).fetchone()
        if logged:
            at=logged[0]
        else:
            last=db.execute("SELECT MAX(at) FROM history WHERE app=? AND kind NOT IN ('thread','publish')",(app,)).fetchone()[0]
            require(last and at>=last,"より新しい記録があります。受信内容を照合してください。")
            at=max(at,current(db,app)['updated'])
    recorded=dict(patch,received_at=original_at) if event.startswith("gmail:") else patch
    if duplicates(db,event,app,at,kind,recorded):
        return {"応募番号":app,"処理":"反映済み"}
    r=current(db,app)
    require(expected is None or r['rev']==expected,"台帳が更新されました。再確認してください。")
    require(at>=r['updated'],"過去の記録で最新状態を変更できません。履歴を照合してください。")
    require(r['stage'] not in FINAL or kind in ('cancel','publish'), "終了した応募のため変更できません。")
    state={k:v for k,v in r.items() if k not in ('name','email','rev','app','updated')}
    if kind=='publish':
        check_fields(patch,["status"])
        require(patch['status'] in STAGES and patch['status']==state['stage'],"現在の選考段階と異なります。")
        state["public"]=patch["status"]
    elif kind=='task':
        check_fields(patch,["task","due","detail"])
        require(not state['pending'],"未回収の評価があります。")
        state.update(task_data(patch))
        state['choices']=[]
    elif kind=='stage':
        check_fields(patch,["stage","reason"])
        require(patch['stage'] in STAGES and patch['stage']!='辞退',"選考段階を確認してください。")
        clean(patch['reason'],500)
        require(not state['pending'],"未回収の評価があります。")
        state.update(stage=patch['stage'],task="なし",due=None,detail="担当者の判断を記録",choices=[])
    elif kind=='withdraw':
        check_fields(patch,["reason"])
        clean(patch["reason"],240)
        state.update(stage='辞退',task='なし',due=None,detail="選考辞退。催促停止",choices=[],pending=[])
    elif kind=='thread':
        check_fields(patch,["thread_id"])
        ident=key(patch['thread_id'])
        require(r['email'],"登録メールアドレスが必要です。")
        if ident not in state["threads"]:
            state["threads"].append(ident)
    elif kind=='reply':
        check_fields(patch,["detail","choices"])
        times=patch.get('choices',[])
        require(isinstance(times,list),"候補日時は配列で指定してください。")
        state.update(task="社内確認",due=at,detail=clean(patch['detail'],360),choices=sorted(set(map(stamp,times))))
    elif kind in ('document','approve'):
        check_fields(patch,["document","version","note"] if kind=="document" else ["document","version"])
        title=clean(patch['document'],60)
        v=patch["version"]
        require(type(v) is int and v>0,"書類の版番号は正の整数です。")
        doc=state['docs'].setdefault(title,{"received":0,"approved":0})
        if kind=='document':
            require(v>doc['received'],"同じ版または過去の版です。書類を照合してください。")
            doc['received']=v
            doc["note"]=clean(patch.get("note",""),180,False)
            state.update(task="社内確認",due=at,detail=f"{title} 第{v}版を受領。内容を確認")
        else:
            require(doc['received']==v and doc['approved']!=v,"未提出・旧版・承認済みの書類です。")
            doc["approved"]=v
            if state["detail"]==f"{title} 第{v}版を受領。内容を確認":
                state.update(task='なし',due=None,detail="書類確認済み")
    elif kind=='reviewers':
        check_fields(patch,["reviewers","due"])
        names=patch['reviewers']
        require(isinstance(names,list) and names and not state['pending'],"評価担当者または未回収の評価を確認してください。")
        state.update(task='評価回収',detail='面接評価を回収',due=stamp(patch['due']),
                     pending=sorted(set(clean(n,80) for n in names)),review_due=stamp(patch['due']))
    elif kind=='evaluation':
        check_fields(patch,["reviewer"])
        require(patch['reviewer'] in state['pending'],"担当者が異なるか、提出済みです。")
        state['pending'].remove(patch['reviewer'])
        if not state['pending'] and state['task']=='評価回収':
            state.update(task='社内確認',due=at,detail='評価回収済み。担当者が選考結果を確認')
    elif kind=='booking':
        state.update(task="なし",due=None,detail="カレンダー登録済み",choices=[],booking=patch)
    elif kind=='cancel':
        require(state.get("booking",{}).get("id")==patch["id"],"予定IDが異なります。")
        state.pop("booking",None)
        if state['stage'] not in FINAL:
            state.update(task="社内確認",due=at,detail="面接取消済み。再調整を確認")
    elif kind=='sent':
        if state['task'] in ('連絡','面接調整','提出依頼','回答待ち'):
            state.update(task='なし',due=None,detail='連絡済み。返信待ち')
        if patch.get('thread_id') and patch['thread_id'] not in state["threads"]:
            state['threads'].append(key(patch['thread_id']))
    if state['stage']!=r['stage']:
        state.pop("public",None)
    save(db,app,event,at,kind,recorded,state)
    return {"応募番号":app,"処理":"記録","段階":state["stage"],"次の対応":state['detail']}

def classify(r,at):
    pending=[]
    if r['pending'] and r['review_due']<=at:
        pending.append("面接評価の提出依頼（未提出のみ） "+'、'.join(r['pending']))
    for title,v in r['docs'].items():
        if v['received']>v['approved']:
            if v.get("note"):
                pending.append(v["note"])
            prev=f"第{v['approved']}版" if v["approved"] else "なし"
            pending.append(f"{title} 第{v['received']}版を確認。承認済みは{prev}")
    if r['stage'] in FINAL:
        return (1,"辞退・終了済み。残る面接予定を確認") if r.get('booking') else (2,r['stage']+"処理済み")
    if r["choices"]:
        pending.append("面接候補を照合（未確定）")
    if pending:
        if r['task']=='社内確認' and '版を受領' not in r['detail']:
            pending.insert(0,r['detail'])
        return 1," ／ ".join(pending)
    if r['task']=='なし' or (r['due'] and r['due']>at):
        return 2,r["detail"] or "予定なし"
    return (0 if r["task"] in ("連絡","面接調整","提出依頼","回答待ち") else 1),r["detail"]

def brief(db,at,year=None):
    data=all_rows(db,at,year)
    output={"基準時刻":at,"応募者数":len({r['person'] for r in data}),"応募件数":len(data)}
    output.update({k:[] for k in ACTIONS})
    for r in sorted(data,key=lambda x:x["due"] or '9999'):
        category,detail=classify(r,at)
        if db.execute("SELECT 1 FROM operations WHERE app=? AND state='pending' AND created<=?",(r['app'],at)).fetchone():
            category,detail=1,"外部操作の結果を照合。再送・再登録しない"
        output[ACTIONS[category]].append({"応募番号":r["app"],"氏名":r["name"],"職種":r["role"],
            "卒年":r["year"],"段階":r["stage"],"対応":detail,"期限":r["due"],"候補日時":r["choices"]})
    return output

def summary(db,at,year):
    records=all_rows(db,at,year)
    result=[]
    for source in sorted({r['source'] for r in records}):
        sub=[r for r in records if r['source']==source]
        counts={s:sum(1 for r in sub if r['stage']==s) for s in STAGES}
        result.append({"経路":source,"応募者数":len({r['person'] for r in sub}),"応募件数":len(sub),
                       "現在の段階":{k:v for k,v in counts.items() if v}})
    return result
