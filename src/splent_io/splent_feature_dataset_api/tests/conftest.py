import pytest

from splent_framework.fixtures.fixtures import *  # noqa: F401,F403

from splent_io.splent_feature_dataset_api.tests.helpers import (
    MODEL,
    PASSWORD,
    auth,
    serves_transfers,
)


@pytest.fixture(autouse=True)
def _a_store_of_its_own(tmp_path, monkeypatch, test_app):
    """Every test keeps its files under tmp_path, whatever the product's
    store is (dataset's tests explain why)."""
    monkeypatch.setenv("WORKING_DIR", str(tmp_path))
    monkeypatch.setenv("PROTECTED_UPLOADS_DIR", str(tmp_path / "protected"))
    monkeypatch.setenv("UPLOADS_DIR", str(tmp_path / "uploads"))
    monkeypatch.setitem(
        test_app.config, "HUBFILE_STORAGE_ROOT", str(tmp_path / "protected" / "hubfile")
    )


@pytest.fixture(autouse=True)
def _an_open_hub_that_takes_the_files(test_app, monkeypatch):
    """A hub whose policy is open and not paused, that takes a file of any
    kind (hubfile's generic type), offers every scope, reads the token from
    Authorization alone and asks orcid.org nothing: whatever the product
    says, these tests are about the API. The tests of a setting change it."""
    config = test_app.config
    monkeypatch.setitem(config, "DATASET_PUBLISH_POLICY", "open")
    monkeypatch.setitem(config, "DATASET_PUBLISH_PAUSED", False)
    monkeypatch.setitem(config, "DATASET_ORCID_CHECK_URL", "")
    monkeypatch.setitem(config, "APIKEYS_REQUIRED_IDENTITY", "")
    monkeypatch.setitem(config, "HUBFILE_FILE_EXTENSIONS", ["*"])
    monkeypatch.setitem(config, "APIKEYS_SCOPES", [])
    monkeypatch.setitem(config, "APIKEYS_DEFAULT_SCOPES", [])
    monkeypatch.setitem(config, "APIKEYS_HEADER_ALIASES", [])
    monkeypatch.setitem(config, "APIKEYS_PUBLIC_READS_PER_MINUTE", 60)


@pytest.fixture(autouse=True)
def _a_fresh_public_budget():
    """What the public throttle counted in the process (its fallback while
    auth's table is missing) outlives the database."""
    from splent_io.splent_feature_apikeys.throttle import public_throttle

    public_throttle.reset()
    yield
    public_throttle.reset()


@pytest.fixture
def make_user(test_client):
    """Create an active user (call inside an app context)."""
    from splent_io.splent_feature_auth.repositories import UserRepository

    def _make(email="ada@example.com"):
        return UserRepository().create(email=email, password=PASSWORD, active=True)

    return _make


@pytest.fixture
def mint(test_client):
    """A token of ``user`` with ``scopes``, limited to ``resources`` when
    given, as its plaintext (call inside an app context)."""
    from splent_io.splent_feature_apikeys.services import ApiTokenService

    def _mint(user, scopes, resources=None):
        _row, raw = ApiTokenService().mint(
            user, "test", scopes, 30, resources=resources
        )
        return raw

    return _mint


@pytest.fixture
def token(test_client, make_user, mint):
    """A token of a new account, api@example.com, that may do everything,
    under uvlhub 2.12's names."""
    with test_client.application.app_context():
        return mint(make_user("api@example.com"), ["read_dataset", "write_dataset"])


@pytest.fixture
def upload(test_client):
    """Upload a draft with ``token``; answers its id. The model goes as
    ``content``, which a hub takes with the UVL layer (as uvl_content) and
    without it (as the text of model.uvl)."""

    def _upload(token, title="API model", content=MODEL, authors=None):
        response = test_client.post(
            "/api/v1/datasets/upload",
            headers=auth(token),
            json={
                "title": title,
                "filename": "model.uvl",
                "content": content,
                "authors": authors
                if authors is not None
                else [{"name": "Lovelace, Ada"}],
            },
        )
        assert response.status_code == 201, response.get_json()
        return response.get_json()["dataset_id"]

    return _upload


@pytest.fixture
def provider(test_app, monkeypatch):
    """The test's publication provider (providers.FakeProvider), registered
    as "fake" and made the default; the app's providers are put back when
    the test ends."""
    from splent_io.splent_feature_dataset.publication import (
        EXTENSION,
        register_deposition_provider,
    )
    from splent_io.splent_feature_dataset_api.tests.providers import FakeProvider

    monkeypatch.setitem(
        test_app.extensions, EXTENSION, dict(test_app.extensions.get(EXTENSION, {}))
    )
    monkeypatch.setattr(
        test_app, "splent_services", dict(getattr(test_app, "splent_services", {}))
    )
    register_deposition_provider(test_app, FakeProvider)
    monkeypatch.setitem(test_app.config, "DATASET_PUBLICATION_PROVIDER", "fake")
    FakeProvider.reset()
    return FakeProvider


@pytest.fixture
def published(test_client, token, upload, provider):
    """A dataset of api@example.com, uploaded and published: its id and DOI."""
    dataset_id = upload(token)
    response = test_client.post(
        f"/api/v1/datasets/{dataset_id}/publish", headers=auth(token)
    )
    assert response.status_code == 200, response.get_json()
    return dataset_id, response.get_json()["doi"]


@pytest.fixture
def hubfile_model():
    """hubfile's Hubfile: the files of a dataset."""
    from splent_io.splent_feature_hubfile.models import Hubfile

    return Hubfile


@pytest.fixture
def transfers(test_app):
    """For a test of the transfers: skipped in an app without
    dataset_transfer (a product that does not install it), which serves
    none of them; test_the_move says so of that one."""
    if not serves_transfers(test_app):
        pytest.skip("the app has no dataset_transfer, so it serves no transfer")
