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

def setp(k, ids, text):
    d = load(P, {})
    n = datetime.now(timezone.utc)

    d[k] = {
        "ids": ids,
        "text": text,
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
            "✅ Confirmed. Gmail marked read and Attention closed.\n"
            "Refreshing The Googler report now…",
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
