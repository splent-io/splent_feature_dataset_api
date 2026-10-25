"""What is published is read without a token (AP-4), a number of calls a
minute per address, and nothing else is."""

import pytest

from splent_io.splent_feature_dataset_api.tests.helpers import auth, serves_transfers

READS = [
    "/api/v1/datasets/{id}",
    "/api/v1/datasets/{id}/summary",
    "/api/v1/datasets/{id}/files",
    "/api/v1/datasets/{id}/versions",
    "/api/v1/datasets/doi/{doi}",
]


@pytest.mark.parametrize("path", READS)
def test_a_published_dataset_is_read_without_a_token(test_client, published, path):
    dataset_id, doi = published

    response = test_client.get(path.format(id=dataset_id, doi=doi))

    assert response.status_code == 200


def test_its_files_are_read_without_a_token(test_client, published, hubfile_model):
    dataset_id, _doi = published
    with test_client.application.app_context():
        file_id = hubfile_model.query.filter_by(dataset_id=dataset_id).first().id

    assert test_client.get(f"/api/v1/files/{file_id}").status_code == 200
    raw = test_client.get(f"/api/v1/files/{file_id}/raw")
    assert raw.status_code == 200
    assert raw.data.decode().startswith("features")


def test_the_list_without_a_token_holds_what_is_published(
    test_client, published, token, upload
):
    upload(token, title="A draft")

    listed = test_client.get("/api/v1/datasets").get_json()

    assert [d["id"] for d in listed["datasets"]] == [published[0]]
    assert listed["total"] == 1


@pytest.mark.parametrize(
    "path", ["/api/v1/datasets/{id}", "/api/v1/datasets/{id}/files"]
)
def test_a_draft_does_not_exist_for_a_caller_without_a_token(
    test_client, token, upload, path
):
    draft = upload(token)

    response = test_client.get(path.format(id=draft))

    assert response.status_code == 404
    assert response.get_json() == {"error": "Dataset not found"}


@pytest.mark.parametrize("path", ["/api/v1/me/datasets", "/api/v1/datasets/transfers"])
def test_what_is_an_accounts_own_takes_a_token(test_client, path):
    if "transfers" in path and not serves_transfers(test_client.application):
        pytest.skip("the app has no dataset_transfer, so it serves no transfer")
    response = test_client.get(path)

    assert response.status_code == 401
    assert response.get_json()["code"] == "unauthenticated"


def test_a_token_that_is_not_valid_is_refused_not_taken_for_nobody(
    test_client, published
):
    response = test_client.get(
        f"/api/v1/datasets/{published[0]}", headers=auth("splent_not_issued")
    )

    assert response.status_code == 403
    assert response.get_json()["code"] == "invalid_token"


def test_past_the_budget_a_caller_without_a_token_waits(
    test_client, published, monkeypatch
):
    monkeypatch.setitem(
        test_client.application.config, "APIKEYS_PUBLIC_READS_PER_MINUTE", 2
    )
    path = f"/api/v1/datasets/{published[0]}"

    answers = [test_client.get(path).status_code for _ in range(3)]

    assert answers == [200, 200, 429]
    refused = test_client.get(path)
    assert refused.get_json()["code"] == "rate_limited"
    assert 0 < int(refused.headers["Retry-After"]) <= 60
    # A caller with a token is not counted.
    with_token = test_client.get(path, headers=auth(_reader(test_client)))
    assert with_token.status_code == 200


def _reader(test_client):
    from splent_io.splent_feature_apikeys.services import ApiTokenService
    from splent_io.splent_feature_auth.repositories import UserRepository

    with test_client.application.app_context():
        user = UserRepository().create(
            email="reader@example.com", password="secret-123456", active=True
        )
        return ApiTokenService().mint(user, "reader", ["datasets:read"], 30)[1]


def test_a_hub_without_public_reads_asks_for_a_token(
    test_client, published, monkeypatch
):
    monkeypatch.setitem(
        test_client.application.config, "APIKEYS_PUBLIC_READS_PER_MINUTE", 0
    )

    response = test_client.get(f"/api/v1/datasets/{published[0]}")

    assert response.status_code == 401
    assert response.get_json()["code"] == "unauthenticated"


def test_a_withdrawn_doi_answers_its_tombstone_without_a_token(test_client, published):
    from splent_framework.db import db
    from splent_io.splent_feature_dataset.models import DataSet, DatasetStatus

    dataset_id, doi = published
    with test_client.application.app_context():
        db.session.get(DataSet, dataset_id).status = DatasetStatus.WITHDRAWN.value
        db.session.commit()

    response = test_client.get(f"/api/v1/datasets/doi/{doi}")

    assert response.status_code == 410
    assert response.get_json() == {"error": "Dataset withdrawn", "doi": doi}
