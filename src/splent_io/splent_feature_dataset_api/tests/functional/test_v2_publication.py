"""API v2's files (v2/files.py) and publication (v2/publication.py): a page
of files and the content of one, with its ETag and ranges; a publication
answered 202 at once and followed at its Location; the hub's policy as a
423; and a new version."""

import io

import pytest

from splent_io.splent_feature_dataset.publication import ProviderAuthError
from splent_io.splent_feature_dataset_api.tests.helpers import MODEL, auth

PROBLEM = "application/problem+json"


def _draft(test_client, token) -> str:
    response = test_client.post(
        "/api/v2/datasets",
        headers=auth(token),
        json={
            "title": "To publish",
            "filename": "model.uvl",
            "content": MODEL,
            "authors": [{"name": "Lovelace, Ada"}],
        },
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()["id"]


class _NotRun:
    id = "not-run"
    ended = False


@pytest.fixture
def stalled(monkeypatch):
    """The publications are claimed and queued, and never run."""
    monkeypatch.setattr(
        "splent_io.splent_feature_dataset.publishing.enqueue",
        lambda *args, **kwargs: _NotRun(),
    )
    monkeypatch.setattr(
        "splent_io.splent_feature_dataset.publishing.get_run",
        lambda run_id: _NotRun(),
    )


# ── Files ────────────────────────────────────────────────────────────────────


def test_the_files_of_a_dataset_are_a_list_of_their_own(test_client, token):
    public_id = _draft(test_client, token)

    body = test_client.get(
        f"/api/v2/datasets/{public_id}/files", headers=auth(token)
    ).get_json()

    [file] = body["data"]
    assert file["name"] == "model.uvl"
    assert file["dataset"] == public_id
    assert isinstance(file["id"], str)
    assert body["page"]["total"] == 1


def test_the_content_of_a_file_has_an_etag_and_ranges(test_client, token):
    public_id = _draft(test_client, token)
    file = test_client.get(
        f"/api/v2/datasets/{public_id}/files", headers=auth(token)
    ).get_json()["data"][0]
    url = file["links"]["content"]

    whole = test_client.get(url, headers=auth(token))
    again = test_client.get(
        url, headers=auth(token, **{"If-None-Match": whole.headers["ETag"]})
    )
    part = test_client.get(url, headers=auth(token, Range="bytes=0-7"))

    assert whole.status_code == 200
    assert whole.data == MODEL.encode()
    assert "private" in whole.headers["Cache-Control"]
    assert again.status_code == 304
    assert part.status_code == 206
    assert part.data == MODEL.encode()[:8]


def test_a_file_of_a_draft_is_not_there_for_anyone_else(test_client, token):
    public_id = _draft(test_client, token)
    file = test_client.get(
        f"/api/v2/datasets/{public_id}/files", headers=auth(token)
    ).get_json()["data"][0]

    assert test_client.get(file["links"]["self"]).status_code == 404
    assert test_client.get(file["links"]["content"]).status_code == 404


# ── The publication ──────────────────────────────────────────────────────────


def test_a_draft_has_an_unpublished_publication(test_client, token):
    public_id = _draft(test_client, token)

    body = test_client.get(
        f"/api/v2/datasets/{public_id}/publication", headers=auth(token)
    ).get_json()

    assert body["state"] == "unpublished"
    assert body["error"] is None


def test_publishing_answers_202_with_the_publication_to_follow(
    test_client, token, provider, stalled
):
    public_id = _draft(test_client, token)

    response = test_client.post(
        f"/api/v2/datasets/{public_id}/publication", headers=auth(token)
    )

    assert response.status_code == 202
    location = response.headers["Location"]
    assert location.endswith(f"/api/v2/datasets/{public_id}/publication")
    assert response.headers["Retry-After"]
    assert response.get_json()["state"] == "pending"
    followed = test_client.get(location, headers=auth(token)).get_json()
    assert followed["state"] == "pending"
    # Asked again while it goes on, it starts nothing new.
    again = test_client.post(
        f"/api/v2/datasets/{public_id}/publication", headers=auth(token)
    )
    assert again.status_code == 202
    assert provider.names().count("create") <= 1


def test_a_publication_that_ends_at_once_is_answered_published(
    test_client, token, provider
):
    public_id = _draft(test_client, token)

    response = test_client.post(
        f"/api/v2/datasets/{public_id}/publication", headers=auth(token)
    )

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["state"] == "published"
    assert body["pid"] and body["pid_scheme"] == "doi"
    assert body["landing_url"]
    dataset = test_client.get(f"/api/v2/datasets/{public_id}").get_json()
    assert dataset["status"] == "published"
    assert dataset["published_at"].endswith("Z")
    second = test_client.post(
        f"/api/v2/datasets/{public_id}/publication", headers=auth(token)
    )
    assert second.status_code == 409
    assert second.get_json()["code"] == "already_published"


def test_a_paused_hub_holds_it_as_a_423(test_client, token, provider, monkeypatch):
    monkeypatch.setitem(test_client.application.config, "DATASET_PUBLISH_PAUSED", True)
    public_id = _draft(test_client, token)

    response = test_client.post(
        f"/api/v2/datasets/{public_id}/publication", headers=auth(token)
    )

    assert response.status_code == 423
    assert response.mimetype == PROBLEM
    assert response.get_json()["code"] == "publication_paused"
    assert response.headers["Retry-After"]
    assert provider.names() == []


def test_a_provider_not_set_up_is_its_problem(test_client, token, provider):
    provider.configured = False
    public_id = _draft(test_client, token)

    response = test_client.post(
        f"/api/v2/datasets/{public_id}/publication", headers=auth(token)
    )

    assert response.status_code == ProviderAuthError.http_status
    assert response.get_json()["code"] == ProviderAuthError.code


def test_only_its_owner_publishes_it(test_client, token, provider, make_user, mint):
    with test_client.application.app_context():
        other = mint(make_user("trudy@example.com"), ["write_dataset"])
    public_id = _draft(test_client, token)

    response = test_client.post(
        f"/api/v2/datasets/{public_id}/publication", headers=auth(other)
    )

    assert response.status_code == 404


# ── A new version ────────────────────────────────────────────────────────────


def test_a_new_version_is_published_and_joins_the_lineage(test_client, token, provider):
    public_id = _draft(test_client, token)
    test_client.post(f"/api/v2/datasets/{public_id}/publication", headers=auth(token))

    response = test_client.post(
        f"/api/v2/datasets/{public_id}/versions",
        headers=auth(token),
        data={"file": (io.BytesIO(MODEL.encode()), "model.uvl")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 201, response.get_json()
    version = response.get_json()
    assert version["version"] == 2
    assert version["links"]["origin"].endswith(f"/api/v2/datasets/{public_id}")
    lineage = test_client.get(f"/api/v2/datasets/{public_id}/versions").get_json()
    assert [d["version"] for d in lineage["data"]] == [1, 2]
    assert lineage["latest"] == version["id"]


def test_a_new_version_without_a_file_names_it(test_client, token, provider):
    public_id = _draft(test_client, token)
    test_client.post(f"/api/v2/datasets/{public_id}/publication", headers=auth(token))

    response = test_client.post(
        f"/api/v2/datasets/{public_id}/versions", headers=auth(token), data={}
    )

    assert response.status_code == 400
    assert "file" in response.get_json()["errors"]
