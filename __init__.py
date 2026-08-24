from __future__ import annotations
import asyncio, json, re, subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

S = Path.home() / "state" / "email-attention-triage"
R = S / "action-register.json"
P = S / "googler-completion-pending.json"
COMP = Path.home() / "scripts" / "email-attention-complete.py"
CRON = "02d6659ef442"

ACTIVE = {
    "ACTION REQUIRED",
    "STATUS UNKNOWN",
    "PENDING",
    "FOLLOW-UP",
    "TO BE SCHEDULED",
    "SNOOZED",
}

DONE = re.compile(
    r"\b(done|completed|complete|finished|resolved|cleared|paid|handled|sorted|closed|fixed)\b",
    re.I,
)

YES = re.compile(
    r"^\s*(confirm|confirmed|yes|y|approve|approved|proceed|go ahead|ok|okay)\s*[.!]?\s*$",
    re.I,
)

NO = re.compile(
    r"^\s*(cancel|no|stop|abort|never ?mind)\s*[.!]?\s*$",
    re.I,
)

STOP = {
    "googler","done","completed","complete","finished","resolved","cleared",
    "paid","handled","sorted","closed","fixed","the","a","an","to","of",
    "for","in","on","and","or","is","are","my","your","email","message",
    "action","attention","service","charge","mobile","app","login","log",
}

def load(p, d):
    try:
        return json.loads(p.read_text())
    except Exception:
        return d

def save(p, d):
    p.parent.mkdir(parents=True, exist_ok=True)
    q = p.with_suffix(p.suffix + ".tmp")
    q.write_text(json.dumps(d, ensure_ascii=False, indent=2))
    q.replace(p)

def tg(e):
    v = getattr(getattr(e.source, "platform", ""), "value", getattr(e.source, "platform", ""))
    return "telegram" in str(v).lower()

def key(e):
    s = e.source
    v = getattr(getattr(s, "platform", ""), "value", getattr(s, "platform", ""))
    return f"{v}:{getattr(s,'chat_id','')}:{getattr(s,'user_id','')}"

def send(g, e, t):
    try:
        s = e.source
        p = getattr(s, "platform", "")
        a = g.adapters.get(p) or g.adapters.get(getattr(p, "value", p))
        if a:
            asyncio.get_running_loop().create_task(
                a.send(str(getattr(s, "chat_id", "")), t)
            )
    except Exception:
        pass

def active():
    return [
        x for x in load(R, {"items": []}).get("items", [])
        if isinstance(x, dict)
        and str(x.get("status") or "").upper() in ACTIVE
    ]

def aliases(i):
    snd = i.get("sender") or {}
    h = " ".join(
        map(
            str,
            [
                i.get("id") or "",
                i.get("item_action") or "",
                i.get("action_required") or "",
                snd.get("display") or "",
                snd.get("company") or "",
            ],
        )
    ).lower()

    a = {
        w for w in re.findall(r"[a-z0-9]+", h)
        if len(w) >= 3 and w not in STOP
    }

    if "dubai land department" in h:
        a.add("dld")
    if re.search(r"\bfab\b", h) or "first abu dhabi bank" in h:
        a.add("fab")
    if "emirates nbd" in h:
        a.add("enbd")
    if re.search(r"\badcb\b", h) or "abu dhabi commercial bank" in h:
        a.add("adcb")

    return a

def match(t):
    low = t.lower()
    tok = {
        w for w in re.findall(r"[a-z0-9-]+", low)
        if w not in STOP
    }

    out = []

    for i in active():
        aid = str(i.get("id") or "").lower()
        if (aid and aid in low) or (aliases(i) & tok):
            out.append(i)

    return out

def pending(k):
    d = load(P, {})
    x = d.get(k)

    if not isinstance(x, dict):
        return None

    try:
        if datetime.now(timezone.utc) > datetime.fromisoformat(x["expires"]):
            d.pop(k, None)
            save(P, d)
            return None
    except Exception:
        return None

    return x

def setp(k, ids=None, text="", kind="attention_complete", payload=None):
    d = load(P, {})
    n = datetime.now(timezone.utc)

    d[k] = {
        "type": kind,
        "ids": ids or [],
        "text": text,
        "payload": payload or {},
        "expires": (n + timedelta(minutes=15)).isoformat(),
    }

    save(P, d)

def clear(k):
    d = load(P, {})
    d.pop(k, None)
    save(P, d)

def hook(event, gateway, session_store=None, **kw):
    if not tg(event):
        return None

    text = str(getattr(event, "text", "") or "").strip()

    if not text:
        return None

    k = key(event)
    p = pending(k)

    if p and NO.match(text):
        clear(k)
        send(
            gateway,
            event,
            "❎ Googler completion cancelled. Nothing was changed.",
        )
        return {"action": "skip", "reason": "googler-cancel"}

    if p and YES.match(text) and p.get("type") == "calendar_create":
        data=p.get("payload") or {}
        gapi=Path.home()/"skills"/"productivity"/"google-workspace"/"scripts"/"google_api.py"
        cmd=["python3",str(gapi),"calendar","create","--summary",str(data.get("summary") or "Untitled event"),"--start",str(data.get("start") or ""),"--end",str(data.get("end") or "")]
        if data.get("location"): cmd += ["--location",str(data.get("location"))]
        try:
            q=subprocess.run(cmd,capture_output=True,text=True,timeout=120)
            clear(k)
            if q.returncode==0:
                send(gateway,event,"✅ Calendar event created.")
                return {"action":"skip","reason":"calendar-created"}
            send(gateway,event,"⚠️ Calendar create failed.\n"+(q.stderr or q.stdout).strip()[:300])
            return {"action":"skip","reason":"calendar-create-failed"}
        except Exception as exc:
            clear(k)
            send(gateway,event,f"⚠️ Calendar create failed: {str(exc)[:200]}")
            return {"action":"skip","reason":"calendar-create-exception"}

    if p and YES.match(text) and p.get("type") == "calendar_delete":
        data=p.get("payload") or {}
        event_id=str(data.get("event_id") or "")
        gapi=Path.home()/"skills"/"productivity"/"google-workspace"/"scripts"/"google_api.py"
        if not event_id:
            clear(k)
            send(gateway,event,"⚠️ Calendar delete failed: missing event ID.")
            return {"action":"skip","reason":"calendar-delete-missing-id"}
        try:
            q=subprocess.run(["python3",str(gapi),"calendar","delete",event_id],capture_output=True,text=True,timeout=120)
            clear(k)
            if q.returncode==0:
                send(gateway,event,"✅ Calendar event deleted.")
                return {"action":"skip","reason":"calendar-deleted"}
            send(gateway,event,"⚠️ Calendar delete failed.\n"+(q.stderr or q.stdout).strip()[:300])
            return {"action":"skip","reason":"calendar-delete-failed"}
        except Exception as exc:
            clear(k)
            send(gateway,event,f"⚠️ Calendar delete failed: {str(exc)[:200]}")
            return {"action":"skip","reason":"calendar-delete-exception"}

    if p and YES.match(text) and p.get("type") == "calendar_update":
        data=p.get("payload") or {}
        old_id=str(data.get("old_event_id") or "")
        gapi=Path.home()/"skills"/"productivity"/"google-workspace"/"scripts"/"google_api.py"
        if not old_id:
            clear(k)
            send(gateway,event,"⚠️ Calendar update failed: missing original event ID.")
            return {"action":"skip","reason":"calendar-update-missing-id"}
        cmd=["python3",str(gapi),"calendar","create","--summary",str(data.get("summary") or "Untitled event"),"--start",str(data.get("start") or ""),"--end",str(data.get("end") or "")]
        if data.get("location"):
            cmd += ["--location",str(data.get("location"))]
        try:
            create=subprocess.run(cmd,capture_output=True,text=True,timeout=120)
            if create.returncode != 0:
                clear(k)
                send(gateway,event,"⚠️ Calendar update failed while creating the revised event. The original event was left untouched.\n"+(create.stderr or create.stdout).strip()[:300])
                return {"action":"skip","reason":"calendar-update-create-failed"}
            delete=subprocess.run(["python3",str(gapi),"calendar","delete",old_id],capture_output=True,text=True,timeout=120)
            clear(k)
            if delete.returncode == 0:
                send(gateway,event,"✅ Calendar event updated.")
                return {"action":"skip","reason":"calendar-updated"}
            send(gateway,event,"⚠️ The revised event was created, but I couldn’t delete the original event. Please review your calendar to avoid a duplicate.")
            return {"action":"skip","reason":"calendar-update-delete-failed"}
        except Exception as exc:
            clear(k)
            send(gateway,event,f"⚠️ Calendar update failed: {str(exc)[:200]}")
            return {"action":"skip","reason":"calendar-update-exception"}

    if p and YES.match(text):
        active_ids = {str(i.get("id")) for i in active()}
        ids = [x for x in p.get("ids", []) if x in active_ids]

        if not ids:
            clear(k)
            send(
                gateway,
                event,
                "ℹ️ Those Attention items are no longer active.",
            )
            return {"action": "skip", "reason": "googler-none-active"}

        ok = []
        bad = []

        for aid in ids:
            q = subprocess.run(
                [
                    "python3",
                    str(COMP),
                    aid,
                    str(p.get("text") or "Telegram confirmation"),
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )

            if q.returncode == 0:
                ok.append(aid)
            else:
                bad.append(
                    f"{aid}: {(q.stderr or q.stdout).strip()[:140]}"
                )

        clear(k)

        if bad:
            send(
                gateway,
                event,
                "⚠️ Completion problem.\n" + "\n".join(bad),
            )
            return {"action": "skip", "reason": "googler-failed"}

        send(
            gateway,
            event,
            "✅ Confirmed. Gmail marked read and Attention closed.",
        )

        try:
            subprocess.run(
                ["hermes", "cron", "run", CRON],
                capture_output=True,
                text=True,
                timeout=180,
            )
        except Exception:
            pass

        return {"action": "skip", "reason": "googler-confirmed"}

    ADDCAL=re.compile(r"^\s*googler\s+add\s+calendar\s+(.+?)\s+(\d{1,2}:\d{2})\s+(.+?)\s*$",re.I)
    am=ADDCAL.match(text)
    if am:
        datepart=am.group(1).strip()
        timepart=am.group(2).strip()
        tail=am.group(3).strip()
        dubai=timezone(timedelta(hours=4))
        nowd=datetime.now(dubai)
        try:
            location=""
            duration_minutes=60
            lm=re.search(r"\s+at\s+(.+?)\s*$",tail,re.I)
            if lm:
                location=lm.group(1).strip()
                tail=tail[:lm.start()].strip()
            dm=re.search(r"\s+for\s+(\d+)\s*(minutes?|mins?|hours?|hrs?)\s*$",tail,re.I)
            if dm:
                n=int(dm.group(1))
                unit=dm.group(2).lower()
                duration_minutes=n*60 if unit.startswith(("hour","hr")) else n
                tail=tail[:dm.start()].strip()
            summary=tail.strip()
            if not summary:
                raise ValueError("missing summary")
            if datepart.lower()=="today":
                day=nowd.date()
            elif datepart.lower()=="tomorrow":
                day=(nowd+timedelta(days=1)).date()
            else:
                parsed=None
                for fmt in ("%d %b %Y","%d %B %Y","%d %b","%d %B"):
                    try:
                        parsed=datetime.strptime(datepart,fmt)
                        break
                    except ValueError:
                        pass
                if parsed is None:
                    raise ValueError("unsupported date")
                if parsed.year==1900:
                    parsed=parsed.replace(year=nowd.year)
                    if parsed.date()<nowd.date():
                        parsed=parsed.replace(year=nowd.year+1)
                day=parsed.date()
            hh,mm=map(int,timepart.split(":"))
            if hh>23 or mm>59 or duration_minutes<1:
                raise ValueError("invalid time")
            start=datetime(day.year,day.month,day.day,hh,mm,tzinfo=dubai)
            end=start+timedelta(minutes=duration_minutes)
            payload={"summary":summary,"start":start.isoformat(),"end":end.isoformat(),"location":location}
            setp(k,ids=[],text=text,kind="calendar_create",payload=payload)
            dur=f"{duration_minutes//60} hour" + ("s" if duration_minutes//60!=1 else "") if duration_minutes%60==0 else f"{duration_minutes} minutes"
            loc=f"\n• Location: {location}" if location else ""
            send(gateway,event,f"📅 Create this calendar event?\n\n• {summary}\n• {start.strftime('%A, %d %b %Y at %H:%M')}\n• Duration: {dur}{loc}\n\nReply **Confirm** or **Cancel**.")
            return {"action":"skip","reason":"calendar-create-await-confirm"}
        except Exception:
            send(gateway,event,"⚠️ I couldn’t understand that calendar command. Example: Googler add calendar tomorrow 10:00 Dentist for 90 minutes at Dubai Healthcare City")
            return {"action":"skip","reason":"calendar-create-parse-failed"}

    DELCAL=re.compile(r"^\s*googler\s+delete\s+calendar\s+(.+?)\s*$",re.I)
    dm=DELCAL.match(text)
    if dm:
        query=dm.group(1).strip()
        dubai=timezone(timedelta(hours=4))
        nowd=datetime.now(dubai)
        start=nowd.replace(hour=0,minute=0,second=0,microsecond=0)
        end=start+timedelta(days=30)
        gapi=Path.home()/"skills"/"productivity"/"google-workspace"/"scripts"/"google_api.py"
        try:
            q=subprocess.run(["python3",str(gapi),"calendar","list","--start",start.isoformat(),"--end",end.isoformat(),"--max","100"],capture_output=True,text=True,timeout=120)
            if q.returncode!=0:
                send(gateway,event,"⚠️ Calendar search failed.\n"+(q.stderr or q.stdout).strip()[:300])
                return {"action":"skip","reason":"calendar-delete-search-failed"}
            items=json.loads(q.stdout or "[]")
            matches=[i for i in items if query.lower() in str(i.get("summary") or "").lower()]
            if not matches:
                send(gateway,event,f"— No upcoming calendar event found matching: {query}")
                return {"action":"skip","reason":"calendar-delete-no-match"}
            if len(matches)>1:
                lines=[]
                for i in matches[:10]:
                    lines.append(f"• <{str(i.get('start')or '')[:16]}> — {i.get('summary') or 'Untitled'}")
                send(gateway,event,"⚠️ Multiple matching calendar events found. Please be more specific:\n"+"\n".join(lines))
                return {"action":"skip","reason":"calendar-delete-multiple"}
            i=matches[0]
            payload={"event_id":str(i.get("id") or ""),"summary":str(i.get("summary") or "Untitled"),"start":str(i.get("start") or ""),"end":str(i.get("end") or ""),"location":str(i.get("location") or "")}
            setp(k,ids=[],text=text,kind="calendar_delete",payload=payload)
            loc=f"\n• Location: {payload['location']}" if payload["location"] else ""
            send(gateway,event,"📅 Delete this calendar event?\n\n• {}\n• {}{}\n\nReply **Confirm** or **Cancel**.".format(payload["summary"],payload["start"][:16],loc))
            return {"action":"skip","reason":"calendar-delete-await-confirm"}
        except Exception as exc:
            send(gateway,event,f"⚠️ Calendar search failed: {str(exc)[:200]}")
            return {"action":"skip","reason":"calendar-delete-exception"}

    UPCAL=re.compile(r"^\s*googler\s+(?:move|update)\s+calendar\s+(.+?)\s+to\s+(.+?)\s+(\d{1,2}:\d{2})(.*?)\s*$",re.I)
    um=UPCAL.match(text)
    if um:
        query=um.group(1).strip()
        datepart=um.group(2).strip()
        timepart=um.group(3).strip()
        opts=um.group(4).strip()
        dubai=timezone(timedelta(hours=4))
        nowd=datetime.now(dubai)
        search_start=nowd.replace(hour=0,minute=0,second=0,microsecond=0)
        search_end=search_start+timedelta(days=30)
        gapi=Path.home()/"skills"/"productivity"/"google-workspace"/"scripts"/"google_api.py"
        try:
            q=subprocess.run(["python3",str(gapi),"calendar","list","--start",search_start.isoformat(),"--end",search_end.isoformat(),"--max","100"],capture_output=True,text=True,timeout=120)
            if q.returncode!=0:
                send(gateway,event,"⚠️ Calendar search failed.\n"+(q.stderr or q.stdout).strip()[:300])
                return {"action":"skip","reason":"calendar-update-search-failed"}
            items=json.loads(q.stdout or "[]")
            matches=[i for i in items if query.lower() in str(i.get("summary") or "").lower()]
            if not matches:
                send(gateway,event,f"— No upcoming calendar event found matching: {query}")
                return {"action":"skip","reason":"calendar-update-no-match"}
            if len(matches)>1:
                lines=[]
                for i in matches[:10]:
                    lines.append(f"• {str(i.get('start') or '')[:16]} — {i.get('summary') or 'Untitled'}")
                send(gateway,event,"⚠️ Multiple matching calendar events found. Please be more specific:\n"+"\n".join(lines))
                return {"action":"skip","reason":"calendar-update-multiple"}
            old=matches[0]
            old_start=datetime.fromisoformat(str(old.get("start")))
            old_end=datetime.fromisoformat(str(old.get("end")))
            duration_minutes=max(1,int((old_end-old_start).total_seconds()//60))
            location=str(old.get("location") or "")
            lm=re.search(r"\s+at\s+(.+?)\s*$",opts,re.I)
            if lm:
                location=lm.group(1).strip()
                opts=opts[:lm.start()].strip()
            dm2=re.search(r"(?:^|\s+)for\s+(\d+)\s*(minutes?|mins?|hours?|hrs?)\s*$",opts,re.I)
            if dm2:
                n=int(dm2.group(1))
                unit=dm2.group(2).lower()
                duration_minutes=n*60 if unit.startswith(("hour","hr")) else n
                opts=opts[:dm2.start()].strip()
            if opts:
                raise ValueError("unsupported update options")
            if datepart.lower()=="today":
                day=nowd.date()
            elif datepart.lower()=="tomorrow":
                day=(nowd+timedelta(days=1)).date()
            else:
                parsed=None
                for fmt in ("%d %b %Y","%d %B %Y","%d %b","%d %B"):
                    try:
                        parsed=datetime.strptime(datepart,fmt)
                        break
                    except ValueError:
                        pass
                if parsed is None:
                    raise ValueError("unsupported date")
                if parsed.year==1900:
                    parsed=parsed.replace(year=nowd.year)
                    if parsed.date()<nowd.date():
                        parsed=parsed.replace(year=nowd.year+1)
                day=parsed.date()
            hh,mm=map(int,timepart.split(":"))
            if hh>23 or mm>59 or duration_minutes<1:
                raise ValueError("invalid time")
            new_start=datetime(day.year,day.month,day.day,hh,mm,tzinfo=dubai)
            new_end=new_start+timedelta(minutes=duration_minutes)
            payload={"old_event_id":str(old.get("id") or ""),"summary":str(old.get("summary") or "Untitled"),"start":new_start.isoformat(),"end":new_end.isoformat(),"location":location}
            setp(k,ids=[],text=text,kind="calendar_update",payload=payload)
            dur=f"{duration_minutes//60} hour"+("s" if duration_minutes//60!=1 else "") if duration_minutes%60==0 else f"{duration_minutes} minutes"
            loc=f"\n• Location: {location}" if location else ""
            send(gateway,event,"📅 Update this calendar event?\n\n• {}\n• New time: {}\n• Duration: {}{}\n\nReply **Confirm** or **Cancel**.".format(payload["summary"],new_start.strftime("%A, %d %b %Y at %H:%M"),dur,loc))
            return {"action":"skip","reason":"calendar-update-await-confirm"}
        except Exception as exc:
            send(gateway,event,f"⚠️ I couldn’t understand that calendar update: {str(exc)[:160]}")
            return {"action":"skip","reason":"calendar-update-parse-failed"}

    RUN=re.compile(r"^\s*(googler\s+(run|check|refresh)|run\s+googler)\s*[.!]?\s*$",re.I)
    if RUN.match(text):
        try:
            subprocess.run(["hermes","cron","run",CRON],capture_output=True,text=True,timeout=180)
        except Exception:
            send(gateway,event,"⚠️ I couldn’t run The Googler.")
        return {"action":"skip","reason":"googler-manual-run"}

    CAL=re.compile(r"^\s*(?:googler\s+)?calendar\s+(today|tomorrow|7(?:\s+days)?|15(?:\s+days)?|30(?:\s+days)?)\s*[.!]?\s*$",re.I)
    cm=CAL.match(text)
    if cm:
        arg=cm.group(1).lower()
        script=Path.home()/"scripts"/"calendar-schedule.py"
        try:
            q=subprocess.run(["python3",str(script),arg],capture_output=True,text=True,timeout=120)
            if q.returncode==0:
                out=(q.stdout or "").strip() or "📆 No calendar output."
                send(gateway,event,out)
            else:
                send(gateway,event,"⚠️ Calendar check failed.\n"+(q.stderr or q.stdout).strip()[:300])
        except Exception as exc:
            send(gateway,event,f"⚠️ Calendar check failed: {str(exc)[:200]}")
        return {"action":"skip","reason":"calendar-manual-run"}

    if "googler" not in text.lower() or not DONE.search(text):
        return None

    m = match(text)

    if not m:
        send(
            gateway,
            event,
            "🕵️ I saw a completion request but couldn’t safely match an "
            "active Attention item. Mention its name (for example FAB or DLD) "
            "or EA- ID.",
        )
        return {"action": "skip", "reason": "googler-no-match"}

    setp(k, [str(i.get("id")) for i in m], text)

    body = "\n".join(
        f"• {i.get('id')} — {i.get('action_required') or i.get('item_action')}"
        for i in m
    )

    send(
        gateway,
        event,
        "🕵️ I matched:\n\n"
        + body
        + "\n\nReply **Confirm** to mark them read and close them, or **Cancel**.",
    )

    return {"action": "skip", "reason": "googler-await-confirm"}

def register(ctx):
    ctx.register_hook("pre_gateway_dispatch", hook)
