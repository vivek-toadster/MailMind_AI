"""Consent-gated local FastEmbed indexing and user-scoped Qdrant storage."""
import hashlib
import json
import logging
import threading
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import TypedDict

from fastapi import HTTPException
from qdrant_client import QdrantClient, models
from sqlalchemy import func, select, update

from ..core.config import settings
from ..database import Account, Email
from .ai_service import clean_email_body

log = logging.getLogger("mailmind.vectors")


class EmbeddingConfig(TypedDict):
    name: str
    dimension: int
    token_limit: int
    query_prefix: str
    passage_prefix: str


MODEL_CONFIG: EmbeddingConfig = {
    "name": "intfloat/multilingual-e5-large",
    "dimension": 1024,
    "token_limit": 512,
    "query_prefix": "query: ",
    "passage_prefix": "passage: ",
}
MODEL_NAME = MODEL_CONFIG["name"]
MODEL_DIMENSION = MODEL_CONFIG["dimension"]
MODEL_TOKEN_LIMIT = MODEL_CONFIG["token_limit"]
CHUNK_TOKEN_LIMIT = MODEL_TOKEN_LIMIT - 18
CHUNK_OVERLAP_TOKENS = 20
MAX_MATCHING_CHUNKS_PER_EMAIL = 3
COLLECTION = f"mailmind_emails_{MODEL_NAME.replace('/', '_').replace('-', '_')}"
LEGACY_COLLECTIONS = ("mailmind_emails_fastembed_384", "mailmind_emails")
POINT_NAMESPACE = uuid.UUID("41101c37-1035-4db4-b54a-a8004c4a23ee")
_EMBEDDING_MODEL = None
_EMBEDDING_LOCK = threading.Lock()
_RERANKER_MODEL = None
_RERANKER_LOCK = threading.Lock()


def _client():
    if settings.qdrant_host.startswith(("http://", "https://")):
        return QdrantClient(url=settings.qdrant_host, api_key=settings.qdrant_api_key or None)
    return QdrantClient(
        host=settings.qdrant_host,
        port=settings.qdrant_port,
        api_key=settings.qdrant_api_key or None,
    )


def _ensure_collection(client):
    if client.collection_exists(COLLECTION):
        info = client.get_collection(COLLECTION)
        vector_config = info.config.params.vectors
        size = vector_config.size if hasattr(vector_config, "size") else None
        if size != MODEL_DIMENSION:
            raise RuntimeError(
                f"Qdrant collection {COLLECTION!r} has dimension {size}; "
                f"FastEmbed model {MODEL_NAME!r} requires {MODEL_DIMENSION}"
            )
    else:
        client.create_collection(
            collection_name=COLLECTION,
            vectors_config=models.VectorParams(
                size=MODEL_DIMENSION,
                distance=models.Distance.COSINE,
            ),
        )
    schema = client.get_collection(COLLECTION).payload_schema or {}
    for field, field_type in (
        ("user_id", models.PayloadSchemaType.INTEGER),
        ("account_id", models.PayloadSchemaType.INTEGER),
        ("email_id", models.PayloadSchemaType.INTEGER),
        ("category", models.PayloadSchemaType.KEYWORD),
        ("folder", models.PayloadSchemaType.KEYWORD),
        ("sender", models.PayloadSchemaType.KEYWORD),
        ("is_read", models.PayloadSchemaType.BOOL),
        ("date_ts", models.PayloadSchemaType.INTEGER),
    ):
        if field not in schema:
            client.create_payload_index(
                collection_name=COLLECTION,
                field_name=field,
                field_schema=field_type,
            )


def _embedding_model():
    global _EMBEDDING_MODEL
    with _EMBEDDING_LOCK:
        if _EMBEDDING_MODEL is None:
            from fastembed import TextEmbedding

            _EMBEDDING_MODEL = TextEmbedding(
                model_name=MODEL_NAME,
                threads=1,
                lazy_load=False,
            )
        return _EMBEDDING_MODEL


def _reranker_model():
    global _RERANKER_MODEL
    with _RERANKER_LOCK:
        if _RERANKER_MODEL is None:
            from fastembed.rerank.cross_encoder import TextCrossEncoder

            _RERANKER_MODEL = TextCrossEncoder(
                model_name=settings.fastembed_reranker_model,
                threads=1,
                lazy_load=False,
            )
        return _RERANKER_MODEL


def rerank(query: str, documents: list[str]) -> list[float]:
    if not documents:
        return []
    model = _reranker_model()
    with _RERANKER_LOCK:
        scores = [float(score) for score in model.rerank(query, documents)]
    if len(scores) != len(documents):
        raise RuntimeError(
            f"FastEmbed reranker returned {len(scores)} scores for {len(documents)} documents"
        )
    return scores


def _embed(texts: list[str], query: bool = False) -> list[list[float]]:
    if not texts:
        return []
    model = _embedding_model()
    prefix = MODEL_CONFIG["query_prefix"] if query else MODEL_CONFIG["passage_prefix"]
    prefixed_texts = [f"{prefix}{text}" for text in texts]
    with _EMBEDDING_LOCK:
        vectors = [vector.tolist() for vector in model.embed(prefixed_texts, batch_size=32)]
    if len(vectors) != len(texts):
        raise RuntimeError(f"FastEmbed returned {len(vectors)} vectors for {len(texts)} texts")
    for vector in vectors:
        if len(vector) != MODEL_DIMENSION:
            raise RuntimeError(
                f"FastEmbed returned {len(vector)} dimensions; expected {MODEL_DIMENSION}"
            )
    return vectors


def _token_count(tokenizer, text: str) -> int:
    return len(tokenizer.encode(text).ids)


def _chunks(text: str, token_limit: int = CHUNK_TOKEN_LIMIT) -> list[str]:
    text = " ".join(text.split())
    if not text:
        return []
    if token_limit < 1:
        raise ValueError("FastEmbed chunk token limit must be positive")
    model = _embedding_model()
    tokenizer = model.model.tokenizer
    if tokenizer is None:
        raise RuntimeError("FastEmbed tokenizer did not load")
    with _EMBEDDING_LOCK:
        tokenizer.no_truncation()
        try:
            encoding = tokenizer.encode(text)
        finally:
            tokenizer.enable_truncation(max_length=MODEL_TOKEN_LIMIT)
        offsets = [offset for offset in encoding.offsets if offset[1] > offset[0]]
        if not offsets:
            return []
        token_budget = token_limit - (len(encoding.ids) - len(offsets))
        if token_budget < 1:
            raise RuntimeError("FastEmbed model has no available chunk token budget")

        chunks = []
        overlap = min(CHUNK_OVERLAP_TOKENS, token_budget - 1)
        start = 0
        while start < len(offsets):
            end = min(start + token_budget, len(offsets))
            while end > start:
                candidate = text[offsets[start][0]:offsets[end - 1][1]].strip()
                if _token_count(tokenizer, candidate) <= token_limit:
                    break
                end -= 1
            if end == start:
                raise ValueError("FastEmbed could not create a token-bounded email chunk")
            chunks.append(candidate)
            if end >= len(offsets):
                break
            start = max(start + 1, end - overlap)
    return chunks


def _body_chunks_with_header(body: str, header: str) -> list[str]:
    if not body.strip():
        return []
    model = _embedding_model()
    tokenizer = model.model.tokenizer
    if tokenizer is None:
        raise RuntimeError("FastEmbed tokenizer did not load")

    header = _chunks(header, CHUNK_TOKEN_LIMIT - 18)[0]
    header_tokens = _token_count(tokenizer, header)
    body_limit = CHUNK_TOKEN_LIMIT - header_tokens
    while body_limit > 0:
        body_chunks = _chunks(body, body_limit)
        combined = [f"{header} {chunk}" for chunk in body_chunks]
        over_limit = [
            _token_count(tokenizer, chunk) - CHUNK_TOKEN_LIMIT
            for chunk in combined
        ]
        if not any(count > 0 for count in over_limit):
            return combined
        body_limit -= max(count for count in over_limit)
    raise ValueError("Email subject and sender leave no token budget for body text")


def _email_document(email: Email):
    body = clean_email_body(email.body or email.snippet)
    date = email.date
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    else:
        date = date.astimezone(timezone.utc)
    header = (
        f"Sender: {email.sender or '(unknown)'}\n"
        f"Subject: {email.subject or '(no subject)'}\n"
        f"Date: {date.isoformat()}"
    )
    body_header = (
        f"Subject: {' '.join((email.subject or '(no subject)').split())} | "
        f"Sender: {' '.join((email.sender or '(unknown)').split())}"
    )
    document_hash = hashlib.sha256(
        json.dumps(
            {
                "format_version": 3,
                "header": header,
                "body": body,
                "model": MODEL_NAME,
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    return header, body, body_header, document_hash


def _email_filter(user_id: int, email_id: int):
    return models.Filter(
        must=[
            models.FieldCondition(key="user_id", match=models.MatchValue(value=user_id)),
            models.FieldCondition(key="email_id", match=models.MatchValue(value=email_id)),
        ]
    )


def _point_id(email: Email, chunk_index: int) -> str:
    return str(
        uuid.uuid5(
            POINT_NAMESPACE,
            f"{MODEL_NAME}:{email.user_id}:{email.id}:{chunk_index}",
        )
    )


def _existing_point_ids(client, point_filter):
    ids, offset = [], None
    while True:
        points, offset = client.scroll(
            collection_name=COLLECTION,
            scroll_filter=point_filter,
            limit=256,
            offset=offset,
            with_payload=False,
            with_vectors=False,
        )
        ids.extend(point.id for point in points)
        if offset is None:
            return ids


def _cleanup_old_chunks(client, user_id: int, email_id: int, expected_ids: set[str]):
    old_ids = _existing_point_ids(client, _email_filter(user_id, email_id))
    stale = [point_id for point_id in old_ids if str(point_id) not in expected_ids]
    if stale:
        client.delete(
            collection_name=COLLECTION,
            points_selector=models.PointIdsList(points=stale),
            wait=True,
        )


def _email_payload(
    email: Email,
    chunk_text: str | None = None,
    chunk_index: int | None = None,
):
    date = email.date
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    else:
        date = date.astimezone(timezone.utc)
    payload = {
        "user_id": email.user_id,
        "account_id": email.account_id,
        "email_id": email.id,
        "sender": (email.sender or "").lower(),
        "subject": email.subject or "",
        "date": date.isoformat(),
        "date_ts": int(date.timestamp()),
        "category": email.category,
        "is_read": bool(email.is_read),
        "folder": email.folder,
    }
    if chunk_text is not None:
        payload["chunk_text"] = chunk_text
    if chunk_index is not None:
        payload["chunk_index"] = chunk_index
    return payload


def update_email_payload(email: Email, client=None):
    client = client or _client()
    if client.collection_exists(COLLECTION):
        client.set_payload(
            collection_name=COLLECTION,
            payload=_email_payload(email),
            points=models.FilterSelector(
                filter=_email_filter(email.user_id, email.id),
            ),
            wait=True,
        )


def _set_index_progress(db, user_id: int, account_ids: list[int], running: bool,
                        indexed_by_account: dict[int, int], totals: dict[int, int]):
    for account_id in account_ids:
        db.execute(
            update(Account)
            .where(Account.id == account_id, Account.user_id == user_id)
            .values(
                vector_indexing=running,
                vector_indexed=indexed_by_account.get(account_id, 0),
                vector_index_total=totals.get(account_id, 0),
            )
        )
    db.commit()


def index_emails(db, user, account_id: int | None = None, force: bool = False):
    """Index all eligible emails in bounded SQL and embedding batches."""
    db.refresh(user)
    if not user.ai_consent:
        raise HTTPException(403, "Enable AI processing in Settings first")
    client = _client()
    _ensure_collection(client)
    account_query = select(Account.id).where(Account.user_id == user.id)
    if account_id is not None:
        account_query = account_query.where(Account.id == account_id)
    account_ids = list(db.scalars(account_query.order_by(Account.id)))
    total_rows = db.execute(
        select(Email.account_id, func.count(Email.id))
        .where(
            Email.user_id == user.id,
            Email.account_id.in_(account_ids) if account_ids else Email.account_id == -1,
        )
        .group_by(Email.account_id)
    ).all()
    totals = {email_account_id: count for email_account_id, count in total_rows}
    for account in account_ids:
        totals.setdefault(account, 0)
    indexed_by_account: dict[int, int] = defaultdict(int)
    _set_index_progress(db, user.id, account_ids, True, indexed_by_account, totals)

    last_id = 0
    indexed = skipped = 0
    try:
        while True:
            db.refresh(user)
            if not user.ai_consent:
                break
            query = select(Email).where(
                Email.user_id == user.id,
                Email.id > last_id,
                Email.account_id.in_(account_ids) if account_ids else Email.account_id == -1,
            )
            batch = list(db.scalars(query.order_by(Email.id).limit(25)))
            if not batch:
                break
            last_id = batch[-1].id
            pending = []
            for email in batch:
                header, body, body_header, digest = _email_document(email)
                chunks = _chunks(header) + _body_chunks_with_header(body, body_header)
                if not force and email.vector_hash == digest:
                    update_email_payload(email, client)
                    skipped += 1
                    continue
                if chunks:
                    pending.append((email, digest, chunks))
            flat_chunks = [chunk for _, _, chunks in pending for chunk in chunks]
            vectors = []
            for offset in range(0, len(flat_chunks), 32):
                vectors.extend(_embed(flat_chunks[offset:offset + 32]))
            points = []
            vector_index = 0
            expected_by_email = {}
            for email, digest, chunks in pending:
                ids = []
                for chunk_index, chunk in enumerate(chunks):
                    point_id = _point_id(email, chunk_index)
                    ids.append(point_id)
                    points.append(
                        models.PointStruct(
                            id=point_id,
                            vector=vectors[vector_index],
                            payload=_email_payload(email, chunk, chunk_index),
                        )
                    )
                    vector_index += 1
                expected_by_email[email.id] = (email, digest, set(ids))
            try:
                for offset in range(0, len(points), 64):
                    client.upsert(
                        collection_name=COLLECTION,
                        points=points[offset:offset + 64],
                        wait=True,
                    )
                for email_id, (email, digest, expected_ids) in expected_by_email.items():
                    _cleanup_old_chunks(client, user.id, email_id, expected_ids)
                    email.vector_hash = digest
                    indexed += 1
                db.commit()
            except Exception:
                for email, _, _ in pending:
                    email.vector_hash = None
                db.commit()
                try:
                    delete_vectors(user.id, email_ids=[email.id for email, _, _ in pending])
                except Exception:
                    log.exception("Failed to clean up partial Qdrant writes")
                raise
            for email in batch:
                indexed_by_account[email.account_id] += 1
            _set_index_progress(
                db,
                user.id,
                account_ids,
                True,
                indexed_by_account,
                totals,
            )
            db.refresh(user)
            if not user.ai_consent:
                if expected_by_email:
                    delete_vectors(user.id, email_ids=list(expected_by_email))
                for email, _, _ in pending:
                    email.vector_hash = None
                db.commit()
                break
    except Exception:
        db.rollback()
        raise
    finally:
        _set_index_progress(
            db,
            user.id,
            account_ids,
            False,
            indexed_by_account,
            totals,
        )
    return {"indexed": indexed, "skipped": skipped}


def semantic_search(user_id: int, query: str, account_id: int | None = None,
                    category: str | None = None, folder: str | None = None,
                    sender: str | list[str] | None = None, start: datetime | None = None,
                    end: datetime | None = None, is_read: bool | None = None,
                    limit: int = 20, include_chunks: bool = False,
                    score_threshold: float | None = None):
    threshold = (
        settings.vector_score_threshold if score_threshold is None else score_threshold
    )
    if not 0 <= threshold <= 1:
        raise ValueError("Vector score threshold must be between 0 and 1")
    client = _client()
    if not client.collection_exists(COLLECTION):
        return []
    query_vector = _embed([query], query=True)[0]
    conditions = [
        models.FieldCondition(key="user_id", match=models.MatchValue(value=user_id))
    ]
    if account_id is not None:
        conditions.append(models.FieldCondition(key="account_id", match=models.MatchValue(value=account_id)))
    if category:
        conditions.append(models.FieldCondition(key="category", match=models.MatchValue(value=category)))
    if folder:
        conditions.append(models.FieldCondition(key="folder", match=models.MatchValue(value=folder)))
    if sender:
        sender_values = [sender] if isinstance(sender, str) else sender
        conditions.append(
            models.FieldCondition(key="sender", match=models.MatchAny(any=sender_values))
        )
    if is_read is not None:
        conditions.append(models.FieldCondition(key="is_read", match=models.MatchValue(value=is_read)))
    if start:
        start = start.replace(tzinfo=timezone.utc) if start.tzinfo is None else start.astimezone(timezone.utc)
        conditions.append(models.FieldCondition(key="date_ts", range=models.Range(gte=int(start.timestamp()))))
    if end:
        end = end.replace(tzinfo=timezone.utc) if end.tzinfo is None else end.astimezone(timezone.utc)
        conditions.append(models.FieldCondition(key="date_ts", range=models.Range(lt=int(end.timestamp()))))
    response = client.query_points(
        collection_name=COLLECTION,
        query=query_vector,
        query_filter=models.Filter(
            must=conditions,
            must_not=[
                models.FieldCondition(
                    key="folder",
                    match=models.MatchAny(any=["trash", "spam"]),
                )
            ],
        ),
        limit=(
            limit * MAX_MATCHING_CHUNKS_PER_EMAIL if include_chunks else limit
        ),
        with_payload=True,
        score_threshold=threshold,
    )
    scores = {}
    for point in response.points:
        payload = point.payload or {}
        email_id = payload.get("email_id")
        if email_id is None:
            continue
        score = float(point.score or 0)
        if score < threshold:
            continue
        if include_chunks:
            chunk_index = payload.get("chunk_index")
            try:
                chunk_index = int(chunk_index) if chunk_index is not None else None
            except (TypeError, ValueError):
                chunk_index = None
            chunk_text = str(payload.get("chunk_text") or "")
            chunks = scores.setdefault(email_id, {})
            chunk_key = chunk_index if chunk_index is not None else chunk_text
            current = chunks.get(chunk_key)
            if current is None or score > current[0]:
                chunks[chunk_key] = (score, chunk_index, chunk_text)
        else:
            scores[email_id] = max(scores.get(email_id, float("-inf")), score)
    if include_chunks:
        results = []
        for email_id, chunks in sorted(
            scores.items(),
            key=lambda item: max(chunk[0] for chunk in item[1].values()),
            reverse=True,
        ):
            selected = sorted(
                chunks.values(), key=lambda chunk: chunk[0], reverse=True
            )[:MAX_MATCHING_CHUNKS_PER_EMAIL]
            selected.sort(
                key=lambda chunk: (
                    chunk[1] is None,
                    chunk[1] if chunk[1] is not None else -chunk[0],
                )
            )
            results.extend(
                (email_id, score, chunk_text, chunk_index)
                for score, chunk_index, chunk_text in selected
            )
        return results
    return sorted(scores.items(), key=lambda item: item[1], reverse=True)


def delete_vectors(user_id: int, email_ids: list[int] | None = None,
                   account_id: int | None = None):
    client = _client()
    for collection in (COLLECTION, *LEGACY_COLLECTIONS):
        if not client.collection_exists(collection):
            continue
        conditions = [
            models.FieldCondition(key="user_id", match=models.MatchValue(value=user_id))
        ]
        if account_id is not None:
            conditions.append(models.FieldCondition(key="account_id", match=models.MatchValue(value=account_id)))
        if email_ids is not None:
            if not email_ids:
                continue
            conditions.append(models.FieldCondition(key="email_id", match=models.MatchAny(any=email_ids)))
        client.delete(
            collection_name=collection,
            points_selector=models.FilterSelector(filter=models.Filter(must=conditions)),
            wait=True,
        )
