"""A token limited to some datasets (AP-4): it acts on those lineages alone,
and reads the rest only where anyone may."""

import pytest

from splent_io.splent_feature_dataset_api.scopes import DELETE, PUBLISH, READ
from splent_io.splent_feature_dataset_api.tests.helpers import auth, uvl_file


@pytest.fixture
def ada(test_client):
    from splent_io.splent_feature_auth.models import User

    def _ada():
        return User.query.filter_by(email="api@example.com").one()

    return _ada


@pytest.fixture
def limited(test_client, token, upload, mint, ada):
    """Two drafts of api@example.com, and a token limited to the first."""
    first, second = upload(token, "First"), upload(token, "Second")
    with test_client.application.app_context():
        raw = mint(ada(), [READ, PUBLISH, DELETE], resources={"dataset": [first]})
    return {"first": first, "second": second, "token": raw}


def test_it_publishes_the_dataset_it_is_limited_to(test_client, limited, provider):
    response = test_client.post(
        f"/api/v1/datasets/{limited['first']}/publish", headers=auth(limited["token"])
    )

    assert response.status_code == 200


def test_it_cannot_touch_another_dataset_of_its_owner(test_client, limited, provider):
    response = test_client.post(
        f"/api/v1/datasets/{limited['second']}/publish", headers=auth(limited["token"])
    )

    assert response.status_code == 403
    assert response.get_json()["code"] == "token_restricted"
    assert provider.calls == []
    assert (
        test_client.delete(
            f"/api/v1/datasets/{limited['second']}", headers=auth(limited["token"])
        ).status_code
        == 403
    )


def test_it_does_not_see_another_draft_of_its_owner(test_client, limited):
    token = auth(limited["token"])

    assert (
        test_client.get(
            f"/api/v1/datasets/{limited['second']}", headers=token
        ).status_code
        == 404
    )
    own = test_client.get("/api/v1/me/datasets", headers=token).get_json()
    assert [d["id"] for d in own["datasets"]] == [limited["first"]]
    listed = test_client.get("/api/v1/datasets", headers=token).get_json()
    assert [d["id"] for d in listed["datasets"]] == [limited["first"]]


def test_it_reads_what_anyone_may(test_client, limited, published):
    """published is another dataset of the same owner, published."""
    response = test_client.get(
        f"/api/v1/datasets/{published[0]}", headers=auth(limited["token"])
    )

    assert response.status_code == 200


def test_it_reaches_the_new_versions_of_its_lineage(test_client, limited, provider):
    token = auth(limited["token"])
    test_client.post(f"/api/v1/datasets/{limited['first']}/publish", headers=token)

    version = test_client.post(
        f"/api/v1/datasets/{limited['first']}/new-version",
        headers=token,
        data={
            "file": uvl_file(
                "features\n    Root\n        optional\n            Other\n"
            )
        },
        content_type="multipart/form-data",
    )
    assert version.status_code == 200, version.get_json()

    newer = version.get_json()["dataset_id"]
    assert (
        test_client.get(f"/api/v1/datasets/{newer}/versions", headers=token).status_code
        == 200
    )


def test_it_cannot_make_a_new_dataset(test_client, limited, ada, mint):
    from splent_io.splent_feature_dataset_api.scopes import WRITE

    with test_client.application.app_context():
        writer = mint(ada(), [WRITE], resources={"dataset": [limited["first"]]})

    for path in ("/api/v1/datasets/upload", "/api/v1/datasets"):
        response = test_client.post(
            path, headers=auth(writer), json={"uvl_content": "x"}
        )

        assert response.status_code == 403
        assert response.get_json()["code"] == "token_restricted"


def test_a_token_is_limited_only_to_what_its_owner_has(
    test_client, limited, make_user, mint
):
    with test_client.application.app_context():
        grace = make_user("grace@example.com")
        with pytest.raises(ValueError, match="not one of your dataset"):
            mint(grace, [READ], resources={"dataset": [limited["first"]]})


def test_the_token_endpoint_takes_a_limit_and_says_it(test_client, token, upload):
    from splent_io.splent_feature_auth.repositories import UserRepository

    with test_client.application.app_context():
        UserRepository().create(
            email="cli@example.com", password="secret-123456", active=True
        )
    with test_client.application.app_context():
        from splent_io.splent_feature_auth.models import User

        cli = User.query.filter_by(email="cli@example.com").one()
        cli_token = _mint_for(cli)
    draft = upload(cli_token, "CLI's")

    response = test_client.post(
        "/api/v1/auth/tokens",
        json={
            "email": "cli@example.com",
            "password": "secret-123456",
            "scopes": [READ],
            "resources": {"dataset": [draft]},
        },
    )

    assert response.status_code == 201, response.get_json()
    assert response.get_json()["resources"] == {"dataset": [draft]}


def _mint_for(user):
    from splent_io.splent_feature_apikeys.services import ApiTokenService

    return ApiTokenService().mint(user, "upload", ["write_dataset"], 30)[1]


def test_the_token_form_offers_the_owners_lineages(test_client, token, upload):
    upload(token, "Offered")
    test_client.post(
        "/login", data={"email": "api@example.com", "password": "secret-123456"}
    )

    page = test_client.get("/developer/tokens/new")

    assert page.status_code == 200
    assert b"data-token-resources" in page.data
    assert b"Offered" in page.data
