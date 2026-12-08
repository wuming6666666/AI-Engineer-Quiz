"""Acceptance tests for combined search, pagination, CSV export, and edits."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import tempfile
import uuid

import pytest

os.environ.setdefault("KEEPSTACK_DATA_DIR", tempfile.mkdtemp(prefix="keepstack-search-export-test-"))
os.environ.setdefault("KEEPSTACK_AI_ENABLED", "false")

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from keepstack import ingest, search  # noqa: E402
from keepstack.audit import now_iso  # noqa: E402
from keepstack.auth import hash_password, make_token  # noqa: E402
from keepstack.db import get_conn, init_db, transaction  # noqa: E402
from keepstack.app import app  # noqa: E402


def _image_bytes(seed: str) -> bytes:
    color = hashlib.sha256(seed.encode("utf-8")).digest()[:3]
    buffer = io.BytesIO()
    Image.new("RGB", (96, 72), tuple(color)).save(buffer, format="JPEG")
    return buffer.getvalue()


def _asset(token: str, index: int, *, title: str | None = None):
    filename = f"asset-{uuid.uuid4().hex}.jpg"
    return ingest.ingest_stream(
        io.BytesIO(_image_bytes(f"{token}-{index}")), filename,
        run_ai=False, title=title or f"{token} asset {index}",
    )


def _collection(name: str) -> int:
    with transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO collections (uuid, name, kind, created_at) VALUES (?,?, 'folder', ?)",
            (str(uuid.uuid4()), name, now_iso()),
        )
    return cursor.lastrowid


def _assign(asset_id: int, collection_id: int) -> None:
    with transaction() as conn:
        conn.execute(
            "INSERT INTO collection_assets (collection_id, asset_id, added_at) VALUES (?,?,?)",
            (collection_id, asset_id, now_iso()),
        )


def _attach_tags(asset_id: int, *names: str) -> None:
    conn = get_conn()
    for name in names:
        normalized = name.strip().lower()
        conn.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (normalized,))
        tag_id = conn.execute("SELECT id FROM tags WHERE name = ?", (normalized,)).fetchone()["id"]
        conn.execute(
            "INSERT OR IGNORE INTO asset_tags (asset_id, tag_id, source) VALUES (?,?, 'manual')",
            (asset_id, tag_id),
        )
    conn.commit()
    ingest.reindex_fts(asset_id)


@pytest.fixture(scope="module")
def client():
    init_db()
    username = f"search-export-admin-{uuid.uuid4().hex[:8]}"
    with transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO users (username, password_hash, role, is_active, created_at) "
            "VALUES (?,?, 'admin', 1, ?)",
            (username, hash_password(uuid.uuid4().hex), now_iso()),
        )
        user_id = cursor.lastrowid

    with TestClient(app) as test_client:
        test_client.headers.update({"Authorization": "Bearer " + make_token(user_id, "admin")})
        yield test_client


def test_combined_search_filters_intersect_and_unassigned_is_distinct(client):
    marker = f"combo{uuid.uuid4().hex[:10]}"
    selected_collection = _collection(f"selected-{marker}")
    other_collection = _collection(f"other-{marker}")

    target = _asset(marker, 1)
    missing_tag = _asset(marker, 2)
    excluded = _asset(marker, 3)
    wrong_collection = _asset(marker, 4)
    unassigned = _asset(marker, 5)
    for asset in (target, missing_tag, excluded):
        _assign(asset["id"], selected_collection)
    _assign(wrong_collection["id"], other_collection)
    _attach_tags(target["id"], "approved", "campaign")
    _attach_tags(missing_tag["id"], "approved")
    _attach_tags(excluded["id"], "approved", "campaign", "internal")
    _attach_tags(wrong_collection["id"], "approved", "campaign")
    _attach_tags(unassigned["id"], "approved", "campaign")

    params = [
        ("q", marker + ' "'), ("collection_id", str(selected_collection)),
        ("media_type", "image"), ("include_tags", "approved"),
        ("include_tags", "campaign"), ("exclude_tags", "internal"),
    ]
    response = client.get("/api/assets", params=params)
    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert [item["uuid"] for item in response.json()["items"]] == [target["uuid"]]

    unassigned_response = client.get(
        "/api/assets", params=[("q", marker), ("unassigned", "true")]
    )
    assert [item["uuid"] for item in unassigned_response.json()["items"]] == [unassigned["uuid"]]


def test_pagination_is_complete_and_stable_for_equal_timestamps(client):
    marker = f"pagefixture{uuid.uuid4().hex[:10]}"
    assets = [_asset(marker, index) for index in range(23)]
    same_created_at = "2026-12-08T12:00:00+00:00"
    with transaction() as conn:
        conn.executemany(
            "UPDATE assets SET created_at = ? WHERE id = ?",
            [(same_created_at, asset["id"]) for asset in assets],
        )

    first = search.search(q=marker, sort="newest", limit=20, offset=0)
    second = search.search(q=marker, sort="newest", limit=20, offset=20)
    first_ids = [item["id"] for item in first["items"]]
    second_ids = [item["id"] for item in second["items"]]
    all_ids = first_ids + second_ids

    assert first["total"] == 23
    assert len(first_ids) == 20 and len(second_ids) == 3
    assert len(all_ids) == len(set(all_ids)) == 23
    assert all_ids == sorted((asset["id"] for asset in assets), reverse=True)
    assert all_ids == [item["id"] for item in search.search(q=marker, sort="newest", limit=30)["items"]]


def test_api_rejects_invalid_page_parameters(client):
    assert client.get("/api/assets", params={"limit": 0}).status_code == 422
    assert client.get("/api/assets", params={"offset": -1}).status_code == 422


def test_csv_exports_all_matching_rows_in_list_order_and_quotes_fields(client):
    marker = f"csvfixture{uuid.uuid4().hex[:10]}"
    collection_id = _collection(f"csv-{marker}")
    assets = [_asset(marker, index) for index in range(23)]
    for asset in assets:
        _assign(asset["id"], collection_id)
        _attach_tags(asset["id"], "csv-approved", "csv-campaign")

    same_created_at = "2026-12-08T12:00:00+00:00"
    with transaction() as conn:
        conn.executemany(
            "UPDATE assets SET created_at = ? WHERE id = ?",
            [(same_created_at, asset["id"]) for asset in assets],
        )

    special_asset = assets[0]
    special_title = f'{marker} 中文, "quoted"\nsecond line'
    special_description = '描述中有逗号, 引号 "quoted"\n以及换行'
    special_filename = '文件名, "quoted"\n第二行.jpg'
    client.patch(
        f"/api/assets/{special_asset['uuid']}",
        json={"title": special_title, "description": special_description},
    ).raise_for_status()
    with transaction() as conn:
        conn.execute("UPDATE assets SET filename = ? WHERE id = ?", (special_filename, special_asset["id"]))

    params = [
        ("q", marker), ("collection_id", str(collection_id)),
        ("media_type", "image"), ("include_tags", "csv-approved"),
        ("include_tags", "csv-campaign"), ("exclude_tags", "never-exclude"),
        ("sort", "oldest"),
    ]
    page_one = client.get("/api/assets", params=[*params, ("limit", "20"), ("offset", "0")]).json()
    page_two = client.get("/api/assets", params=[*params, ("limit", "20"), ("offset", "20")]).json()
    expected_ids = [item["uuid"] for item in page_one["items"] + page_two["items"]]

    response = client.get("/api/assets/export.csv", params=params)
    assert response.status_code == 200
    assert "attachment;" in response.headers["content-disposition"]
    text = response.content.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    rows = list(reader)
    assert reader.fieldnames == ["uuid", "title", "description", "filename", "media_type", "tags", "created_at"]
    assert [row["uuid"] for row in rows] == expected_ids
    assert len(rows) == 23  # Export is not limited to the first 20-row page.

    special_row = next(row for row in rows if row["uuid"] == special_asset["uuid"])
    assert special_row["title"] == special_title
    assert special_row["description"] == special_description
    assert special_row["filename"] == special_filename
    assert json.loads(special_row["tags"]) == ["csv-approved", "csv-campaign"]


def test_csv_zero_results_still_has_header_and_export_requires_login():
    columns = ["uuid", "title", "description", "filename", "media_type", "tags", "created_at"]
    with TestClient(app) as unauthenticated:
        response = unauthenticated.get("/api/assets/export.csv", params={"q": "nothingmatchesfixture"})
        assert response.status_code == 401

    # Use a small authenticated client token without depending on any seed account.
    init_db()
    username = f"export-empty-admin-{uuid.uuid4().hex[:8]}"
    with transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO users (username, password_hash, role, is_active, created_at) "
            "VALUES (?,?, 'admin', 1, ?)",
            (username, hash_password(uuid.uuid4().hex), now_iso()),
        )
        token = make_token(cursor.lastrowid, "admin")
    with TestClient(app) as authenticated:
        response = authenticated.get(
            "/api/assets/export.csv?include_tags=empty-filter-with-no-results",
            headers={"Authorization": "Bearer " + token},
        )
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"), newline="")))
    assert rows == [columns]


def test_edits_are_reflected_in_later_search_and_csv(client):
    asset = _asset(f"editfixture{uuid.uuid4().hex[:10]}", 1, title="beforeeditmarker title")
    old_term = "beforeeditmarker"
    new_term = f"afteredit{uuid.uuid4().hex[:10]}"
    new_description = f"descriptionchanged{uuid.uuid4().hex[:10]}"
    tag = f"updatedtag{uuid.uuid4().hex[:10]}"

    response = client.patch(
        f"/api/assets/{asset['uuid']}",
        json={"title": f"{new_term} revised title", "description": new_description},
    )
    assert response.status_code == 200
    assert client.get("/api/assets", params={"q": old_term}).json()["total"] == 0
    result = client.get("/api/assets", params={"q": new_term}).json()
    assert [item["uuid"] for item in result["items"]] == [asset["uuid"]]
    assert client.get("/api/assets", params={"q": new_description}).json()["total"] == 1

    add_response = client.post(f"/api/assets/{asset['uuid']}/tags", json={"name": tag})
    assert add_response.status_code == 200
    tagged = client.get("/api/assets", params={"include_tags": tag}).json()
    assert [item["uuid"] for item in tagged["items"]] == [asset["uuid"]]

    exported = client.get(
        "/api/assets/export.csv", params=[("q", new_term), ("include_tags", tag)]
    )
    exported_rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"), newline="")))
    assert len(exported_rows) == 1
    assert exported_rows[0]["title"] == f"{new_term} revised title"
    assert exported_rows[0]["description"] == new_description
    assert tag in json.loads(exported_rows[0]["tags"])

    remove_response = client.delete(f"/api/assets/{asset['uuid']}/tags/{tag}")
    assert remove_response.status_code == 200
    assert client.get("/api/assets", params={"include_tags": tag}).json()["total"] == 0
    removed_export = client.get(
        "/api/assets/export.csv", params=[("q", new_term), ("include_tags", tag)]
    )
    removed_rows = list(csv.reader(io.StringIO(removed_export.content.decode("utf-8-sig"), newline="")))
    assert removed_rows == [["uuid", "title", "description", "filename", "media_type", "tags", "created_at"]]
