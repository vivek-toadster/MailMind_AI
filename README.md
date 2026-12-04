# MailMind AI

Multi-account email intelligence: React + TypeScript frontend, FastAPI backend, Gmail + Outlook, Groq classification/chat, local FastEmbed embeddings, and Qdrant semantic search. No demo data.

## Screenshots

![MailMind AI dashboard overview](image.png)
![MailMind AI inbox with private email content redacted](image-1.png)
![MailMind AI insights with private chat content redacted](image-2.png)

## Run

Backend (Python 3.11+):

    cd backend
    python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
    pip install -r requirements.txt
    cp .env.example .env        # set SECRET_KEY + credentials; never commit .env
    uvicorn app.main:app --reload --port 8000

Frontend (Node 18+):

    cd frontend
    npm install
    npm run dev                 # http://localhost:5173

Open http://localhost:5173 (use "localhost", not 127.0.0.1), create a login, connect an account,
and grant AI consent in Settings before classification or vector indexing.
API docs: http://localhost:8000/docs

Index emails that were already synced:

    cd backend
    python -m app.cli index-emails
    python -m app.cli index-emails --user-id USER_ID --account-id ACCOUNT_ID
    python -m app.cli index-emails --user-id USER_ID --force

The command only indexes accounts whose owner has granted AI consent. The backend syncs connected
accounts at startup and every 15 minutes by default while it is running; configure
`AUTO_SYNC_INTERVAL_MINUTES` (minimum 15) and `AUTO_SYNC_ON_STARTUP` in `.env` if needed.
Manual sync remains available. Each cycle follows provider pagination and checks the full mailbox
(there is no incremental cursor yet, so frequent schedules use more provider API quota). After sync
it classifies new messages and indexes emails when the owner has consented.
`POST /api/ai/reclassify` starts a background reclassification for all emails (optionally scoped by
`{"account": ACCOUNT_ID}`).
Chat searches up to 20 Qdrant results plus PostgreSQL keyword matches, then sends at most five
bounded email excerpts per Groq request. Statistics use PostgreSQL aggregates, and transient Groq
rate limits are retried.

## Credentials

**Gmail** (Google Cloud Console): enable Gmail API; configure OAuth consent screen and add your addresses as test users;
create a "Web application" OAuth client with redirect URI `http://localhost:8000/api/oauth/gmail/callback`.
Scope used: `gmail.modify`.

**Outlook** (Microsoft Entra > App registrations): allow any organization and personal accounts; add Web redirect URI
`http://localhost:8000/api/oauth/outlook/callback`; create a client secret; delegated permissions
`User.Read`, `Mail.ReadWrite`, `offline_access`.

**Groq**: set `GROQ_API_KEY` (and optionally `GROQ_MODEL` to a model your key can use), then enable AI in Settings.

**Qdrant + local embeddings**: start Qdrant locally or configure a secured Qdrant endpoint with
`QDRANT_HOST`, `QDRANT_PORT`, and `QDRANT_API_KEY`. FastEmbed downloads
`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (384 dimensions, about 0.22 GB) on its
first use and runs it locally; no embedding API key is required. Long emails are split into
overlapping chunks within the model's 128-token limit. Email content is indexed only while the user
has AI consent enabled. Revoking consent removes the user's vectors.

The `/api/accounts` response includes each account's `indexing` state with `running`, `indexed`, and
`total`. Run `python -m app.cli index-emails` to resumably index already-synced emails in batches.

Run Qdrant locally for development:

    docker run --name mailmind-qdrant -p 127.0.0.1:6333:6333 -v qdrant_storage:/qdrant/storage qdrant/qdrant

**PostgreSQL**: set `DATABASE_URL=postgresql+psycopg://user:pass@localhost:5432/mailmind`. Empty uses local SQLite.

## Scope of this version

Done: premium UI, login, multi-account OAuth, sync, unified inbox + actions, search, analytics, leads, AI classify/chat/insights.

Not done yet:
- Redis/Celery (sync runs in FastAPI background tasks), Alembic migrations (tables auto-created)
- Sync follows Gmail and Microsoft Graph pagination and imports all messages; it still has no
  incremental cursor, and messages permanently deleted at the provider are not removed locally
- Charts and counts cover synced messages only; trash and spam are excluded
- New emails are classified after sync; existing emails can be classified in batches or with
  the reclassify-all action. There is no auto daily/weekly digest (ask in AI chat).
- UI primitives are custom Tailwind components, not the shadcn/ui package
- Attachments show metadata only (no download); no compose/reply
- Production hardening: HTTPS + secure cookies, login rate limiting, token revocation on logout
