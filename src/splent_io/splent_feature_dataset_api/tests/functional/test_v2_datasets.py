"""API v2's datasets (v2/datasets.py): the public list and its pages,
filters and order; a draft made, read, changed and deleted; by DOI; the
lineage; /me/datasets; and how v2 answers a token it does not take."""

import io
import zipfile

from splent_io.splent_feature_dataset_api.tests.helpers import MODEL, auth

PROBLEM = "application/problem+json"


def _public_id(test_client, dataset_id) -> str:
    from splent_io.splent_feature_dataset.models import DataSet

    with test_client.application.app_context():
        return DataSet.query.get(dataset_id).public_id


def _draft(test_client, token, **fields):
    body = {
        "title": "A v2 draft",
        "filename": "model.uvl",
        "content": MODEL,
        "authors": [{"name": "Lovelace, Ada"}],
        **fields,
    }
    return test_client.post("/api/v2/datasets", headers=auth(token), json=body)


# ── The token ────────────────────────────────────────────────────────────────


def test_no_token_is_a_401_with_its_challenge(test_client):
    response = test_client.get("/api/v2/me/datasets")

    assert response.status_code == 401
    assert response.mimetype == PROBLEM
    assert response.headers["WWW-Authenticate"] == 'Bearer realm="api"'
    assert response.get_json()["code"] == "unauthenticated"


def test_a_token_that_is_not_valid_is_a_401_invalid_token(test_client):
    response = test_client.get("/api/v2/me/datasets", headers=auth("splent_nope"))

    assert response.status_code == 401
    assert 'error="invalid_token"' in response.headers["WWW-Authenticate"]
    assert response.get_json()["code"] == "invalid_token"


def test_a_token_without_the_scope_is_a_403_naming_it(test_client, make_user, mint):
    with test_client.application.app_context():
        reader = mint(make_user("reader@example.com"), ["datasets:read"])

    response = _draft(test_client, reader)

    assert response.status_code == 403
    challenge = response.headers["WWW-Authenticate"]
    assert 'error="insufficient_scope"' in challenge
    assert 'scope="datasets:write"' in challenge
    assert response.get_json()["code"] == "insufficient_scope"


# ── A draft ──────────────────────────────────────────────────────────────────


def test_a_draft_is_made_from_a_file_and_named_by_its_public_id(test_client, token):
    response = _draft(test_client, token, tags=["a", "b"], publication_type="article")

    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    assert len(body["id"]) == 26
    assert response.headers["Location"].endswith(f"/api/v2/datasets/{body['id']}")
    assert body["status"] == "draft"
    assert body["tags"] == ["a", "b"]
    assert body["publication_type"] == "article"
    assert body["files_count"] == 1
    assert body["pid"] is None and body["landing_url"] is None
    assert body["created_at"].endswith("Z")
    assert "files" not in body
    assert body["links"]["files"].endswith(f"/api/v2/datasets/{body['id']}/files")


def test_the_same_idempotency_key_gives_the_first_draft_back(test_client, token):
    headers = auth(token, **{"Idempotency-Key": "draft-1"})
    body = {"title": "Once", "filename": "m.uvl", "content": MODEL}
    first = test_client.post("/api/v2/datasets", headers=headers, json=body)
    again = test_client.post("/api/v2/datasets", headers=headers, json=body)

    assert first.status_code == again.status_code == 201
    assert again.headers["Idempotent-Replayed"] == "true"
    assert again.get_json()["id"] == first.get_json()["id"]
    assert again.headers["Location"] == first.headers["Location"]
    reused = test_client.post(
        "/api/v2/datasets", headers=headers, json={**body, "title": "Other"}
    )
    assert reused.status_code == 422
    assert reused.mimetype == PROBLEM
    assert reused.get_json()["code"] == "idempotency_key_reused"


def test_a_draft_without_a_file_names_the_field(test_client, token):
    response = test_client.post(
        "/api/v2/datasets", headers=auth(token), json={"title": "Nothing"}
    )

    assert response.status_code == 400
    assert "file" in response.get_json()["errors"]


def test_metadata_that_does_not_fit_is_a_422(test_client, token):
    response = _draft(test_client, token, publication_type="poem")

    assert response.status_code == 422
    assert response.get_json()["code"] == "invalid_metadata"


def test_a_draft_is_its_owners_alone(test_client, token, make_user, mint):
    public_id = _draft(test_client, token).get_json()["id"]
    with test_client.application.app_context():
        stranger = mint(make_user("eve@example.com"), ["datasets:read"])

    own = test_client.get(f"/api/v2/datasets/{public_id}", headers=auth(token))
    seen = test_client.get(f"/api/v2/datasets/{public_id}", headers=auth(stranger))
    anyone = test_client.get(f"/api/v2/datasets/{public_id}")

    assert own.status_code == 200
    assert "private" in own.headers["Cache-Control"]
    assert seen.status_code == anyone.status_code == 404
    assert seen.mimetype == PROBLEM


def test_a_read_answers_304_to_the_etag_it_gave(test_client, token):
    public_id = _draft(test_client, token).get_json()["id"]
    url = f"/api/v2/datasets/{public_id}"
    first = test_client.get(url, headers=auth(token))

    again = test_client.get(
        url, headers=auth(token, **{"If-None-Match": first.headers["ETag"]})
    )

    assert again.status_code == 304


def test_patch_changes_what_it_sends_and_keeps_the_rest(test_client, token):
    draft = _draft(test_client, token, tags=["old"]).get_json()

    response = test_client.patch(
        f"/api/v2/datasets/{draft['id']}",
        headers=auth(token),
        json={"title": "Renamed", "tags": ["x", "y"]},
    )

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["title"] == "Renamed"
    assert body["tags"] == ["x", "y"]
    assert body["authors"] == draft["authors"]
    assert body["description"] == draft["description"]


def test_patch_of_a_published_dataset_is_a_409(test_client, token, published):
    public_id = _public_id(test_client, published[0])

    response = test_client.patch(
        f"/api/v2/datasets/{public_id}", headers=auth(token), json={"title": "No"}
    )

    assert response.status_code == 409
    assert response.get_json()["code"] == "not_a_draft"


def test_delete_takes_a_draft_and_refuses_a_published_one(
    test_client, token, published
):
    draft = _draft(test_client, token).get_json()["id"]

    gone = test_client.delete(f"/api/v2/datasets/{draft}", headers=auth(token))
    after = test_client.get(f"/api/v2/datasets/{draft}", headers=auth(token))
    kept = test_client.delete(
        f"/api/v2/datasets/{_public_id(test_client, published[0])}",
        headers=auth(token),
    )

    assert gone.status_code == 204
    assert after.status_code == 404
    assert kept.status_code == 409
    assert kept.get_json()["code"] == "not_deletable"


def test_another_accounts_draft_cannot_be_changed(test_client, token, make_user, mint):
    public_id = _draft(test_client, token).get_json()["id"]
    with test_client.application.app_context():
        other = mint(make_user("mallory@example.com"), ["write_dataset"])

    response = test_client.delete(f"/api/v2/datasets/{public_id}", headers=auth(other))

    assert response.status_code == 404


# ── The public list ──────────────────────────────────────────────────────────


def test_the_list_holds_what_is_published_a_page_at_a_time(
    test_client, token, upload, provider
):
    ids = []
    for title in ("Alpha", "Beta", "Gamma"):
        dataset_id = upload(token, title=title)
        test_client.post(f"/api/v1/datasets/{dataset_id}/publish", headers=auth(token))
        ids.append(_public_id(test_client, dataset_id))
    _draft(test_client, token, title="Hidden draft")

    first = test_client.get("/api/v2/datasets?limit=2&sort=title")
    body = first.get_json()

    assert first.status_code == 200
    assert [d["title"] for d in body["data"]][:2] == ["Alpha", "Beta"]
    assert body["page"] == {"limit": 2, "total": 3}
    assert 'rel="next"' in first.headers["Link"]
    assert first.headers["Cache-Control"].startswith("public")
    second = test_client.get(body["links"]["next"]).get_json()
    assert [d["title"] for d in second["data"]] == ["Gamma"]
    assert "next" not in second["links"]
    assert "Hidden draft" not in {d["title"] for d in body["data"] + second["data"]}


def test_the_list_is_filtered_by_name(test_client, token, published):
    tagged = test_client.get("/api/v2/datasets?tag=nothing-has-it").get_json()
    by_doi = test_client.get(f"/api/v2/datasets?doi={published[1]}").get_json()

    assert tagged["data"] == []
    assert [d["doi"] for d in by_doi["data"]] == [published[1]]


def test_a_parameter_that_does_not_fit_is_named(test_client):
    for query, name in (
        ("limit=0", "limit"),
        ("limit=101", "limit"),
        ("sort=size", "sort"),
        ("publication_type=poem", "publication_type"),
        ("published_after=yesterday", "published_after"),
        ("cursor=nope", "cursor"),
    ):
        response = test_client.get(f"/api/v2/datasets?{query}")
        assert response.status_code == 400, query
        assert response.mimetype == PROBLEM
        assert name in response.get_json()["errors"], query


def test_by_doi_answers_the_dataset_where_it_is(test_client, published):
    response = test_client.get(f"/api/v2/datasets/by-doi/{published[1]}")

    assert response.status_code == 200
    body = response.get_json()
    assert body["doi"] == published[1]
    assert response.headers["Content-Location"] == body["links"]["self"]
    assert test_client.get("/api/v2/datasets/by-doi/10.1/none").status_code == 404


def test_me_datasets_lists_the_callers_drafts_too(test_client, token, published):
    _draft(test_client, token, title="Mine")

    body = test_client.get("/api/v2/me/datasets", headers=auth(token)).get_json()
    drafts = test_client.get(
        "/api/v2/me/datasets?status=draft", headers=auth(token)
    ).get_json()

    titles = {d["title"] for d in body["data"]}
    assert "Mine" in titles and "API model" in titles
    assert {d["status"] for d in drafts["data"]} == {"draft"}


def test_the_lineage_is_a_page_of_versions(test_client, published):
    public_id = _public_id(test_client, published[0])

    body = test_client.get(f"/api/v2/datasets/{public_id}/versions").get_json()

    assert [d["id"] for d in body["data"]] == [public_id]
    assert body["latest"] == public_id


def test_the_archive_is_a_zip_of_its_files(test_client, published):
    public_id = _public_id(test_client, published[0])

    response = test_client.get(f"/api/v2/datasets/{public_id}/archive")

    assert response.status_code == 200
    assert response.mimetype == "application/zip"
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        assert any(name.endswith("model.uvl") for name in archive.namelist())
    bad = test_client.get(f"/api/v2/datasets/{public_id}/archive?formats=nope")
    assert bad.status_code == 400


def test_v1_answers_as_it_always_did(test_client, token, published):
    """v2 beside it changes nothing of v1's answers."""
    response = test_client.get(f"/api/v1/datasets/{published[0]}")

    assert response.status_code == 200
    assert response.get_json()["id"] == published[0]
    assert "files" in response.get_json()


# ── A token limited to some datasets ─────────────────────────────────────────


def test_a_limited_token_names_its_datasets_by_their_public_ids(
    test_client, token, upload
):
    from splent_io.splent_feature_dataset_api.tests.helpers import PASSWORD

    dataset_id = upload(token)
    public_id = _public_id(test_client, dataset_id)

    minted = test_client.post(
        "/api/v2/tokens",
        json={
            "email": "api@example.com",
            "password": PASSWORD,
            "scopes": ["datasets:read"],
            "resources": {"dataset": [public_id.lower()]},
        },
    )

    assert minted.status_code == 201, minted.get_json()
    limited = minted.get_json()
    assert limited["resources"] == {"dataset": [public_id]}
    mine = test_client.get(
        "/api/v2/me/datasets", headers=auth(limited["token"])
    ).get_json()
    assert [d["id"] for d in mine["data"]] == [public_id]
    unknown = test_client.post(
        "/api/v2/tokens",
        json={
            "email": "api@example.com",
            "password": PASSWORD,
            "resources": {"dataset": ["01ZZZZZZZZZZZZZZZZZZZZZZZZ"]},
        },
    )
    assert unknown.status_code == 400
    assert unknown.get_json()["code"] == "invalid_request"
