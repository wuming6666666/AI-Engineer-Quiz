"""Search and discovery.

Three complementary modes over one catalog:

  * keyword  - FTS5 full-text across title, description, tags, metadata
  * filter   - faceted structured filters (media type, tag, status, dates)
  * semantic - embedding cosine ranking ("natural language" / more-like-this)

Facet counts are returned alongside results so the UI can render a live,
drill-down sidebar.
"""
from __future__ import annotations

from typing import Optional

from . import ai
from .db import get_conn

SORTS = {
    "newest": "a.created_at DESC, a.id DESC",
    "oldest": "a.created_at ASC, a.id ASC",
    "name": "a.title ASC, a.id ASC",
    "largest": "a.size DESC, a.id DESC",
}


def _fts_query(q: str) -> str:
    """Turn user text into a safe FTS5 prefix query."""
    terms = [t for t in "".join(c if c.isalnum() or c.isspace() else " " for c in q).split() if t]
    return " ".join(f'"{t}"*' for t in terms)


def _normalise_tags(values) -> list[str]:
    """Return unique, trimmed, lowercase tag names in their original order."""
    if not values:
        return []
    if isinstance(values, str):
        values = [values]
    return list(dict.fromkeys(value.strip().lower() for value in values if value and value.strip()))


def search(
    *,
    q: str = "",
    media_type: Optional[str] = None,
    tag: Optional[str] = None,
    include_tags: Optional[list[str]] = None,
    exclude_tags: Optional[list[str]] = None,
    collection_id: Optional[int] = None,
    unassigned: bool = False,
    status: str = "active",
    sort: str = "newest",
    mode: str = "keyword",
    limit: int = 60,
    offset: int = 0,
) -> dict:
    conn = get_conn()
    # ``tag`` remains supported for existing callers; it is treated as one
    # additional required tag alongside the new multi-tag filter.
    included = _normalise_tags([*(include_tags or []), *([tag] if tag else [])])
    excluded = _normalise_tags(exclude_tags)

    # Semantic mode ranks the candidate pool by embedding similarity.
    if mode == "semantic" and q.strip() and not included and not excluded and not collection_id and not unassigned:
        return _semantic_search(q, media_type, status, limit, offset)

    where = ["a.status = ?"]
    params: list = [status]
    join_params: list = []
    join = ""

    if q.strip():
        join += " JOIN asset_fts f ON f.rowid = a.id"
        where.append("asset_fts MATCH ?")
        params.append(_fts_query(q))
    if media_type:
        where.append("a.media_type = ?")
        params.append(media_type)
    if included:
        placeholders = ",".join("?" for _ in included)
        where.append(
            "(SELECT COUNT(DISTINCT LOWER(TRIM(ti.name))) FROM asset_tags ati "
            "JOIN tags ti ON ti.id = ati.tag_id "
            f"WHERE ati.asset_id = a.id AND LOWER(TRIM(ti.name)) COLLATE NOCASE IN ({placeholders})) = ?"
        )
        params.extend(included)
        params.append(len(included))
    if excluded:
        placeholders = ",".join("?" for _ in excluded)
        where.append(
            "NOT EXISTS (SELECT 1 FROM asset_tags ate "
            "JOIN tags te ON te.id = ate.tag_id "
            f"WHERE ate.asset_id = a.id AND LOWER(TRIM(te.name)) COLLATE NOCASE IN ({placeholders}))"
        )
        params.extend(excluded)
    if collection_id:
        join += " JOIN collection_assets ca ON ca.asset_id = a.id AND ca.collection_id = ?"
        join_params.append(collection_id)
    if unassigned:
        where.append("NOT EXISTS (SELECT 1 FROM collection_assets ca WHERE ca.asset_id = a.id)")

    where_sql = " AND ".join(where)
    order = SORTS.get(sort, SORTS["newest"])

    total = conn.execute(
        f"SELECT COUNT(*) AS c FROM assets a{join} WHERE {where_sql}",
        [*join_params, *params],
    ).fetchone()["c"]

    rows = conn.execute(
        f"""SELECT a.* FROM assets a{join} WHERE {where_sql}
            ORDER BY {order} LIMIT ? OFFSET ?""",
        [*join_params, *params, limit, offset],
    ).fetchall()

    return {
        "total": total,
        "items": [_card(dict(r)) for r in rows],
        "facets": _facets(status),
        "mode": mode,
    }


def filtered_stats(
    *,
    q: str = "",
    media_type: Optional[str] = None,
    include_tags: Optional[list[str]] = None,
    exclude_tags: Optional[list[str]] = None,
    collection_id: Optional[int] = None,
    unassigned: bool = False,
) -> dict:
    """Aggregate active assets using the same filters as the library view."""
    conn = get_conn()
    included = _normalise_tags(include_tags)
    excluded = _normalise_tags(exclude_tags)
    where = ["a.status = ?"]
    params: list = ["active"]
    join_params: list = []
    join = ""

    if q.strip():
        join += " JOIN asset_fts f ON f.rowid = a.id"
        where.append("asset_fts MATCH ?")
        params.append(_fts_query(q))
    if media_type:
        where.append("a.media_type = ?")
        params.append(media_type)
    if included:
        placeholders = ",".join("?" for _ in included)
        where.append(
            "(SELECT COUNT(DISTINCT LOWER(TRIM(ti.name))) FROM asset_tags ati "
            "JOIN tags ti ON ti.id = ati.tag_id "
            f"WHERE ati.asset_id = a.id AND LOWER(TRIM(ti.name)) COLLATE NOCASE IN ({placeholders})) = ?"
        )
        params.extend(included)
        params.append(len(included))
    if excluded:
        placeholders = ",".join("?" for _ in excluded)
        where.append(
            "NOT EXISTS (SELECT 1 FROM asset_tags ate "
            "JOIN tags te ON te.id = ate.tag_id "
            f"WHERE ate.asset_id = a.id AND LOWER(TRIM(te.name)) COLLATE NOCASE IN ({placeholders}))"
        )
        params.extend(excluded)
    if collection_id:
        join += " JOIN collection_assets ca ON ca.asset_id = a.id AND ca.collection_id = ?"
        join_params.append(collection_id)
    if unassigned:
        where.append("NOT EXISTS (SELECT 1 FROM collection_assets ca WHERE ca.asset_id = a.id)")

    where_sql = " AND ".join(where)
    rows = conn.execute(
        f"SELECT a.media_type, COUNT(*) AS c, COALESCE(SUM(a.size), 0) AS bytes "
        f"FROM assets a{join} WHERE {where_sql} GROUP BY a.media_type",
        [*join_params, *params],
    ).fetchall()
    by_type = {r["media_type"]: r["c"] for r in rows}
    return {
        "total_assets": sum(r["c"] for r in rows),
        "total_bytes": sum(r["bytes"] for r in rows),
        "by_type": by_type,
    }


def _semantic_search(q, media_type, status, limit, offset) -> dict:
    conn = get_conn()
    qvec = ai.embed(q)
    where = ["status = ?", "embedding IS NOT NULL"]
    params: list = [status]
    if media_type:
        where.append("media_type = ?")
        params.append(media_type)
    rows = conn.execute(
        f"SELECT * FROM assets WHERE {' AND '.join(where)}", params
    ).fetchall()
    scored = []
    for r in rows:
        score = ai.cosine(qvec, ai.unpack_embedding(r["embedding"]))
        scored.append((score, r))
    scored.sort(key=lambda x: x[0], reverse=True)
    page = scored[offset:offset + limit]
    items = []
    for score, r in page:
        card = _card(dict(r))
        card["score"] = round(score, 4)
        items.append(card)
    return {"total": len(scored), "items": items, "facets": _facets(status), "mode": "semantic"}


def more_like(asset_id: int, limit: int = 12) -> list[dict]:
    conn = get_conn()
    base = conn.execute("SELECT embedding FROM assets WHERE id = ?", (asset_id,)).fetchone()
    if not base or not base["embedding"]:
        return []
    bvec = ai.unpack_embedding(base["embedding"])
    rows = conn.execute(
        "SELECT * FROM assets WHERE id != ? AND status = 'active' AND embedding IS NOT NULL",
        (asset_id,),
    ).fetchall()
    scored = [(ai.cosine(bvec, ai.unpack_embedding(r["embedding"])), r) for r in rows]
    scored.sort(key=lambda x: x[0], reverse=True)
    out = []
    for score, r in scored[:limit]:
        card = _card(dict(r))
        card["score"] = round(score, 4)
        out.append(card)
    return out


def _facets(status: str) -> dict:
    conn = get_conn()
    media = conn.execute(
        "SELECT media_type, COUNT(*) c FROM assets WHERE status = ? GROUP BY media_type ORDER BY c DESC",
        (status,),
    ).fetchall()
    tags = conn.execute(
        """SELECT t.name, COUNT(*) c FROM tags t
           JOIN asset_tags at ON at.tag_id = t.id
           JOIN assets a ON a.id = at.asset_id AND a.status = ?
           GROUP BY t.name ORDER BY c DESC LIMIT 25""",
        (status,),
    ).fetchall()
    return {
        "media_types": [{"value": r["media_type"], "count": r["c"]} for r in media],
        "tags": [{"value": r["name"], "count": r["c"]} for r in tags],
    }


def _card(a: dict) -> dict:
    """Compact asset representation for grid/list views."""
    return {
        "id": a["id"],
        "uuid": a["uuid"],
        "title": a["title"],
        "filename": a["filename"],
        "media_type": a["media_type"],
        "mime_type": a["mime_type"],
        "ext": a["ext"],
        "size": a["size"],
        "width": a["width"],
        "height": a["height"],
        "alt_text": a["alt_text"],
        "status": a["status"],
        "created_at": a["created_at"],
    }
