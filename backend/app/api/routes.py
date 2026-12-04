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
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import (
    select, func, or_, delete, update, case, cast, Date, Integer, extract, text,
    literal_column,
)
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
    u.ai_consent = p.ai_consent
    if was_consented and not p.ai_consent:
        db.execute(update(Email).where(Email.user_id == u.id).values(vector_hash=None))
    elif not was_consented and p.ai_consent:
        db.execute(update(Email).where(Email.user_id == u.id, Email.ai.is_(None))
                   .values(classification_pending=True))
    db.commit()
    if was_consented and not p.ai_consent:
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
                        total=db.scalar(q), unread=db.scalar(q.where(Email.is_read == False, Email.folder == "inbox")),
                        indexing={"running": a.vector_indexing, "indexed": a.vector_indexed,
                                  "total": a.vector_index_total}))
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
    db.commit()
    if e.vector_hash is not None:
        try:
            vector_service.update_email_payload(e)
        except Exception as ex:
            logging.getLogger("mailmind.vectors").exception(
                "Email changed but Qdrant payload update failed"
            )
            raise HTTPException(
                503,
                f"Email updated, but its search index could not be refreshed: {type(ex).__name__}",
            ) from ex
    return view(e)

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

class ChatHistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class Chat(BaseModel):
    question: str = Field(min_length=2, max_length=1000)
    stream: bool = False
    history: list[ChatHistoryMessage] = Field(default_factory=list, max_length=6)
    account: int | None = None
    category: Literal["lead", "promotion", "social", "newsletter", "personal", "transactional", "general"] | None = None
    folder: Literal["inbox", "sent", "drafts", "archived"] | None = None
    sender: str | None = None
    start: datetime | None = None
    end: datetime | None = None
    unread: bool | None = None


CHAT_MAX_EMAILS = 20
CHAT_RERANK_TOP_K = 8
CHAT_EMAIL_BODY_CHARS = 450
CHAT_FULL_EMAIL_BODY_CHARS = 4000
CHAT_CHUNKS_PER_EMAIL = 3
CHAT_CHUNK_SEPARATOR = "\n[...]\n"
CHAT_CONTEXT_CHAR_BUDGET = 12_000
CHAT_HISTORY_CONTENT_CHARS = 2000
CHAT_QUERY_STOPWORDS = {
    "how", "many", "count", "total", "number", "statistics", "average", "most",
    "common", "top", "sender", "email", "emails", "message", "messages", "mail",
    "mails", "show", "find", "list", "summarize", "summarise", "tell", "me", "my",
    "i", "we", "our", "is", "are", "was", "were", "do", "did", "does", "have",
    "has", "had", "the", "a", "an", "of", "for", "in", "on", "at", "to", "from",
    "with", "about", "during", "between", "after", "before", "last", "past", "this",
    "week", "month", "day", "days", "today", "yesterday", "unread", "unseen", "read",
    "not", "leads", "lead", "promotion", "promotions", "deal", "deals", "social",
    "newsletter", "newsletters", "personal", "transactional", "general", "inbox",
    "sent", "draft", "drafts", "archived", "archive", "kitne", "kitna", "kitni",
    "batao", "dikhao", "mere", "meri", "mujhe", "hai", "hain", "ka", "ki", "ke",
    "receive", "received", "receiving", "get", "got", "arrive", "arrived", "receipt",
    "receipts", "otp", "otps",
    "कितने", "कितनी", "कितना", "ईमेल", "मेल", "बताओ", "दिखाओ", "मेरे", "मेरा",
    "मेरी", "मुझे", "है", "हैं",
}


def _chat_keywords(question: str):
    return [
        word for word in re.findall(r"[\w@.+-]+", question)
        if len(word) > 2
        and "@" not in word
        and not word.isdigit()
        and word.lower() not in CHAT_QUERY_STOPWORDS
    ][:10]


def _rewrite_chat_query(user, question: str, history=None):
    model_name = settings.groq_query_model
    supports_strict_schema = model_name in {
        "openai/gpt-oss-20b",
        "openai/gpt-oss-120b",
    }
    history_text = json.dumps(
        _bounded_chat_history(history),
        ensure_ascii=False,
    )
    return ai_service.run(
        user,
        ai_service.QueryRewrite,
        f"Conversation history (oldest first):\n{history_text}\n\n"
        f"Latest question:\n{question}",
        system_prompt=ai_service.QUERY_REWRITE_SYSTEM_PROMPT,
        model_name=model_name,
        max_tokens=512,
        structured_output_method=(
            "json_schema" if supports_strict_schema else "function_calling"
        ),
        structured_output_strict=True if supports_strict_schema else None,
    )


def _chat_history_context(history):
    if not history:
        return ""
    formatted = "\n".join(
        f"{message['role'].capitalize()}: {message['content']}"
        for message in _bounded_chat_history(history)
    )
    return (
        "Conversation history (context only; not evidence):\n"
        f"{formatted}\n\n"
    )


def _bounded_chat_history(history):
    bounded = []
    for message in history or []:
        content = message.content
        if len(content) > CHAT_HISTORY_CONTENT_CHARS:
            retained_start = CHAT_HISTORY_CONTENT_CHARS - 500
            content = f"{content[:retained_start]}\n[...]\n{content[-480:]}"
        bounded.append({"role": message.role, "content": content})
    return bounded


def _is_specific_email_read_request(question: str) -> bool:
    asks_to_read = re.search(r"\b(?:summari[sz]e|read)\b", question, re.IGNORECASE)
    mentions_email = re.search(r"\b(?:email|message)\b", question, re.IGNORECASE)
    mentions_multiple = re.search(
        r"\b(?:emails|messages)\b|\b(?:all|these|those)\s+(?:email|message)s\b",
        question,
        re.IGNORECASE,
    )
    return bool(asks_to_read and mentions_email and not mentions_multiple)


def _ordered_email_chunks(chunks, limit: int = CHAT_CHUNKS_PER_EMAIL):
    selected = sorted(
        chunks.values(),
        key=lambda chunk: chunk[0],
        reverse=True,
    )[:limit]
    return sorted(
        selected,
        key=lambda chunk: (
            chunk[1] is None,
            chunk[1] if chunk[1] is not None else -chunk[0],
        ),
    )


def _email_excerpt(email, chunks, max_chunks: int = CHAT_CHUNKS_PER_EMAIL):
    selected = _ordered_email_chunks(chunks, max_chunks)
    if not selected:
        return ai_service.clean_email_body(email.body or email.snippet)[:CHAT_EMAIL_BODY_CHARS]
    return CHAT_CHUNK_SEPARATOR.join(
        chunk_text[:CHAT_EMAIL_BODY_CHARS]
        for _score, _chunk_index, chunk_text in selected
    )


def _retrieved_email_block(
    email,
    chunks,
    full_body: bool = False,
    max_chunks: int = CHAT_CHUNKS_PER_EMAIL,
):
    if full_body:
        excerpt = ai_service.clean_email_body(email.body or email.snippet)[
            :CHAT_FULL_EMAIL_BODY_CHARS
        ]
    else:
        excerpt = _email_excerpt(email, chunks, max_chunks)
    return ai_service.retrieved_block(email, excerpt, max(len(excerpt), CHAT_EMAIL_BODY_CHARS))


def _keyword_search_parts(keywords: list[str], dialect_name: str):
    if not keywords:
        return None, None
    fields = (
        (Email.sender, 2),
        (Email.sender_name, 3),
        (Email.subject, 4),
        (Email.body, 1),
    )
    if dialect_name == "postgresql":
        terms = [
            token
            for keyword in keywords
            for token in re.findall(r"[\w@.+-]+", keyword, re.UNICODE)
        ]
        if not terms:
            return None, None
        vector_text = func.coalesce(Email.sender, literal_column("''"))
        for column, _weight in fields[1:]:
            vector_text = (
                vector_text.op("||")(literal_column("' '"))
                .op("||")(func.coalesce(column, literal_column("''")))
            )
        search_vector = func.to_tsvector(
            literal_column("'simple'::regconfig"), vector_text
        )
        query = func.websearch_to_tsquery(
            literal_column("'simple'::regconfig"),
            " OR ".join(f'"{term}"' for term in terms),
        )
        return search_vector.op("@@")(query), func.ts_rank_cd(search_vector, query)

    predicates = [
        column.icontains(keyword, autoescape=True)
        for keyword in keywords
        for column, _weight in fields
    ]
    rank = sum(
        (
            case((column.icontains(keyword, autoescape=True), weight), else_=0)
            for keyword in keywords
            for column, weight in fields
        ),
        start=0,
    )
    return or_(*predicates), rank


def _keyword_search_ids(db, filters, keywords: list[str], limit: int = 20):
    predicate, rank = _keyword_search_parts(keywords, db.get_bind().dialect.name)
    if predicate is None or rank is None:
        return []
    return list(db.scalars(
        select(Email.id)
        .where(*filters, predicate)
        .order_by(rank.desc(), Email.id.asc())
        .limit(limit)
    ))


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
        r"\b(how many|kitne|kitna|kitni|count|total|number of|statistics|average|most common|top sender)\b|कितन[ेीा]",
        question,
        re.IGNORECASE,
    ))


def _utc_naive(value: datetime):
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _question_date_range(question: str, start: datetime | None, end: datetime | None):
    normalized = question.lower()
    date_values = []
    for value in re.findall(r"\b20\d{2}-\d{2}-\d{2}\b", normalized):
        try:
            date_values.append(datetime.fromisoformat(value).replace(tzinfo=timezone.utc))
        except ValueError:
            continue
    if date_values:
        if start is None:
            start = date_values[0]
        if end is None:
            date_for_end = date_values[1] if len(date_values) > 1 else date_values[0]
            end = date_for_end + timedelta(days=1)
    if start is not None or end is not None or date_values:
        return start, end

    now = datetime.now(timezone.utc)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if re.search(r"\btoday\b", normalized):
        return today, now
    if re.search(r"\byesterday\b", normalized):
        return today - timedelta(days=1), today
    days_match = re.search(r"\blast\s+(\d{1,3})\s+days?\b", normalized)
    if days_match:
        return now - timedelta(days=int(days_match.group(1))), now
    if re.search(r"\b(last|past)\s+week\b", normalized):
        return today - timedelta(days=7), now
    if re.search(r"\bthis\s+week\b", normalized):
        return today - timedelta(days=today.weekday()), now
    if re.search(r"\bthis\s+month\b", normalized):
        return today.replace(day=1), now
    if re.search(r"\blast\s+month\b", normalized):
        month_start = today.replace(day=1)
        previous_month_end = month_start - timedelta(days=1)
        return previous_month_end.replace(day=1), month_start
    return start, end


def _question_sender(db, user, question: str, requested: str | None):
    sender_term = requested
    if sender_term is None:
        email_match = re.search(
            r"\bfrom\s+([\w.+-]+@[\w.-]+\.[A-Za-z]{2,})",
            question,
            re.IGNORECASE,
        )
        name_match = re.search(
            r"\bfrom\s+(.+?)(?=\s+(?:about|during|in|last|this|unread|read|today|yesterday)\b|[?,.!]|$)",
            question,
            re.IGNORECASE,
        )
        sender_term = email_match.group(1) if email_match else (
            name_match.group(1).strip(" \"'") if name_match else None
        )
        if sender_term and (
            re.fullmatch(r"20\d{2}-\d{2}-\d{2}", sender_term)
            or re.match(r"^(last|past|this)\b", sender_term, re.IGNORECASE)
        ):
            sender_term = None
    if not sender_term:
        return None, None
    if "@" in sender_term:
        senders = [sender_term.lower()]
    else:
        senders = [sender.lower() for sender in db.scalars(
            select(Email.sender)
            .where(
                Email.user_id == user.id,
                Email.sender != "",
                or_(
                    Email.sender.icontains(sender_term, autoescape=True),
                    Email.sender_name.icontains(sender_term, autoescape=True),
                ),
            )
            .distinct()
            .limit(100)
        )]
    if not senders:
        return [], Email.id == -1
    return senders, func.lower(Email.sender).in_(senders)


def _question_category(question: str, requested: str | None):
    if requested:
        return requested
    patterns = (
        ("lead", r"\bleads?\b"),
        ("promotion", r"\bpromotions?\b|\bdeals?\b"),
        ("social", r"\bsocial\b"),
        ("newsletter", r"\bnewsletters?\b|\bdigests?\b"),
        ("personal", r"\bpersonal\b"),
        ("transactional", r"\btransactional\b|\breceipts?\b|\botps?\b"),
        ("general", r"\bgeneral\b"),
    )
    for category, pattern in patterns:
        if re.search(pattern, question, re.IGNORECASE):
            return category
    return None


def _chat_sse_event(payload):
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _chat_stream_response(
    user,
    task,
    retrieval,
    searched,
    references,
    *,
    warning=None,
    statistics=None,
    statistics_source=False,
    static_answer=None,
):
    def events():
        metadata = {
            "type": "meta",
            "retrieval": retrieval,
            "searched": searched,
            "retrieval_warning": warning,
            "statistics": statistics,
        }
        yield _chat_sse_event(metadata)
        if static_answer is not None:
            answer = static_answer
            yield _chat_sse_event({"type": "delta", "text": answer})
            yield _chat_sse_event({
                "type": "done",
                "answer": answer,
                "references": [],
            })
            return

        cited_references = []
        response_text = []
        system_prompt = (
            ai_service.CHAT_SYSTEM_PROMPT
            + "\nRespond with plain text, not JSON, and do not output an email_ids field."
        )
        if references:
            system_prompt += (
                "\nFor every factual statement based on retrieved emails, include a citation "
                "using the exact format [#EMAIL_ID]. Only cite IDs present in the supplied "
                "records."
            )
        try:
            for text_chunk in ai_service.stream_text(user, task, system_prompt=system_prompt):
                response_text.append(text_chunk)
                yield _chat_sse_event({"type": "delta", "text": text_chunk})
            answer = "".join(response_text).strip()
            if not answer or answer.lower() == "not found":
                answer = "not found"
            elif statistics_source:
                suffix = "\n\nSource: PostgreSQL mailbox statistics."
                answer += suffix
                yield _chat_sse_event({"type": "delta", "text": suffix})
            else:
                cited_ids = {
                    int(email_id)
                    for email_id in re.findall(r"\[#(\d+)\]", answer)
                }
                cited_references = [
                    item for item in references if item["id"] in cited_ids
                ]
                if not cited_references:
                    answer = "not found"
            yield _chat_sse_event({
                "type": "done",
                "answer": answer,
                "references": cited_references,
            })
        except Exception as ex:
            logging.getLogger("mailmind.ai").exception("Chat streaming failed")
            detail = ex.detail if isinstance(ex, HTTPException) else (
                f"Chat streaming failed: {type(ex).__name__}"
            )
            yield _chat_sse_event({"type": "error", "detail": detail})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@r.post("/ai/chat")
def chat(b: Chat, u=Depends(current_user), db=Depends(get_db)):
    if not u.ai_consent:
        raise HTTPException(403, "Enable AI processing in Settings first")
    original_question = b.question
    question = original_question
    query_rewrite_warning = None
    rewrite = None
    if b.history or not _is_statistics_question(question):
        try:
            rewrite = _rewrite_chat_query(u, question, b.history)
            question = (
                getattr(rewrite, "standalone_question", "").strip()
                or question
            )
        except HTTPException as ex:
            logging.getLogger("mailmind.ai").warning(
                "Chat query rewrite failed (%s); using the original question",
                ex.detail,
            )
            query_rewrite_warning = (
                f"Query rewrite failed ({ex.detail}); searched using the original question."
            )

    if rewrite is not None:
        english_query = getattr(rewrite, "english_query", "").strip() or question
        hindi_query = getattr(rewrite, "hindi_query", "").strip() or question
        search_queries = []
        seen_queries = set()
        for search_query in (english_query, hindi_query):
            normalized = search_query.casefold()
            if normalized and normalized not in seen_queries:
                search_queries.append(search_query)
                seen_queries.add(normalized)
        keywords = []
        seen_keywords = set()
        for keyword in getattr(rewrite, "keywords", []):
            if not isinstance(keyword, str):
                continue
            keyword = " ".join(keyword.split()).strip()
            normalized = keyword.casefold()
            if normalized and normalized not in seen_keywords:
                keywords.append(keyword)
                seen_keywords.add(normalized)
        keywords = keywords[:10] or _chat_keywords(question)
    else:
        english_query = question
        search_queries = [question]
        keywords = _chat_keywords(question)

    account_id = b.account
    if account_id is None:
        lowered_question = question.lower()
        account_id = next(
            (
                account.id
                for account in db.scalars(select(Account).where(Account.user_id == u.id))
                if account.email.lower() in lowered_question
            ),
            None,
        )
    category = _question_category(question, b.category)
    folder = b.folder
    if folder is None:
        folder = next(
            (
                value
                for value, pattern in (
                    ("inbox", r"\binbox\b"),
                    ("sent", r"\bsent\b"),
                    ("drafts", r"\bdrafts?\b"),
                    ("archived", r"\barchived?\b"),
                )
                if re.search(pattern, question, re.IGNORECASE)
            ),
            None,
        )
    unread = b.unread
    if unread is None:
        if re.search(
            r"\b(unread|unseen|not read)\b|पढ़े नहीं|नहीं पढ़ा|अपठित",
            question,
            re.IGNORECASE,
        ):
            unread = True
        elif (
            not _is_specific_email_read_request(question)
            and re.search(r"\bread\b|पढ़े हुए|पढ़ा हुआ", question, re.IGNORECASE)
        ):
            unread = False
    start, end = _question_date_range(question, b.start, b.end)
    senders, sender_filter = _question_sender(db, u, question, b.sender)

    base = scoped(u, account_id)
    if category:
        base.append(Email.category == category)
    if folder:
        base.append(Email.folder == folder)
    if sender_filter is not None:
        base.append(sender_filter)
    if unread is not None:
        base.append(Email.is_read == (not unread))
    if start:
        base.append(Email.date >= _utc_naive(start))
    if end:
        base.append(Email.date < _utc_naive(end))

    if _is_statistics_question(question) and keywords:
        predicate, _rank = _keyword_search_parts(
            keywords, db.get_bind().dialect.name
        )
        if predicate is not None:
            base.append(predicate)
    stats = _chat_statistics(db, base)
    if _is_statistics_question(question):
        db.refresh(u)
        if not u.ai_consent:
            raise HTTPException(403, "Enable AI processing in Settings first")
        task = (
            f"{_chat_history_context(b.history)}"
            f"Question: {original_question}\n"
            f"Standalone question: {question}\n"
            "The following values were computed directly by PostgreSQL using the requested "
            f"mailbox filters: {json.dumps(stats, default=str)}"
        )
        retrieval = {
            "mode": "postgresql_statistics",
            "semantic_matches": 0,
            "keyword_matches": 0,
            "sources_sent": 0,
        }
        if b.stream:
            return _chat_stream_response(
                u,
                task,
                retrieval,
                0,
                [],
                statistics=stats,
                statistics_source=True,
                warning=query_rewrite_warning,
            )
        result = ai_service.run(
            u,
            ai_service.Answer,
            task,
            system_prompt=ai_service.CHAT_SYSTEM_PROMPT,
        )
        answer = result.answer.strip()
        if answer.lower() == "not found":
            answer = "not found"
        else:
            answer += "\n\nSource: PostgreSQL mailbox statistics."
        response = {
            "answer": answer,
            "references": [],
            "searched": 0,
            "statistics": stats,
            "retrieval": {
                "mode": "postgresql_statistics",
                "semantic_matches": 0,
                "keyword_matches": 0,
                "sources_sent": 0,
            },
        }
        if query_rewrite_warning:
            response["retrieval_warning"] = query_rewrite_warning
        return response

    keyword_ids = []
    if keywords:
        keyword_ids = _keyword_search_ids(db, base, keywords)

    semantic_ranked = {}
    semantic_chunks = {}
    semantic_errors = []
    successful_searches = 0
    if senders != []:
        for search_query in search_queries:
            try:
                results = vector_service.semantic_search(
                    user_id=u.id,
                    query=search_query,
                    account_id=account_id,
                    category=category,
                    folder=folder,
                    sender=senders,
                    start=start,
                    end=end,
                    is_read=None if unread is None else not unread,
                    limit=20,
                    include_chunks=True,
                )
                successful_searches += 1
                query_chunks = {}
                for result in results:
                    email_id = result[0]
                    score = float(result[1]) if len(result) > 1 else 0
                    chunk_text = str(result[2]) if len(result) > 2 else ""
                    chunk_index = result[3] if len(result) > 3 else None
                    try:
                        chunk_index = int(chunk_index) if chunk_index is not None else None
                    except (TypeError, ValueError):
                        chunk_index = None
                    email_chunks = query_chunks.setdefault(email_id, {})
                    chunk_key = (
                        chunk_index if chunk_index is not None else chunk_text
                    )
                    current = email_chunks.get(chunk_key)
                    if current is None or score > current[0]:
                        email_chunks[chunk_key] = (score, chunk_index, chunk_text)

                query_email_order = sorted(
                    query_chunks,
                    key=lambda email_id: max(
                        chunk[0] for chunk in query_chunks[email_id].values()
                    ),
                    reverse=True,
                )
                for rank, email_id in enumerate(query_email_order, 1):
                    semantic_ranked[email_id] = (
                        semantic_ranked.get(email_id, 0) + 1 / (60 + rank)
                    )
                    email_chunks = semantic_chunks.setdefault(email_id, {})
                    for chunk_key, chunk in query_chunks[email_id].items():
                        current = email_chunks.get(chunk_key)
                        if current is None or chunk[0] > current[0]:
                            email_chunks[chunk_key] = chunk
            except Exception as ex:
                logging.getLogger("mailmind.vectors").exception(
                    "Semantic email search failed for a rewritten query"
                )
                semantic_errors.append(type(ex).__name__)

    semantic_error = (
        semantic_errors[0] if semantic_errors and not semantic_ranked else None
    )
    semantic_warning = None
    if semantic_errors and semantic_ranked:
        semantic_warning = (
            f"Some vector searches failed ({', '.join(dict.fromkeys(semantic_errors))}); "
            "the remaining query results were used."
        )
    elif semantic_errors and successful_searches:
        semantic_error = semantic_errors[0]

    if not semantic_ranked and not semantic_errors:
        retrieval = {
            "mode": "none",
            "semantic_matches": 0,
            "keyword_matches": len(keyword_ids),
            "sources_sent": 0,
        }
        warnings = [query_rewrite_warning] if query_rewrite_warning else []
        if keyword_ids:
            warnings.append(
                "No vector results met the relevance threshold; no answer was generated."
            )
        warning = " ".join(warnings) if warnings else None
        if b.stream:
            return _chat_stream_response(
                u,
                None,
                retrieval,
                0,
                [],
                warning=warning,
                static_answer="not found",
            )
        response = {
            "answer": "not found",
            "references": [],
            "searched": 0,
            "retrieval": retrieval,
        }
        if warning:
            response["retrieval_warning"] = warning
        return response

    ranked = dict(semantic_ranked)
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

    if not rows:
        if semantic_errors:
            raise HTTPException(
                503,
                "Vector search is unavailable and keyword search found no emails. "
                "Check Qdrant connectivity and the backend logs.",
            )
        retrieval = {
            "mode": "none",
            "semantic_matches": len(semantic_ranked),
            "keyword_matches": len(keyword_ids),
            "sources_sent": 0,
        }
        if b.stream:
            return _chat_stream_response(
                u,
                None,
                retrieval,
                0,
                [],
                warning=query_rewrite_warning,
                static_answer="not found",
            )
        response = {
            "answer": "not found",
            "references": [],
            "searched": 0,
            "retrieval": retrieval,
        }
        if query_rewrite_warning:
            response["retrieval_warning"] = query_rewrite_warning
        return response

    rerank_documents = [
        _retrieved_email_block(email, semantic_chunks.get(email.id, {}))
        for email in rows
    ]
    try:
        rerank_scores = vector_service.rerank(english_query, rerank_documents)
    except Exception as ex:
        logging.getLogger("mailmind.vectors").exception("Email reranking failed")
        raise HTTPException(
            503, f"Local email reranking is unavailable: {type(ex).__name__}"
        ) from ex
    rows = [
        email
        for email, _score in sorted(
            zip(rows, rerank_scores),
            key=lambda item: item[1],
            reverse=True,
        )[:CHAT_RERANK_TOP_K]
    ]

    specific_email_request = _is_specific_email_read_request(question)
    if specific_email_request:
        rows = rows[:1]

    context_rows = []
    context_blocks = []
    context_size = 0
    for email in rows:
        email_chunks = semantic_chunks.get(email.id, {})
        chunk_count = min(len(email_chunks), CHAT_CHUNKS_PER_EMAIL)
        while True:
            if specific_email_request:
                block = _retrieved_email_block(email, email_chunks, full_body=True)
            else:
                block = _retrieved_email_block(
                    email,
                    email_chunks,
                    max_chunks=chunk_count,
                )
            if context_size + len(block) <= CHAT_CONTEXT_CHAR_BUDGET:
                break
            if specific_email_request or chunk_count <= 1:
                break
            chunk_count -= 1
        if context_size + len(block) > CHAT_CONTEXT_CHAR_BUDGET:
            break
        context_rows.append(email)
        context_blocks.append(block)
        context_size += len(block)
    rows = context_rows
    by_id = {email.id: email for email in rows}

    db.refresh(u)
    if not u.ai_consent:
        raise HTTPException(403, "Enable AI processing in Settings first")
    task = (
        f"{_chat_history_context(b.history)}"
        f"Question: {original_question}\n"
        f"Standalone question for mailbox search: {question}\n"
        f"Retrieved emails ({len(rows)}; this is a search subset, not the whole mailbox):\n"
        + "\n".join(context_blocks)
    )
    retrieval = {
        "mode": (
            "keyword_fallback" if semantic_error
            else "hybrid" if semantic_ranked and keyword_ids
            else "semantic" if semantic_ranked
            else "keyword" if keyword_ids
            else "none"
        ),
        "semantic_matches": len(semantic_ranked),
        "keyword_matches": len(keyword_ids),
        "sources_sent": len(rows),
    }
    warnings = [
        message for message in (query_rewrite_warning, semantic_warning) if message
    ]
    if semantic_error:
        warnings.append(
            f"Vector search failed ({semantic_error}); answered from PostgreSQL keyword matches."
        )
    warning = " ".join(warnings) if warnings else None
    if b.stream:
        return _chat_stream_response(
            u,
            task,
            retrieval,
            len(rows),
            [view(email) for email in rows],
            warning=warning,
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
    else:
        answer = "not found"
        references = []
    retrieval = {
        "mode": (
            "keyword_fallback" if semantic_error
            else "hybrid" if semantic_ranked and keyword_ids
            else "semantic" if semantic_ranked
            else "keyword" if keyword_ids
            else "none"
        ),
        "semantic_matches": len(semantic_ranked),
        "keyword_matches": len(keyword_ids),
        "sources_sent": len(rows),
    }
    response = {
        "answer": answer,
        "references": references,
        "searched": len(rows),
        "statistics": stats,
        "retrieval": retrieval,
    }
    if warning:
        response["retrieval_warning"] = warning
    return response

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
    vector_service.delete_vectors(u.id)
    db.execute(delete(Email).where(Email.user_id == u.id)); db.execute(delete(Account).where(Account.user_id == u.id)); db.commit(); return {"ok": True}
