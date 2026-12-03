import logging
import json
import re
import secrets
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Literal
import httpx
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, func, or_, delete, update, case, cast, Date, Integer, extract, text
from ..core.config import settings
from ..core.security import current_user, seal, unseal, hash_password, check_password
from ..database import get_db, User, Account, Email, SessionLocal, engine
from ..integrations import providers
from ..services import ai_service
from ..services import vector_service
from ..services.sync_service import sync_account

r = APIRouter(prefix="/api")

class Creds(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=8, max_length=200)

def session(u): return {"token": seal({"session": u.id}), "user": {"email": u.email, "ai_consent": u.ai_consent}}

@r.post("/auth/register")
def register(c: Creds, db=Depends(get_db)):
    if db.scalar(select(User).where(User.email == c.email.lower())): raise HTTPException(409, "Account already exists")
    u = User(email=c.email.lower(), password=hash_password(c.password)); db.add(u); db.commit()
    return session(u)

@r.post("/auth/login")
def login(c: Creds, db=Depends(get_db)):
    u = db.scalar(select(User).where(User.email == c.email.lower()))
    if not u or not check_password(c.password, u.password): raise HTTPException(401, "Invalid email or password")
    return session(u)

@r.post("/auth/logout")
def logout(): return {"ok": True}  # client discards its token

@r.get("/me")
def me(u=Depends(current_user)): return {"email": u.email, "ai_consent": u.ai_consent}

class Prefs(BaseModel): ai_consent: bool

@r.patch("/me")
def prefs(p: Prefs, u=Depends(current_user), db=Depends(get_db)):
    was_consented = u.ai_consent
    has_vectors = bool(db.scalar(select(func.count(Email.id)).where(
        Email.user_id == u.id, Email.vector_hash.is_not(None)
    )))
    u.ai_consent = p.ai_consent
    if was_consented and not p.ai_consent and has_vectors:
        db.execute(update(Email).where(Email.user_id == u.id).values(vector_hash=None))
    elif not was_consented and p.ai_consent:
        db.execute(update(Email).where(Email.user_id == u.id, Email.ai.is_(None))
                   .values(classification_pending=True))
    db.commit()
    if was_consented and not p.ai_consent and has_vectors:
        try:
            vector_service.delete_vectors(u.id)
        except Exception as ex:
            logging.getLogger("mailmind.vectors").exception("Failed to purge vectors after consent revocation")
            raise HTTPException(503, f"Consent was revoked, but vector cleanup failed: {type(ex).__name__}") from ex
    return me(u)

# ---------- accounts ----------
def own_account(db, u, i):
    a = db.get(Account, i)
    if not a or a.user_id != u.id: raise HTTPException(404, "Account not found")
    return a

@r.get("/accounts")
def accounts(u=Depends(current_user), db=Depends(get_db)):
    out = []
    for a in db.scalars(select(Account).where(Account.user_id == u.id)):
        q = select(func.count(Email.id)).where(Email.account_id == a.id)
        out.append(dict(id=a.id, provider=a.provider, email=a.email, status=a.status, error=a.error, progress=a.progress,
                        last_sync=a.last_sync.isoformat() + "Z" if a.last_sync else None,
                        total=db.scalar(q), unread=db.scalar(q.where(Email.is_read == False, Email.folder == "inbox"))))
    return out

@r.post("/accounts/{provider}/connect")
def connect(provider: Literal["gmail", "outlook"], response: Response, u=Depends(current_user)):
    if not providers.conf(provider)["id"] or not providers.conf(provider)["secret"]:
        raise HTTPException(503, f"{provider.title()} OAuth credentials are not set in backend/.env")
    nonce = secrets.token_urlsafe(16)
    response.set_cookie("oauth_nonce", nonce, max_age=600, httponly=True, samesite="lax")
    return {"url": providers.auth_url(provider, seal({"uid": u.id, "n": nonce, "p": provider}))}

@r.get("/oauth/{provider}/callback")
def callback(provider: Literal["gmail", "outlook"], request: Request, bg: BackgroundTasks, state: str = "", code: str = "", db=Depends(get_db)):
    back = settings.frontend_url + "/accounts"
    try:
        s = unseal(state, ttl=600)
        if not code or s["p"] != provider or s["n"] != request.cookies.get("oauth_nonce"): raise ValueError
        email, tok = providers.exchange(provider, code)
    except (InvalidToken, ValueError, KeyError, httpx.HTTPError, providers.ReauthRequired):
        return RedirectResponse(back + "?error=oauth")
    a = db.scalar(select(Account).where(Account.user_id == s["uid"], Account.provider == provider, Account.email == email))
    if a:
        tok = {**unseal(a.token), **tok}
    else:
        a = Account(user_id=s["uid"], provider=provider, email=email, token=""); db.add(a)
    a.token, a.status, a.error, a.progress = seal(tok), "syncing", "", 0
    db.commit(); bg.add_task(sync_account, a.id)
    return RedirectResponse(back + "?connected=1")

@r.post("/accounts/{account_id}/sync")
def sync(account_id: int, bg: BackgroundTasks, u=Depends(current_user), db=Depends(get_db)):
    a = own_account(db, u, account_id)
    if a.status != "syncing":
        a.status, a.progress, a.error = "syncing", 0, ""; db.commit(); bg.add_task(sync_account, a.id)
    return {"ok": True}

@r.delete("/accounts/{account_id}")
def disconnect(account_id: int, u=Depends(current_user), db=Depends(get_db)):
    a = own_account(db, u, account_id)
    if a.status == "syncing": raise HTTPException(409, "Wait for the sync to finish")
    if db.scalar(select(func.count(Email.id)).where(
        Email.user_id == u.id, Email.account_id == a.id, Email.vector_hash.is_not(None)
    )):
        vector_service.delete_vectors(u.id, account_id=a.id)
    db.execute(delete(Email).where(Email.account_id == a.id)); db.delete(a); db.commit(); return {"ok": True}

# ---------- emails ----------
def view(e, full=False):
    d = dict(id=e.id, account_id=e.account_id, sender_name=e.sender_name, sender=e.sender, subject=e.subject, snippet=e.snippet,
             date=e.date.isoformat() + "Z", is_read=e.is_read, starred=e.starred, folder=e.folder, important=e.important,
             category=e.category, has_attachments=bool(e.attachments), ai=e.ai, lead_status=e.lead_status)
    if full: d |= dict(body=e.body, recipients=e.recipients, attachments=e.attachments)
    return d

def scoped(u, account=None, start=None, end=None):
    q = [Email.user_id == u.id, Email.folder.notin_(["trash", "spam"])]
    if account: q.append(Email.account_id == account)
    if start: q.append(Email.date >= start.replace(tzinfo=None))
    if end: q.append(Email.date < end.replace(tzinfo=None))
    return q

VIEWS = {"all": [], "inbox": [Email.folder == "inbox"], "sent": [Email.folder == "sent"], "drafts": [Email.folder == "drafts"],
         "archived": [Email.folder == "archived"], "important": [Email.important == True], "leads": [Email.category == "lead"],
         "promotions": [Email.category == "promotion"], "social": [Email.category == "social"], "newsletters": [Email.category == "newsletter"]}

@r.get("/emails")
@r.get("/search")
def emails(view_: str = Query("all", alias="view"), q: str = "", account: int | None = None, category: str = "", unread: bool = False,
           start: datetime | None = None, end: datetime | None = None, page: int = 1, u=Depends(current_user), db=Depends(get_db)):
    w = scoped(u, account, start, end) + VIEWS.get(view_, [])
    if category: w.append(Email.category == category)
    if unread: w.append(Email.is_read == False)
    for word in q.split()[:8]:
        w.append(or_(*[c.icontains(word, autoescape=True) for c in (Email.sender_name, Email.sender, Email.subject, Email.body)]))
    total = db.scalar(select(func.count(Email.id)).where(*w))
    rows = db.scalars(select(Email).where(*w).order_by(Email.date.desc()).limit(30).offset((max(page, 1) - 1) * 30))
    return {"total": total, "page_size": 30, "items": [view(e) for e in rows]}

def own_email(db, u, i):
    e = db.get(Email, i)
    if not e or e.user_id != u.id: raise HTTPException(404, "Email not found")
    return e

@r.get("/emails/{email_id}")
def email(email_id: int, u=Depends(current_user), db=Depends(get_db)): return view(own_email(db, u, email_id), True)

def apply(db, u, email_id, action):
    e = own_email(db, u, email_id)
    try: providers.act(db, db.get(Account, e.account_id), e.provider_id, action)
    except providers.ReauthRequired as ex: raise HTTPException(409, str(ex))
    except httpx.HTTPError: raise HTTPException(502, "The email provider rejected the change")
    if action in ("read", "unread"): e.is_read = action == "read"
    elif action in ("star", "unstar"): e.starred = action == "star"
    else: e.folder = "archived" if action == "archive" else "trash"
    db.commit(); return view(e)

class Read(BaseModel): is_read: bool
class Star(BaseModel): starred: bool

@r.patch("/emails/{email_id}/read-status")
def read_status(email_id: int, b: Read, u=Depends(current_user), db=Depends(get_db)): return apply(db, u, email_id, "read" if b.is_read else "unread")
@r.patch("/emails/{email_id}/star")
def star(email_id: int, b: Star, u=Depends(current_user), db=Depends(get_db)): return apply(db, u, email_id, "star" if b.starred else "unstar")
@r.post("/emails/{email_id}/archive")
def archive(email_id: int, u=Depends(current_user), db=Depends(get_db)): return apply(db, u, email_id, "archive")
@r.delete("/emails/{email_id}")
def trash(email_id: int, u=Depends(current_user), db=Depends(get_db)): return apply(db, u, email_id, "trash")

# ---------- dashboard ----------
def _dashboard_counts(db, filters):
    row = db.execute(
        select(
            func.count(Email.id),
            func.coalesce(func.sum(case((Email.is_read == True, 1), else_=0)), 0),
            func.coalesce(func.sum(case((Email.is_read == False, 1), else_=0)), 0),
            func.coalesce(func.sum(case((Email.important == True, 1), else_=0)), 0),
            func.coalesce(func.sum(case((Email.category == "lead", 1), else_=0)), 0),
            func.coalesce(func.sum(case((Email.category == "promotion", 1), else_=0)), 0),
            func.coalesce(func.sum(case((Email.category == "social", 1), else_=0)), 0),
            func.coalesce(func.sum(case((Email.category == "newsletter", 1), else_=0)), 0),
            func.coalesce(func.sum(case((Email.folder == "archived", 1), else_=0)), 0),
        ).where(*filters)
    ).one()
    return dict(zip(
        ("total", "read", "unread", "important", "leads", "promotions",
         "social", "newsletters", "archived"),
        row,
    ))

@r.get("/dashboard/overview")
@r.get("/dashboard/analytics")
@r.get("/dashboard/activity")
def overview(account: int | None = None, start: datetime | None = None, end: datetime | None = None, tz: int = 0,
             u=Depends(current_user), db=Depends(get_db)):
    filters = scoped(u, account, start, end)
    kpis = _dashboard_counts(db, filters)
    now, previous = datetime.utcnow(), None
    if start:
        s = _utc_naive(start); e = _utc_naive(end) if end else now; ps = s - (e - s)
        # compare only when synced history fully covers the previous period, for every account in scope
        firsts = db.execute(select(func.min(Email.date)).where(*scoped(u, account)).group_by(Email.account_id)).all()
        if firsts and all(f[0] <= ps for f in firsts):
            previous = _dashboard_counts(db, scoped(u, account, ps, s))
    off = timedelta(minutes=tz)
    if engine.dialect.name == "sqlite":
        local_datetime = func.datetime(Email.date, f"{tz} minutes")
        local_day = func.date(local_datetime)
        local_hour = cast(func.strftime("%H", local_datetime), Integer)
        local_weekday = (cast(func.strftime("%w", local_datetime), Integer) + 6) % 7
    elif engine.dialect.name == "postgresql":
        local_datetime = Email.date + text(f"INTERVAL '{int(tz)} minutes'")
        local_day = cast(local_datetime, Date)
        local_hour = extract("hour", local_datetime)
        local_weekday = (extract("dow", local_datetime) + 6) % 7
    else:
        raise RuntimeError(f"Unsupported database dialect for dashboard: {engine.dialect.name}")

    daily = db.execute(
        select(
            local_day,
            Email.folder,
            func.count(Email.id),
            func.coalesce(func.sum(case((Email.is_read == True, 1), else_=0)), 0),
            func.coalesce(func.sum(case((Email.is_read == False, 1), else_=0)), 0),
            func.coalesce(func.sum(case((Email.important == True, 1), else_=0)), 0),
            func.coalesce(func.sum(case((Email.category == "lead", 1), else_=0)), 0),
            func.coalesce(func.sum(case((Email.category == "promotion", 1), else_=0)), 0),
            func.coalesce(func.sum(case((Email.category == "social", 1), else_=0)), 0),
            func.coalesce(func.sum(case((Email.category == "newsletter", 1), else_=0)), 0),
            func.coalesce(func.sum(case((Email.folder == "archived", 1), else_=0)), 0),
        )
        .where(*filters)
        .group_by(local_day, Email.folder)
    ).all()
    days = {}
    for day_value, folder, *values in daily:
        day_value = day_value if isinstance(day_value, date) else date.fromisoformat(day_value)
        slot = days.setdefault(day_value, Counter())
        keys = ("total", "read", "unread", "important", "leads", "promotions",
                "social", "newsletters", "archived")
        slot.update(dict(zip(keys, values)))
        if folder != "drafts":
            slot["sent" if folder == "sent" else "received"] += values[0]

    category_rows = db.execute(
        select(Email.category, Email.important, func.count(Email.id))
        .where(*filters)
        .group_by(Email.category, Email.important)
    ).all()
    cats = Counter()
    for category, important, count in category_rows:
        cats["lead" if category == "lead" else "important" if important else category] += count

    hours = [0] * 24
    for hour, count in db.execute(
        select(local_hour, func.count(Email.id))
        .where(*filters, Email.folder != "drafts")
        .group_by(local_hour)
    ).all():
        hours[int(hour)] = count
    week = [0] * 7
    for weekday, count in db.execute(
        select(local_weekday, func.count(Email.id))
        .where(*filters, Email.folder != "drafts")
        .group_by(local_weekday)
    ).all():
        week[int(weekday)] = count
    series = []
    if days:
        d, last = min(days), max((now + off).date(), max(days))
        if start: d = (start.replace(tzinfo=None) + off).date()
        if end: last = (end.replace(tzinfo=None) + off - timedelta(seconds=1)).date()
        while d <= last:
            s = days.get(d, Counter())
            series.append({
                "date": d.isoformat(),
                "sent": s["sent"],
                "received": s["received"],
                **{key: s[key] for key in kpis},
            })
            d += timedelta(days=1)
    senders = [
        {"email": sender, "name": name, "count": count}
        for sender, name, count in db.execute(
            select(Email.sender, func.max(Email.sender_name), func.count(Email.id))
            .where(*filters, Email.folder.notin_(["sent", "drafts"]), Email.sender != "")
            .group_by(Email.sender)
            .order_by(func.count(Email.id).desc())
            .limit(8)
        ).all()
    ]
    account_counts = dict(db.execute(
        select(Email.account_id, func.count(Email.id))
        .where(*filters)
        .group_by(Email.account_id)
    ).all())
    sent = db.scalar(select(func.count(Email.id)).where(*filters, Email.folder == "sent"))
    received = db.scalar(select(func.count(Email.id)).where(
        *filters, Email.folder.notin_(["sent", "drafts"])
    ))
    return dict(
        kpis=kpis,
        previous=previous,
        series=series,
        categories=cats,
        hours=hours,
        weekdays=week,
        sent=sent,
        received=received,
        senders=senders,
        accounts=[
            {"id": a.id, "email": a.email, "count": account_counts.get(a.id, 0)}
            for a in db.scalars(select(Account).where(Account.user_id == u.id))
            if not account or a.id == account
        ],
    )

# ---------- AI & leads ----------
class Ids(BaseModel):
    email_ids: list[int] = Field(default=[], max_length=25)
    account: int | None = None


def _reindex_accounts(db, user, account_ids):
    if not user.ai_consent:
        return
    for account_id in account_ids:
        indexed = db.scalar(select(func.count(Email.id)).where(
            Email.user_id == user.id,
            Email.account_id == account_id,
            Email.vector_hash.is_not(None),
        ))
        if indexed:
            vector_service.index_emails(db, user, account_id=account_id)


@r.post("/ai/classify")
def classify(b: Ids, u=Depends(current_user), db=Depends(get_db)):
    rows = [own_email(db, u, i) for i in b.email_ids] if b.email_ids else list(db.scalars(
        select(Email).where(*scoped(u, b.account), Email.ai.is_(None)).order_by(Email.date.desc()).limit(10)))
    result = ai_service.classify_batch(db, u, rows)
    successful = [db.get(Email, email_id) for email_id in result["email_ids"]]
    _reindex_accounts(db, u, {email.account_id for email in successful if email})
    return {
        "processed": result["processed"],
        "items": [view(e) for e in successful if e],
        "failures": result["failures"],
    }


class ReclassifyRequest(BaseModel):
    account: int | None = None


def _reclassify_user(user_id: int, account_id: int | None):
    with SessionLocal() as db:
        user = db.get(User, user_id)
        if not user:
            return
        last_id = 0
        while user.ai_consent:
            query = select(Email).where(Email.user_id == user_id, Email.id > last_id)
            if account_id is not None:
                query = query.where(Email.account_id == account_id)
            rows = list(db.scalars(query.order_by(Email.id).limit(10)))
            if not rows:
                break
            last_id = rows[-1].id
            ai_service.classify_batch(db, user, rows)
            db.refresh(user)
        if user.ai_consent:
            account_ids = [account_id] if account_id is not None else list(
                db.scalars(select(Account.id).where(Account.user_id == user_id))
            )
            _reindex_accounts(db, user, account_ids)


@r.post("/ai/reclassify")
def reclassify(b: ReclassifyRequest, bg: BackgroundTasks, u=Depends(current_user), db=Depends(get_db)):
    if not u.ai_consent:
        raise HTTPException(403, "Enable AI processing in Settings first")
    if not settings.groq_api_key:
        raise HTTPException(503, "GROQ_API_KEY is not configured on the server")
    if b.account is not None:
        own_account(db, u, b.account)
    bg.add_task(_reclassify_user, u.id, b.account)
    return {"ok": True, "status": "started"}

@r.post("/ai/summarize")
def summarize(b: Ids, u=Depends(current_user), db=Depends(get_db)): return classify(b, u, db)

class Chat(BaseModel):
    question: str = Field(min_length=2, max_length=1000)
    account: int | None = None
    category: Literal["lead", "promotion", "social", "newsletter", "personal", "transactional", "general"] | None = None
    folder: Literal["inbox", "sent", "drafts", "archived"] | None = None
    sender: str | None = None
    start: datetime | None = None
    end: datetime | None = None


CHAT_MAX_EMAILS = 5
CHAT_EMAIL_BODY_CHARS = 600


def _chat_statistics(db, filters):
    row = db.execute(
        select(
            func.count(Email.id),
            func.coalesce(func.sum(case((Email.is_read == False, 1), else_=0)), 0),
            func.coalesce(func.sum(case((Email.important == True, 1), else_=0)), 0),
        ).where(*filters)
    ).one()
    categories = dict(db.execute(
        select(Email.category, func.count(Email.id))
        .where(*filters)
        .group_by(Email.category)
    ).all())
    top_senders = [
        {"email": sender, "name": name, "count": count}
        for sender, name, count in db.execute(
            select(Email.sender, func.max(Email.sender_name), func.count(Email.id))
            .where(*filters, Email.sender != "")
            .group_by(Email.sender)
            .order_by(func.count(Email.id).desc())
            .limit(5)
        ).all()
    ]
    return {
        "total": row[0],
        "unread": row[1],
        "important": row[2],
        "categories": categories,
        "top_senders": top_senders,
    }


def _is_statistics_question(question: str):
    return bool(re.search(
        r"\b(how many|count|total|number of|statistics|average|most common|top sender)\b",
        question,
        re.IGNORECASE,
    ))


def _utc_naive(value: datetime):
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value

@r.post("/ai/chat")
def chat(b: Chat, u=Depends(current_user), db=Depends(get_db)):
    if not u.ai_consent:
        raise HTTPException(403, "Enable AI processing in Settings first")
    base = scoped(u, b.account)
    if b.category:
        base.append(Email.category == b.category)
    if b.folder:
        base.append(Email.folder == b.folder)
    if b.sender:
        base.append(Email.sender.icontains(b.sender, autoescape=True))
    if b.start:
        base.append(Email.date >= _utc_naive(b.start))
    if b.end:
        base.append(Email.date < _utc_naive(b.end))

    keywords = [word for word in re.findall(r"[\w@.+-]+", b.question)
                if len(word) > 2][:10]
    keyword_ids = []
    if keywords:
        match = or_(*[
            column.icontains(word, autoescape=True)
            for word in keywords
            for column in (Email.sender, Email.sender_name, Email.subject, Email.body)
        ])
        keyword_ids = list(db.scalars(
            select(Email.id).where(*base, match).order_by(Email.date.desc()).limit(20)
        ))

    try:
        semantic = vector_service.semantic_search(
            user_id=u.id,
            query=b.question,
            account_id=b.account,
            category=b.category,
            folder=b.folder,
            sender=b.sender,
            start=b.start,
            end=b.end,
            limit=20,
        )
    except Exception as ex:
        logging.getLogger("mailmind.vectors").exception("Semantic email search failed")
        raise HTTPException(503, f"Vector search failed: {type(ex).__name__}") from ex

    ranked = {}
    for rank, (email_id, _) in enumerate(semantic, 1):
        ranked[email_id] = ranked.get(email_id, 0) + 1 / (60 + rank)
    for rank, email_id in enumerate(keyword_ids, 1):
        ranked[email_id] = ranked.get(email_id, 0) + 1 / (60 + rank)
    ordered_ids = [
        email_id for email_id, _ in sorted(ranked.items(), key=lambda item: item[1], reverse=True)
    ][:CHAT_MAX_EMAILS]
    rows = list(db.scalars(
        select(Email).where(Email.user_id == u.id, Email.id.in_(ordered_ids), *base)
    )) if ordered_ids else []
    by_id = {email.id: email for email in rows}
    rows = [by_id[email_id] for email_id in ordered_ids if email_id in by_id]

    stats = _chat_statistics(db, base)
    if not rows and not _is_statistics_question(b.question):
        return {"answer": "not found", "references": [], "searched": 0}
    db.refresh(u)
    if not u.ai_consent:
        raise HTTPException(403, "Enable AI processing in Settings first")
    aggregate_evidence = json.dumps(stats, default=str)
    task = (
        f"Question: {b.question}\n"
        f"PostgreSQL aggregate statistics for the selected mailbox filters: {aggregate_evidence}\n"
        f"Retrieved emails ({len(rows)}; maximum {CHAT_MAX_EMAILS}; this is a search subset, "
        "not the whole mailbox):\n"
        + "\n".join(
            ai_service.block(email, CHAT_EMAIL_BODY_CHARS)
            for email in rows
        )
    )
    result = ai_service.run(
        u,
        ai_service.Answer,
        task,
        system_prompt=ai_service.CHAT_SYSTEM_PROMPT,
    )
    references = [view(by_id[email_id]) for email_id in result.email_ids if email_id in by_id]
    citations = ", ".join(f"#{item['id']}" for item in references)
    answer = result.answer.strip()
    if answer.lower() == "not found":
        answer = "not found"
        references = []
    elif citations:
        answer = f"{answer}\n\nSources: {citations}"
    elif _is_statistics_question(b.question):
        answer = f"{answer}\n\nSource: PostgreSQL mailbox statistics."
    else:
        answer = "not found"
        references = []
    return {"answer": answer, "references": references, "searched": len(rows), "statistics": stats}

@r.get("/ai/insights")
def insights(account: int | None = None, u=Depends(current_user), db=Depends(get_db)):
    base = scoped(u, account)
    def pick(*w): 
        return {"count": db.scalar(select(func.count(Email.id)).where(*base, *w)),
                "items": [view(e) for e in db.scalars(select(Email).where(*base, *w).order_by(Email.date.desc()).limit(5))]}
    waiting = [view(e) for e in db.scalars(select(Email).where(*base, Email.ai.is_not(None), Email.folder == "inbox").order_by(Email.date.desc()).limit(200)) if (e.ai or {}).get("needs_response")]
    return {"important_unread": pick(Email.important == True, Email.is_read == False), "leads": pick(Email.category == "lead"),
            "needs_response": {"count": len(waiting), "items": waiting[:5]},
            "analyzed": db.scalar(select(func.count(Email.id)).where(*base, Email.ai.is_not(None)))}

@r.get("/leads")
def leads(account: int | None = None, u=Depends(current_user), db=Depends(get_db)):
    return [view(e) for e in db.scalars(select(Email).where(*scoped(u, account), Email.category == "lead").order_by(Email.date.desc()).limit(200))]

@r.get("/leads/{email_id}")
def lead(email_id: int, u=Depends(current_user), db=Depends(get_db)): return view(own_email(db, u, email_id), True)

class Status(BaseModel): status: Literal["new", "contacted", "follow_up"]

@r.patch("/leads/{email_id}")
def lead_update(email_id: int, b: Status, u=Depends(current_user), db=Depends(get_db)):
    e = own_email(db, u, email_id); e.lead_status = b.status; db.commit(); return view(e)

@r.delete("/data")
def wipe(u=Depends(current_user), db=Depends(get_db)):
    if db.scalar(select(Account).where(Account.user_id == u.id, Account.status == "syncing")): raise HTTPException(409, "Wait for sync to finish")
    if db.scalar(select(func.count(Email.id)).where(Email.user_id == u.id, Email.vector_hash.is_not(None))):
        vector_service.delete_vectors(u.id)
    db.execute(delete(Email).where(Email.user_id == u.id)); db.execute(delete(Account).where(Account.user_id == u.id)); db.commit(); return {"ok": True}
