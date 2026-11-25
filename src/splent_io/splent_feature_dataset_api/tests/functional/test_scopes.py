"""The scopes of API v1 (AP-4): one per kind of call, and the two 2.12
names standing for them, so its keys and the marketplace's keep working."""

import pytest
from flask_babel import force_locale

from splent_io.splent_feature_apikeys.scopes import (
    default_scopes,
    offered_scopes,
    registered_scopes,
    scope_label,
    scope_writes,
)
from splent_io.splent_feature_dataset_api.scopes import (
    DELETE,
    PUBLISH,
    READ,
    TRANSFER,
    WRITE,
)
from splent_io.splent_feature_dataset_api.tests.helpers import (
    auth,
    serves_transfers,
    uvl_file,
)

FINE = [READ, WRITE, PUBLISH, TRANSFER, DELETE]


@pytest.fixture
def fine(test_app):
    """FINE, without datasets:transfer in an app without dataset_transfer,
    which registers it alone."""
    return [s for s in FINE if s != TRANSFER or serves_transfers(test_app)]


def test_the_fine_scopes_and_the_aliases_are_registered(test_app, fine):
    registered = set(registered_scopes())

    assert set(fine) | {"read_dataset", "write_dataset"} <= registered
    assert (TRANSFER in registered) is serves_transfers(test_app)


def test_only_reading_is_a_default(test_app, fine):
    with test_app.app_context():
        assert READ in default_scopes()
        assert not {WRITE, PUBLISH, TRANSFER, DELETE} & set(default_scopes())
        assert [s for s in fine if scope_writes(s)] == fine[1:]


def test_the_aliases_are_never_offered_on_their_own(test_app, fine):
    with test_app.app_context():
        offered = offered_scopes()

    assert set(fine) <= set(offered)
    assert not {"read_dataset", "write_dataset"} & set(offered)


def test_a_product_that_names_the_old_scopes_offers_the_new_ones(
    test_app, monkeypatch, fine
):
    """A product's 2.12 settings, untouched: APIKEYS_SCOPES names read_dataset and
    write_dataset, and APIKEYS_DEFAULT_SCOPES read_dataset."""
    monkeypatch.setitem(
        test_app.config, "APIKEYS_SCOPES", ["read_dataset", "write_dataset"]
    )
    monkeypatch.setitem(test_app.config, "APIKEYS_DEFAULT_SCOPES", ["read_dataset"])

    with test_app.app_context():
        assert [s for s in offered_scopes() if s in FINE] == fine
        assert default_scopes() == [READ]


def test_asking_for_write_dataset_grants_what_it_stands_for(
    test_client, make_user, mint, fine
):
    """What it stands for that the product registers: datasets:transfer
    only with dataset_transfer."""
    from splent_io.splent_feature_apikeys.models import ApiToken

    with test_client.application.app_context():
        mint(make_user(), ["write_dataset"])
        row = ApiToken.query.one()

        assert row.scope_list == fine[1:]


def test_the_labels_are_translated(test_app):
    with test_app.test_request_context(), force_locale("es"):
        assert str(scope_label(PUBLISH)) != (
            "Publish datasets and their new versions, minting their identifiers"
        )
        assert str(scope_label(READ)) == "Leer los datasets, sus versiones y ficheros"


@pytest.fixture
def key_of_212(test_client, make_user):
    """A key carried over from version 2.12, as the migrator writes it: its
    scopes as 2.12 named them, never cleaned."""
    from splent_io.splent_feature_apikeys.services import ApiTokenService

    def _import(scopes, email="old@example.com"):
        with test_client.application.app_context():
            user = make_user(email)
            key = "a" * 64
            ApiTokenService().import_token(
                user.id, key, name="legacy key", scopes=scopes
            )
            return key

    return _import


def test_a_key_of_212_with_write_dataset_keeps_publishing(
    test_client, key_of_212, provider
):
    key = key_of_212(["read_dataset", "write_dataset"])

    draft = test_client.post(
        "/api/v1/datasets/upload",
        headers=auth(key),
        data={
            "title": "Old key",
            "authors": '[{"name": "Lovelace, Ada"}]',
            "uvl_file": uvl_file(),
        },
        content_type="multipart/form-data",
    )
    assert draft.status_code == 201, draft.get_json()
    published = test_client.post(
        f"/api/v1/datasets/{draft.get_json()['dataset_id']}/publish", headers=auth(key)
    )

    assert published.status_code == 200
    assert published.get_json()["doi"]


def test_a_key_of_212_that_reads_cannot_write(test_client, key_of_212):
    key = key_of_212(["read_dataset"])

    response = test_client.post(
        "/api/v1/datasets/upload", headers=auth(key), json={"uvl_content": "features"}
    )

    assert response.status_code == 403
    assert response.get_json()["code"] == "insufficient_scope"
    assert test_client.get("/api/v1/me/datasets", headers=auth(key)).status_code == 200


@pytest.mark.parametrize(
    "scopes, path, method, allowed",
    [
        ([PUBLISH], "/api/v1/datasets/upload", "post", False),
        ([WRITE], "/api/v1/datasets/{id}/publish", "post", False),
        ([WRITE], "/api/v1/datasets/{id}", "delete", False),
        ([DELETE], "/api/v1/datasets/{id}", "delete", True),
        ([WRITE], "/api/v1/datasets/{id}/transfer", "post", False),
        ([READ], "/api/v1/datasets/transfers", "get", True),
    ],
)
def test_each_call_asks_for_its_own_scope(
    test_client, make_user, mint, token, upload, scopes, path, method, allowed
):
    from splent_io.splent_feature_auth.models import User

    if "transfer" in path and not serves_transfers(test_client.application):
        pytest.skip("the app has no dataset_transfer, so it serves no transfer")
    draft = upload(token)
    with test_client.application.app_context():
        owner = User.query.filter_by(email="api@example.com").one()
        narrow = mint(owner, scopes)

    response = getattr(test_client, method)(
        path.format(id=draft), headers=auth(narrow), json={}
    )

    if allowed:
        assert response.status_code < 400, response.get_json()
    else:
        assert response.status_code == 403
        assert response.get_json()["code"] == "insufficient_scope"
