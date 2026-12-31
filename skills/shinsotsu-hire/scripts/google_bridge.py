"""Codex の Gmail / Google カレンダーの結果を台帳と照合する。API キーは扱わない。"""
from datetime import datetime, timedelta
from email.utils import parseaddr
import json
import secrets
from ledger import (JST, FINAL, address, key, clean, pack, parse, stamp, check_fields,
                    require, current, update, all_rows, classify)

def account(db):
    row=db.execute("SELECT v FROM settings WHERE k='account'").fetchone()
    require(row,"業務用 Google アカウントをまだ指定していません。")
    return row[0]

def bind(db,p):
    mail=address(p["gmail"])
    require(address(p['calendar'])==mail,"Gmail とカレンダーのアカウントが異なります。")
    db.execute("INSERT OR IGNORE INTO settings VALUES('account',?)",(mail,))
    require(account(db)==mail,"この台帳は別アカウント用です。別の業務フォルダーを使用してください。")
    return {"接続先":"アカウント一致。ツールの利用可否は接続の都度確認してください。"}

def verify(db,p):
    require(address(p['account'])==account(db),"接続アカウントが異なります。")

def mail_plan(db,p):
    verify(db,p)
    r=current(db,p['app'])
    require(r['email'] and r["stage"] not in FINAL,"連絡先・選考状態を確認してください。")
    a,b=parse(p['since']),parse(p['until'])
    require(timedelta(0)<b-a<=timedelta(days=31),"検索期間は31日以内で指定してください。")
    return {"応募番号":r['app'],"照合済みスレッド":r['threads'],"query":
            f"from:{r['email']} after:{int(a.timestamp())-1} before:{int(b.timestamp())}",
            "注意":"対象期間と送信元を再照合。未紐付けのスレッドは応募を特定してから登録。"}

def gmail(db,p):
    verify(db,p)
    a=key(p['app'])
    r=current(db,a)
    msg=p['message']
    require(isinstance(msg,dict),"メールの形式を確認してください。")
    mid=key(msg['id'])
    tid=key(msg['thread_id'])
    require(tid in r['threads'],"未登録スレッドです。先に本人と応募番号を照合してください。")
    others=[x['app'] for x in all_rows(db,'9999') if tid in x['threads'] and x['app']!=a]
    require(not others,"複数応募に紐づくスレッドです。担当者に確認してください。")
    sender=address(parseaddr(clean(msg['from'],360))[1])
    require(sender==r['email'] and sender!=account(db),"送信元が応募者の登録先と一致しません。")
    require(not set(msg.get("label_ids") or []) & {'SENT','TRASH','DRAFT','SPAM'},"受信メールを確認してください。")
    require('received_at' in msg and parse(msg['received_at'])<=datetime.now(JST)+timedelta(minutes=2),
            "受信日時が不正です。")
    kind=p["kind"]
    require(kind in ('reply','document','withdraw'),"メールからは返信・書類受領・辞退のみ反映できます。")
    require(type(p.get("rev")) is int, "最新の rev を指定してください。")
    return update(db,a,"gmail:"+mid,stamp(msg['received_at']),kind,p["data"],p.get("rev"))

def iso_bound(t):
    require(isinstance(t,str) and (t.endswith("Z") or t[-6:-5] in ("+","-")),
            "カレンダーの日時にはUTCオフセットが必要です。")
    return parse(t)

def calendar_query(p):
    panel=p["panel"]
    require(isinstance(panel,list) and panel and len(panel)<=40,"対象カレンダーIDを指定してください。")
    ids=[address(v) if v!="primary" else v for v in panel]
    require(ids==panel and len(set(ids))==len(ids),"重複または正規化前のカレンダーIDです。")
    minutes=p.get("minutes",45)
    buffer=p.get("buffer",0)
    require(type(minutes)==int and type(buffer)==int and 0<minutes<=480 and 0<=buffer<=120,
            "面接時間または前後の余裕時間を確認してください。")
    require(isinstance(p['choices'],list) and 0<len(p['choices'])<=100,"候補日時を指定してください。")
    times=sorted(set(parse(t) for t in p["choices"]))
    require(times[-1]-times[0]<=timedelta(days=30),"30日ずつ空き時間を確認してください。")
    return dict(calendar_ids=ids,time_min=(times[0]-timedelta(minutes=buffer)).isoformat(),
                time_max=(times[-1]+timedelta(minutes=minutes+buffer)).isoformat(),
                response_timezone_str="Asia/Tokyo")

def check_slots(db,p,asof='9999'):
    query=calendar_query(p)
    data=p['availability']
    require(isinstance(data,dict) and not data.get('errors'),"空き時間の取得に失敗しました。")
    low,high=iso_bound(data['time_min']),iso_bound(data['time_max'])
    require(low<=parse(query['time_min']) and high>=parse(query['time_max']),"予定の照合範囲が不足しています。")
    slots=data["calendars"]
    if isinstance(slots,dict):
        slots=[dict(v,calendar_id=k) for k,v in slots.items()]
    require(isinstance(slots,list),"予定の取得結果が不正です。")
    occupied=[]
    for person in p['panel']:
        found=[c for c in slots if c.get('calendar_id')==person]
        require(len(found)==1 and not found[0].get('errors') and isinstance(found[0].get('busy'),list),
                "確認できないカレンダーがあります。空きとみなしません。")
        for item in found[0]['busy']:
            start,end=iso_bound(item['start']),iso_bound(item['end'])
            require(start<end,"予定の開始・終了を確認してください。")
            occupied.append((start,end,person))
    r=current(db,p["app"],asof)
    require(r['stage'] not in FINAL,"選考は終了しています。")
    for other in all_rows(db,asof):
        meeting=other.get('booking')
        if meeting and (other["person"]==r["person"] or set(p["panel"]) & set(meeting["panel"])):
            occupied.append((parse(meeting["start"]),parse(meeting["end"]),"台帳の確定面接"))
    for op in db.execute("SELECT app,params FROM operations WHERE kind='calendar' AND state='pending'"):
        meta=json.loads(op["params"])
        if current(db,op["app"])["person"]==r["person"] or set(p["panel"]) & set(meta["panel"]):
            occupied.append((parse(meta['start_time']),parse(meta['end_time']),"登録結果の確認中"))
    buffer=timedelta(minutes=p.get("buffer",0))
    result=[]
    for t in sorted(set(map(parse,p['choices']))):
        end=t+timedelta(minutes=p.get("minutes",45))
        conflicts=sorted(set(k for a,b,k in occupied if a<end+buffer and t-buffer<b))
        result.append({"start":t.isoformat(),"end":end.isoformat(),"重複":conflicts,
                       "状態":"重複" if conflicts else "候補（未確定）"})
    return result

def reserve(db,p):
    """実行許可の後、外部操作の直前に照合して一度だけ実行枠を作る。"""
    verify(db,p)
    r=current(db,p["app"])
    a=r["app"]
    kind=p['kind']
    require(kind in ("draft","send","calendar"),"外部処理の種類を確認してください。")
    require(r["rev"]==p['rev'] and r["stage"] not in FINAL,"この応募は変更または終了しました。")
    require(p["authorized"] is True,"担当者の明示的な依頼が必要です。")
    require(not db.execute("SELECT 1 FROM operations WHERE app=? AND state='pending'",(a,)).fetchone(),
            "前の操作結果を先に確認してください。再送しません。")
    require(not db.execute("SELECT 1 FROM operations WHERE app=? AND rev=? AND kind=? AND state='done'",
                           (a,r["rev"],kind)).fetchone(),"この版で同じ操作は完了しています。")
    out={}
    if kind in ('draft','send'):
        require(address(p["to"])==r['email'] and r['email']!=account(db),"宛先不一致です。")
        require(classify(r,stamp())[0]==0,"今は本人宛の連絡対象ではありません。")
        require(p.get('inbox_checked') is True,"直前の受信確認が必要です。")
        if p.get("new_thread") is True:
            require(not p.get("thread_id") and not r["threads"],"既存スレッドを確認してください。")
        else:
            require(p.get('thread_id') in r['threads'],"対象スレッドと応募番号を再照合してください。")
        out={"to":r['email'],"subject":clean(p["subject"],240),"thread_id":p.get("thread_id")}
    else:
        require(not r.get('booking'),"登録済みの予定があるため再登録できません。")
        require(p.get('panel_confirmed') is True and p.get('student_confirmed') is True,
                "本人と面接官全員の了承を確認してください。")
        require(timedelta(0)<=datetime.now(JST)-iso_bound(p["checked_at"])<=timedelta(minutes=5),
                "直前の空き時間照合が必要です。")
        require(len(p['choices'])==1 and parse(p['choices'][0])>datetime.now(JST),"将来の1枠を指定してください。")
        if r["choices"]:
            require(stamp(p["choices"][0]) in r["choices"],"本人の回答にない時間です。")
        checked=check_slots(db,p)[0]
        require(not checked["重複"],"面接時間が重複します。")
        cal=account(db)
        attendees=[x for x in p['panel'] if x not in ('primary',cal)]
        if p.get('invite_student') is True:
            require(r["email"],"学生のメールが未登録です。")
            attendees.append(r["email"])
        else:
            require(not r["email"] or r["email"] not in attendees,"面接官に学生のアドレスが含まれています。")
        out={"start_time":checked["start"],"end_time":checked["end"],"timezone_str":"Asia/Tokyo",
             "calendar_id":"primary","attendees":sorted(set(attendees)),"notify":bool(attendees),
             "title":"新卒採用 面接 "+a}
    opid=secrets.token_hex(12)
    db.execute("INSERT INTO operations(opid,app,rev,kind,state,created,params) VALUES(?,?,?,?,'pending',?,?)",
               (opid,a,r['rev'],kind,stamp(),pack(dict(out,panel=p.get('panel',[])))))
    return {"opid":opid,"操作":kind,"引数":out,"状態":"外部処理前。結果確認後に receipt を記録"}

def receipt(db,p):
    verify(db,p)
    op=db.execute("SELECT * FROM operations WHERE opid=?",(key(p['opid']),)).fetchone()
    require(op,"処理番号がありません。")
    state=p['state']
    require(state in ('done','failed'),"不明な場合は記録を確定せず外部の結果を確認してください。")
    ident=key(p['remote_id']) if state=='done' else None
    if op['state']!='pending':
        require(op['state']==state and op['remote_id']==ident,"処理結果が以前と異なります。")
        return {"状態":"反映済み"}
    params=json.loads(op['params'])
    at=stamp()
    note=""
    if state=='done' and op['kind']!='draft':
        a=op['app']
        if current(db,a)['rev']!=op['rev']:
            require(p.get("reconciled") is True,
                    "操作中に台帳が更新されました。外部結果を確認し台帳と照合してください。再実行しません。")
            note="人事が照合済み。外部操作の履歴のみを保存しました。"
        else:
            if op['kind']=='calendar':
                change={'id':ident,'start':params['start_time'],'end':params['end_time'],'panel':params['panel']}
                update(db,a,'operation:'+op['opid'],at,'booking',change)
            else:
                tid=key(p.get("thread_id") or params['thread_id'])
                require(not params["thread_id"] or tid==params["thread_id"],"送信結果のスレッドが異なります。")
                require(not any(tid in x["threads"] for x in all_rows(db,"9999") if x["app"]!=a),
                        "別の応募のスレッドです。")
                update(db,a,'operation:'+op['opid'],at,'sent',dict(id=ident,thread_id=tid))
    if state=='failed':
        require(p.get('confirmed_absent') is True,"未実行と確認した場合のみ解除できます。")
    db.execute("UPDATE operations SET state=?,remote_id=?,finished=? WHERE opid=?",
               (state,ident,at,op["opid"]))
    return {"処理番号":op['opid'],"状態":state,"確認事項":note}
