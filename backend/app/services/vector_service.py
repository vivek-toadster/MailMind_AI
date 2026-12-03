"""Consent-gated Gemini embeddings and user-scoped Qdrant storage."""
import hashlib
import json
import logging
import time
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from qdrant_client import QdrantClient, models
from sqlalchemy import select

from ..core.config import settings
from ..database import Email
from .ai_service import clean_email_body

log = logging.getLogger("mailmind.vectors")
COLLECTION = "mailmind_emails"
CHUNK_SIZE = 1800
CHUNK_OVERLAP = 200
EMBEDDING_REQUEST_DELAY_SECONDS = 1.0
POINT_NAMESPACE = uuid.UUID("41101c37-1035-4db4-b54a-a8004c4a23ee")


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
        if size != settings.embedding_dimension:
            raise RuntimeError(
                f"Qdrant collection {COLLECTION!r} has dimension {size}; "
                f"configured EMBEDDING_DIMENSION is {settings.embedding_dimension}"
            )
    else:
        client.create_collection(
            collection_name=COLLECTION,
            vectors_config=models.VectorParams(
                size=settings.embedding_dimension,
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
        ("date_ts", models.PayloadSchemaType.INTEGER),
    ):
        if field not in schema:
            client.create_payload_index(
                collection_name=COLLECTION,
                field_name=field,
                field_schema=field_type,
            )


def _embedding_client():
    if not settings.embedding_api_key:
        raise HTTPException(503, "EMBEDDING_API_KEY is not configured on the server")
    from google import genai

    return genai.Client(api_key=settings.embedding_api_key)


def _embed_content(client, model: str, contents, config):
    for attempt in range(4):
        try:
            response = client.models.embed_content(
                model=model,
                contents=contents,
                config=config,
            )
        except Exception as ex:
            status = getattr(ex, "code", None) or getattr(ex, "status_code", None)
            if status not in (429, 500, 502, 503, 504, "RESOURCE_EXHAUSTED") or attempt == 3:
                raise
            time.sleep(min(2 ** attempt, 8))
            continue
        if attempt < 3:
            time.sleep(EMBEDDING_REQUEST_DELAY_SECONDS)
        return response
    raise RuntimeError("Gemini embedding retry loop ended unexpectedly")


def _embed(texts: list[str], task_type: str) -> list[list[float]]:
    from google.genai import types

    client = _embedding_client()
    result: list[list[float]] = []
    model = settings.embedding_model
    if model.endswith("embedding-2"):
        config = types.EmbedContentConfig(output_dimensionality=settings.embedding_dimension)
        prefix = "task: search result | query: " if task_type == "RETRIEVAL_QUERY" else "title: none | text: "
        for value in texts:
            response = _embed_content(client, model, prefix + value, config)
            if not response.embeddings:
                raise RuntimeError("Gemini returned no embeddings")
            result.append(list(response.embeddings[0].values))
    else:
        config = types.EmbedContentConfig(
            task_type=task_type,
            output_dimensionality=settings.embedding_dimension,
        )
        for offset in range(0, len(texts), 32):
            response = _embed_content(client, model, texts[offset:offset + 32], config)
            if not response.embeddings:
                raise RuntimeError("Gemini returned no embeddings")
            result.extend(list(item.values) for item in response.embeddings)
    if len(result) != len(texts):
        raise RuntimeError(f"Gemini returned {len(result)} vectors for {len(texts)} texts")
    for vector in result:
        if len(vector) != settings.embedding_dimension:
            raise RuntimeError(
                f"Gemini returned {len(vector)} dimensions; expected {settings.embedding_dimension}"
            )
    return result


def _chunks(text: str) -> list[str]:
    text = " ".join(text.split())
    if not text:
        return []
    chunks = []
    start = 0
    while start < len(text):
        end = min(start + CHUNK_SIZE, len(text))
        if end < len(text):
            boundary = text.rfind(" ", start + CHUNK_SIZE // 2, end)
            if boundary > start:
                end = boundary
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(start + 1, end - CHUNK_OVERLAP)
    return chunks


def _email_document(email: Email):
    body = clean_email_body(email.body or email.snippet)
    content = f"Subject: {email.subject or '(no subject)'}\n\n{body}".strip()
    document_hash = hashlib.sha256(
        json.dumps(
            {
                "content": content,
                "sender": email.sender,
                "date": email.date.isoformat(),
                "category": email.category,
                "folder": email.folder,
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    return content, document_hash


def _email_filter(user_id: int, email_id: int):
    return models.Filter(
        must=[
            models.FieldCondition(key="user_id", match=models.MatchValue(value=user_id)),
            models.FieldCondition(key="email_id", match=models.MatchValue(value=email_id)),
        ]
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


def index_emails(db, user, account_id: int | None = None, force: bool = False):
    """Index all eligible emails in bounded SQL and embedding batches."""
    db.refresh(user)
    if not user.ai_consent:
        raise HTTPException(403, "Enable AI processing in Settings first")
    if not settings.embedding_api_key:
        raise HTTPException(503, "EMBEDDING_API_KEY is not configured on the server")
    client = _client()
    _ensure_collection(client)
    last_id = 0
    indexed = skipped = 0
    while True:
        db.refresh(user)
        if not user.ai_consent:
            break
        query = select(Email).where(Email.user_id == user.id, Email.id > last_id)
        if account_id is not None:
            query = query.where(Email.account_id == account_id)
        batch = list(db.scalars(query.order_by(Email.id).limit(25)))
        if not batch:
            break
        last_id = batch[-1].id
        pending = []
        for email in batch:
            content, digest = _email_document(email)
            if not content or (not force and email.vector_hash == digest):
                skipped += 1
                continue
            chunks = _chunks(content)
            if chunks:
                pending.append((email, digest, chunks))
        flat_chunks = [chunk for _, _, chunks in pending for chunk in chunks]
        vectors = []
        for offset in range(0, len(flat_chunks), 32):
            vectors.extend(_embed(flat_chunks[offset:offset + 32], "RETRIEVAL_DOCUMENT"))
        points = []
        vector_index = 0
        expected_by_email = {}
        for email, digest, chunks in pending:
            ids = []
            date = email.date
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            else:
                date = date.astimezone(timezone.utc)
            date_ts = int(date.timestamp())
            for chunk_index, chunk in enumerate(chunks):
                point_id = str(uuid.uuid5(POINT_NAMESPACE, f"{email.user_id}:{email.id}:{chunk_index}"))
                ids.append(point_id)
                points.append(
                    models.PointStruct(
                        id=point_id,
                        vector=vectors[vector_index],
                        payload={
                            "user_id": email.user_id,
                            "account_id": email.account_id,
                            "email_id": email.id,
                            "sender": email.sender,
                            "date": date.isoformat(),
                            "date_ts": date_ts,
                            "category": email.category,
                            "folder": email.folder,
                            "text": chunk,
                        },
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
        except Exception:
            for email, _, _ in pending:
                email.vector_hash = None
            db.commit()
            try:
                delete_vectors(user.id, email_ids=[email.id for email, _, _ in pending])
            except Exception:
                log.exception("Failed to clean up partial Qdrant writes")
            raise
        db.refresh(user)
        if not user.ai_consent:
            if expected_by_email:
                delete_vectors(user.id, email_ids=list(expected_by_email))
            for email, _, _ in pending:
                email.vector_hash = None
            db.commit()
            break
        db.commit()
    return {"indexed": indexed, "skipped": skipped}


def semantic_search(user_id: int, query: str, account_id: int | None = None,
                    category: str | None = None, folder: str | None = None,
                    sender: str | None = None, start: datetime | None = None,
                    end: datetime | None = None, limit: int = 30):
    client = _client()
    if not client.collection_exists(COLLECTION):
        return []
    query_vector = _embed([query], "RETRIEVAL_QUERY")[0]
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
        conditions.append(models.FieldCondition(key="sender", match=models.MatchValue(value=sender.lower())))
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
        limit=limit,
        with_payload=True,
    )
    scores = {}
    for point in response.points:
        email_id = point.payload.get("email_id")
        if email_id is not None:
            scores[email_id] = max(scores.get(email_id, float("-inf")), point.score)
    return sorted(scores.items(), key=lambda item: item[1], reverse=True)


def delete_vectors(user_id: int, email_ids: list[int] | None = None,
                   account_id: int | None = None):
    client = _client()
    if not client.collection_exists(COLLECTION):
        return
    conditions = [
        models.FieldCondition(key="user_id", match=models.MatchValue(value=user_id))
    ]
    if account_id is not None:
        conditions.append(models.FieldCondition(key="account_id", match=models.MatchValue(value=account_id)))
    if email_ids:
        conditions.append(models.FieldCondition(key="email_id", match=models.MatchAny(any=email_ids)))
    client.delete(
        collection_name=COLLECTION,
        points_selector=models.FilterSelector(filter=models.Filter(must=conditions)),
        wait=True,
    )
