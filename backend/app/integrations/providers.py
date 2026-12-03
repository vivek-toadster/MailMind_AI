"""Gmail API and Microsoft Graph clients: OAuth, fetch, actions."""
import base64, html, re, time
from datetime import datetime, timezone
from email.utils import getaddresses
from urllib.parse import urlencode, quote
import httpx
from ..core.config import settings
from ..core.security import seal, unseal

GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
GRAPH = "https://graph.microsoft.com/v1.0/me"

class ReauthRequired(Exception): pass

def conf(p):
    if p == "gmail":
        return dict(id=settings.gmail_client_id, secret=settings.gmail_client_secret, redirect=settings.gmail_redirect_uri,
                    auth="https://accounts.google.com/o/oauth2/v2/auth", token="https://oauth2.googleapis.com/token",
                    scope="https://www.googleapis.com/auth/gmail.modify")
    base = "https://login.microsoftonline.com/common/oauth2/v2.0"
    return dict(id=settings.microsoft_client_id, secret=settings.microsoft_client_secret, redirect=settings.microsoft_redirect_uri,
                auth=base + "/authorize", token=base + "/token", scope="offline_access User.Read Mail.ReadWrite")

def auth_url(p, state):
    c = conf(p)
    q = dict(client_id=c["id"], redirect_uri=c["redirect"], response_type="code", scope=c["scope"], state=state)
    q |= {"access_type": "offline", "prompt": "consent select_account"} if p == "gmail" else {"prompt": "select_account"}
    return c["auth"] + "?" + urlencode(q)

def _token(p, **data):
    c = conf(p)
    r = httpx.post(c["token"], data=dict(client_id=c["id"], client_secret=c["secret"], **data), timeout=30)
    if r.status_code in (400, 401):
        raise ReauthRequired("Authorization expired or revoked. Reconnect this account.")
    r.raise_for_status()
    t = r.json()
    t["expires_at"] = time.time() + t.get("expires_in", 3600) - 60
    return t

def exchange(p, code):
    t = _token(p, grant_type="authorization_code", code=code, redirect_uri=conf(p)["redirect"])
    h = {"Authorization": "Bearer " + t["access_token"]}
    r = httpx.get(GMAIL + "/profile" if p == "gmail" else GRAPH, headers=h, timeout=30)
    r.raise_for_status()
    j = r.json()
    return (j.get("emailAddress") or j.get("mail") or j.get("userPrincipalName")).lower(), t

def call(db, acc, method, url, **kw):
    t = unseal(acc.token)
    if time.time() >= t["expires_at"]:
        new = _token(acc.provider, grant_type="refresh_token", refresh_token=t.get("refresh_token", ""))
        t = {**t, **new}
        acc.token = seal(t); db.commit()
    headers = {"Authorization": "Bearer " + t["access_token"], **kw.pop("headers", {})}
    for attempt in range(5):
        r = httpx.request(method, url, headers=headers, timeout=60, **kw)
        limited = r.status_code in (429, 503) or (r.status_code == 403 and "ratelimit" in r.text.lower())
        if not limited: break
        time.sleep(min(int(r.headers.get("retry-after", 2 ** attempt)), 60))
    if r.status_code == 401:
        raise ReauthRequired("Access was revoked. Reconnect this account.")
    r.raise_for_status()
    return r.json() if r.content else {}

def to_text(s):
    s = re.sub(r"(?is)<blockquote\b[^>]*>", "\n> ", s)
    s = re.sub(r"(?is)</blockquote\s*>", "\n", s)
    s = re.sub(r"(?is)<(script|style|head).*?</\1>", " ", s)
    s = re.sub(r"(?i)<(br|/p|/div|/tr|/li|/h\d)[^>]*>", "\n", s)
    s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    return re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[ \t\xa0]+", " ", s)).strip()

def _gmail_parts(part, out):
    data = part.get("body", {}).get("data")
    if part.get("filename"):
        out["files"].append({"name": part["filename"], "type": part.get("mimeType"), "size": part.get("body", {}).get("size", 0)})
    elif data and part.get("mimeType") in ("text/plain", "text/html"):
        out[part["mimeType"]] = out.get(part["mimeType"], "") + base64.urlsafe_b64decode(data + "===").decode("utf-8", "replace")
    for p in part.get("parts", []):
        _gmail_parts(p, out)

def gmail_parse(m):
    h = {x["name"].lower(): x["value"] for x in m["payload"].get("headers", [])}
    out = {"files": []}
    _gmail_parts(m["payload"], out)
    labels = set(m.get("labelIds", []))
    name, addr = (getaddresses([h.get("from", "")]) or [("", "")])[0]
    folder = ("trash" if "TRASH" in labels else "spam" if "SPAM" in labels else "drafts" if "DRAFT" in labels
              else "inbox" if "INBOX" in labels else "sent" if "SENT" in labels else "archived")
    category = ("promotion" if "CATEGORY_PROMOTIONS" in labels else "social" if "CATEGORY_SOCIAL" in labels
                else "newsletter" if "list-unsubscribe" in h else "personal" if "CATEGORY_PERSONAL" in labels else "general")
    return dict(sender_name=name or addr, sender=addr.lower(),
                recipients=", ".join(a for _, a in getaddresses([h.get("to", ""), h.get("cc", "")]) if a),
                subject=h.get("subject", ""), snippet=html.unescape(m.get("snippet", "")),
                body=(out.get("text/plain") or to_text(out.get("text/html", "")))[:100_000],
                date=datetime.fromtimestamp(int(m["internalDate"]) / 1000, timezone.utc).replace(tzinfo=None),
                is_read="UNREAD" not in labels, starred="STARRED" in labels, folder=folder,
                important="IMPORTANT" in labels, category=category, provider_labels=sorted(labels),
                attachments=out["files"])

def fetch(db, acc):
    """Yield every message in the mailbox, following provider pagination."""
    if acc.provider == "gmail":
        page = None
        while True:
            params = {"maxResults": 100} | ({"pageToken": page} if page else {})
            j = call(db, acc, "GET", GMAIL + "/messages", params=params)
            for ref in j.get("messages", []):
                m = call(db, acc, "GET", f"{GMAIL}/messages/{ref['id']}", params={"format": "full"})
                yield ref["id"], gmail_parse(m)
            page = j.get("nextPageToken")
            if not page: break
        return
    pref = {"Prefer": 'IdType="ImmutableId"'}
    folders = {}
    for known, mine in [("inbox", "inbox"), ("sentitems", "sent"), ("drafts", "drafts"), ("archive", "archived"), ("deleteditems", "trash"), ("junkemail", "spam")]:
        try: folders[call(db, acc, "GET", f"{GRAPH}/mailFolders/{known}", headers=pref)["id"]] = mine
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 404: raise
    url = GRAPH + "/messages?$top=50&$orderby=receivedDateTime%20desc&$select=id,subject,from,toRecipients,ccRecipients,bodyPreview,body,receivedDateTime,isRead,isDraft,flag,importance,parentFolderId,hasAttachments,categories"
    while url:
        j = call(db, acc, "GET", url, headers=pref)
        for m in j.get("value", []):
            f = (m.get("from") or {}).get("emailAddress", {})
            files = []
            labels = list(m.get("categories") or [])
            parent_folder = m.get("parentFolderId")
            if parent_folder in folders:
                labels.append(f"folder:{folders[parent_folder]}")
            if m.get("hasAttachments"):
                a = call(db, acc, "GET", f"{GRAPH}/messages/{quote(m['id'])}/attachments?$select=name,contentType,size", headers=pref)
                files = [{"name": x.get("name"), "type": x.get("contentType"), "size": x.get("size", 0)} for x in a.get("value", [])]
            body = m.get("body", {})
            yield m["id"], dict(
                sender_name=f.get("name", ""), sender=f.get("address", "").lower(),
                recipients=", ".join(r["emailAddress"].get("address", "") for r in m.get("toRecipients", []) + m.get("ccRecipients", [])),
                subject=m.get("subject") or "", snippet=m.get("bodyPreview", ""),
                body=(to_text(body.get("content", "")) if body.get("contentType") == "html" else body.get("content", ""))[:100_000],
                date=datetime.fromisoformat(m["receivedDateTime"].replace("Z", "+00:00")).replace(tzinfo=None),
                is_read=m.get("isRead", True), starred=m.get("flag", {}).get("flagStatus") == "flagged",
                folder="drafts" if m.get("isDraft") else folders.get(m.get("parentFolderId"), "archived"),
                important=m.get("importance") == "high", category="general",
                provider_labels=labels,
                attachments=files)
        url = j.get("@odata.nextLink")

def act(db, acc, pid, action):
    if acc.provider == "gmail":
        u = f"{GMAIL}/messages/{pid}"
        if action == "trash": return call(db, acc, "POST", u + "/trash")
        add, rem = {"read": ([], ["UNREAD"]), "unread": (["UNREAD"], []), "star": (["STARRED"], []),
                    "unstar": ([], ["STARRED"]), "archive": ([], ["INBOX"])}[action]
        return call(db, acc, "POST", u + "/modify", json={"addLabelIds": add, "removeLabelIds": rem})
    u, pref = f"{GRAPH}/messages/{quote(pid)}", {"Prefer": 'IdType="ImmutableId"'}
    if action in ("archive", "trash"):
        return call(db, acc, "POST", u + "/move", headers=pref, json={"destinationId": "archive" if action == "archive" else "deleteditems"})
    body = {"read": {"isRead": True}, "unread": {"isRead": False}, "star": {"flag": {"flagStatus": "flagged"}}, "unstar": {"flag": {"flagStatus": "notFlagged"}}}[action]
    return call(db, acc, "PATCH", u, headers=pref, json=body)
