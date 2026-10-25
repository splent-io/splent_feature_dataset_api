"""API v1's publish and new-version (PB-2, D5 (a), PB-4), as dataset_api
serves them: what they answer while the record is minted, when it is, and
when it is not; the Idempotency-Key of v1; and the calls of the
marketplace's client, uvlhub.py, against them, byte for byte what they were
when dataset served them (CO-1).

D5 (a): v1 answers 200 only with the identifier minted, after waiting at
most DATASET_PUBLISH_WAIT seconds; 202 only to Prefer: respond-async; past
the wait a 503, never a 4xx, which a client reads as "nothing was minted,
send it again". The provider is the test's (providers.FakeProvider).
"""

import io
import json

import pytest

from splent_io.splent_feature_dataset.publication import (
    ProviderAuthError,
    ProviderRateLimited,
    ProviderUnavailable,
    ProviderValidationError,
)
from splent_io.splent_feature_dataset_api.tests.helpers import MODEL, auth


def _auth(token, **headers):
    return auth(token, **headers)


def _draft(test_client, token, title="API model") -> int:
    # The account has no profile to credit, so the upload names its author:
    # a dataset that is not anonymous is published with one at least. The
    # model goes as content, which a hub takes with the UVL layer or without.
    response = test_client.post(
        "/api/v1/datasets/upload",
        headers=_auth(token),
        json={
            "title": title,
            "filename": "model.uvl",
            "content": MODEL,
            "authors": [{"name": "Lovelace, Ada"}],
        },
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()["dataset_id"]


def _publish(test_client, token, dataset_id, **headers):
    return test_client.post(
        f"/api/v1/datasets/{dataset_id}/publish", headers=_auth(token, **headers)
    )


class _NotRun:
    """A run that has not ended: the publication stays under way."""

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


# ── What publish answers ─────────────────────────────────────────────────────


def test_publish_answers_200_with_the_doi_and_the_keys_v1_always_had(
    test_client, token, provider
):
    dataset_id = _draft(test_client, token)

    response = _publish(test_client, token, dataset_id)

    assert response.status_code == 200
    body = response.get_json()
    [record_id] = provider.records
    doi = provider.pid_of(record_id)
    # v1's keys, first: the marketplace reads doi, dataset_id and files.
    assert body["dataset_id"] == dataset_id
    assert body["doi"] == doi
    assert body["concept_doi"] == f"10.5072/fake.concept.{record_id}"
    assert body["deposition_id"] == int(record_id)
    assert body["files"][0]["raw_url"].endswith(f"/doi/{doi}/files/raw/model.uvl/")
    # Added in dataset 0.7.0.
    assert (body["pid"], body["pid_scheme"], body["provider"]) == (doi, "doi", "fake")
    assert body["landing_url"].endswith(f"/doi/{doi}/")


def test_a_second_publish_is_refused_as_v1_always_did(test_client, token, provider):
    dataset_id = _draft(test_client, token)
    _publish(test_client, token, dataset_id)

    response = _publish(test_client, token, dataset_id)

    assert response.status_code == 400
    assert provider.names().count("create") == 1


def test_prefer_respond_async_is_answered_202_at_once(
    test_client, token, provider, stalled
):
    dataset_id = _draft(test_client, token)

    response = _publish(test_client, token, dataset_id, Prefer="respond-async")

    assert response.status_code == 202
    body = response.get_json()
    assert body["status"] == "publishing"
    assert body["status_url"].endswith(f"/api/v1/datasets/{dataset_id}")
    assert response.headers["Location"] == body["status_url"]
    assert response.headers["Preference-Applied"] == "respond-async"
    # And the status URL says so.
    detail = test_client.get(f"/api/v1/datasets/{dataset_id}", headers=_auth(token))
    assert detail.get_json()["status"] == "publishing"


def test_without_prefer_a_202_is_never_answered_past_the_wait(
    test_client, token, provider, stalled, monkeypatch
):
    """The marketplace's client reads 200 and 201 as done and anything else
    under 500 as "nothing minted": past the wait the answer is a 503."""
    monkeypatch.setitem(test_client.application.config, "DATASET_PUBLISH_WAIT", 0)
    dataset_id = _draft(test_client, token)

    response = _publish(test_client, token, dataset_id)

    assert response.status_code == 503
    assert response.get_json()["code"] == "publication_pending"
    assert response.headers["Retry-After"] == "30"


def test_a_publish_of_a_dataset_under_way_is_a_409(
    test_client, token, provider, stalled
):
    dataset_id = _draft(test_client, token)
    _publish(test_client, token, dataset_id, Prefer="respond-async")

    response = _publish(test_client, token, dataset_id)

    assert response.status_code == 409
    assert response.get_json()["code"] == "publication_in_progress"
    assert response.headers["Retry-After"]


@pytest.mark.parametrize(
    "step, error, status, minted",
    [
        ("create", ProviderValidationError("title: required"), 422, False),
        ("create", ProviderAuthError("token revoked"), 502, False),
        ("upload", ProviderUnavailable("down"), 503, False),
        ("create", ProviderRateLimited("slow down", retry_after=20), 503, False),
        # The publish step that does not answer: it may have minted.
        ("publish", ProviderUnavailable("connection reset"), 503, None),
    ],
)
def test_what_the_provider_refuses_is_answered_as_pb4_says(
    test_client, token, provider, step, error, status, minted
):
    dataset_id = _draft(test_client, token)
    provider.fail[step] = error

    response = _publish(test_client, token, dataset_id)

    assert response.status_code == status
    body = response.get_json()
    assert body["error"] == error.user_message
    assert body["code"] == error.code
    assert body["minted"] is minted
    if error.retry_after:
        assert response.headers["Retry-After"] == str(error.retry_after)


def test_too_many_publications_under_way_is_a_429(
    test_client, token, provider, stalled, monkeypatch
):
    monkeypatch.setitem(
        test_client.application.config, "DATASET_PUBLISH_MAX_IN_FLIGHT", 1
    )
    first, second = _draft(test_client, token), _draft(test_client, token, "Two")
    _publish(test_client, token, first, Prefer="respond-async")

    response = _publish(test_client, token, second)

    assert response.status_code == 429
    assert response.get_json()["code"] == "publication_throttled"
    assert response.headers["Retry-After"]


# ── Idempotency-Key ──────────────────────────────────────────────────────────


def test_the_same_key_gets_the_first_answer_and_mints_nothing_more(
    test_client, token, provider
):
    dataset_id = _draft(test_client, token)

    first = _publish(test_client, token, dataset_id, **{"Idempotency-Key": "pub-1"})
    again = _publish(test_client, token, dataset_id, **{"Idempotency-Key": "pub-1"})

    assert first.status_code == again.status_code == 200
    assert again.get_json() == first.get_json()
    assert again.headers["Idempotent-Replayed"] == "true"
    assert "Idempotent-Replayed" not in first.headers
    assert provider.names().count("publish") == 1


def test_the_same_key_with_another_call_is_refused(test_client, token, provider):
    one, other = _draft(test_client, token), _draft(test_client, token, "Other")
    _publish(test_client, token, one, **{"Idempotency-Key": "pub-2"})

    response = _publish(test_client, token, other, **{"Idempotency-Key": "pub-2"})

    assert response.status_code == 422
    assert response.get_json()["code"] == "idempotency_key_reused"
    assert provider.names().count("create") == 1


def test_a_key_still_running_is_a_409(test_client, token, provider):
    from splent_framework.db import db
    from splent_io.splent_feature_auth.models import User

    from splent_io.splent_feature_dataset.idempotency import IN_PROGRESS, _now
    from splent_io.splent_feature_dataset.models import IdempotencyKey

    dataset_id = _draft(test_client, token)
    with test_client.application.test_request_context(
        f"/api/v1/datasets/{dataset_id}/publish", method="POST"
    ):
        from splent_io.splent_feature_dataset.idempotency import fingerprint

        print_ = fingerprint()
        user = User.query.filter_by(email="api@example.com").one()
        db.session.add(
            IdempotencyKey(
                user_id=user.id,
                key="pub-3",
                fingerprint=print_,
                status=IN_PROGRESS,
                created_at=_now(),
            )
        )
        db.session.commit()

    response = _publish(test_client, token, dataset_id, **{"Idempotency-Key": "pub-3"})

    assert response.status_code == 409
    assert response.get_json()["code"] == "idempotency_key_in_progress"
    assert provider.calls == []


def test_a_key_whose_publication_was_pending_answers_how_it_ended(
    test_client, token, provider, monkeypatch
):
    """A 503 publication_pending keeps nothing: the same key sent once the
    publication ended answers with its DOI, and mints nothing more."""
    import splent_io.splent_feature_dataset.publishing as publishing

    runs = []
    real_enqueue = publishing.enqueue
    monkeypatch.setitem(test_client.application.config, "DATASET_PUBLISH_WAIT", 0)

    def _later(task, kwargs, **options):
        runs.append(kwargs)
        return _NotRun()

    monkeypatch.setattr(publishing, "enqueue", _later)
    monkeypatch.setattr(publishing, "get_run", lambda run_id: _NotRun())
    dataset_id = _draft(test_client, token)

    pending = _publish(test_client, token, dataset_id, **{"Idempotency-Key": "pub-4"})
    assert pending.status_code == 503
    # The run happens afterwards, as in the background.
    with test_client.application.app_context():
        publishing.PublishDataset().run(runs[0]["dataset_id"])
    monkeypatch.setattr(publishing, "enqueue", real_enqueue)

    response = _publish(test_client, token, dataset_id, **{"Idempotency-Key": "pub-4"})

    assert response.status_code == 200
    [record_id] = provider.records
    assert response.get_json()["doi"] == provider.pid_of(record_id)
    assert provider.names().count("publish") == 1


def test_the_upload_with_a_key_makes_one_draft(test_client, token, provider):
    from splent_io.splent_feature_dataset.models import DataSet

    payload = {"title": "Once", "filename": "model.uvl", "content": MODEL}
    headers = _auth(token, **{"Idempotency-Key": "up-1"})

    first = test_client.post("/api/v1/datasets/upload", headers=headers, json=payload)
    again = test_client.post("/api/v1/datasets/upload", headers=headers, json=payload)

    assert first.status_code == again.status_code == 201
    assert again.get_json()["dataset_id"] == first.get_json()["dataset_id"]
    with test_client.application.app_context():
        titled = DataSet.query.all()
        assert [d.ds_meta_data.title for d in titled].count("Once") == 1


@pytest.mark.parametrize("key", ["", " ", "x" * 256, "tab\there"])
def test_a_key_that_is_no_key_is_refused(test_client, token, provider, key):
    dataset_id = _draft(test_client, token)

    response = _publish(test_client, token, dataset_id, **{"Idempotency-Key": key})

    assert response.status_code == 400
    assert response.get_json()["code"] == "idempotency_key_invalid"


# ── The marketplace's client (uvlhub.py) ─────────────────────────────────────
#
# A faithful reproduction of splent_feature_spl_registry/uvlhub.py, as
# dataset's tests keep it: the same calls (upload with uvl_file and authors
# as JSON in a form, publish, new-version with a file, lookup by DOI,
# versions), the same X-API-Key, and the same reading of the answers
# (_check_response): 200 and 201 are done; a 5xx of a call that mints is
# undetermined (it looks for the DOI later, and never sends it again);
# anything else is a refusal, nothing minted, safe to send again. The frozen
# rows of /api/v1/datasets* in uvlhub_splent's frozen_urls.toml are the same
# calls, and the marketplace's key carries write_dataset, uvlhub 2.12's.


class Rejected(Exception):
    pass


class Unavailable(Exception):
    pass


def _check(response, irreversible=False) -> dict:
    if irreversible and response.status_code >= 500:
        raise Unavailable(response.status_code)
    if response.status_code not in (200, 201):
        raise Rejected(response.status_code)
    data = response.get_json(silent=True)
    if not isinstance(data, dict):
        raise Unavailable("not JSON")
    return data


class MarketplaceClient:
    def __init__(self, client, key):
        self.client = client
        self.headers = {"X-API-Key": key}

    def upload(self, uvl_bytes, filename, title, description, authors):
        return _check(
            self.client.post(
                "/api/v1/datasets/upload",
                headers=self.headers,
                data={
                    "title": title,
                    "description": description,
                    "authors": json.dumps(authors),
                    "uvl_file": (io.BytesIO(uvl_bytes), filename),
                },
                content_type="multipart/form-data",
            )
        )

    def publish(self, dataset_id):
        return _check(
            self.client.post(
                f"/api/v1/datasets/{dataset_id}/publish", headers=self.headers
            ),
            irreversible=True,
        )

    def new_version(self, dataset_id, uvl_bytes, filename):
        return _check(
            self.client.post(
                f"/api/v1/datasets/{dataset_id}/new-version",
                headers=self.headers,
                data={"file": (io.BytesIO(uvl_bytes), filename)},
                content_type="multipart/form-data",
            ),
            irreversible=True,
        )

    def lookup_doi(self, doi):
        return _check(
            self.client.get(f"/api/v1/datasets/doi/{doi}", headers=self.headers)
        )

    def versions(self, dataset_id):
        return _check(
            self.client.get(
                f"/api/v1/datasets/{dataset_id}/versions", headers=self.headers
            )
        )


ADA = {"name": "Lovelace, Ada"}


@pytest.fixture
def marketplace(test_client, token, monkeypatch):
    # uvlhub names X-API-Key in APIKEYS_HEADER_ALIASES; the marketplace sends it.
    monkeypatch.setitem(
        test_client.application.config, "APIKEYS_HEADER_ALIASES", ["X-API-Key"]
    )
    return MarketplaceClient(test_client, token)


def test_the_marketplace_publishes_a_model_and_its_next_version(marketplace, provider):
    author = {"name": "Lovelace, Ada", "affiliation": "Analytical Engine"}

    draft = marketplace.upload(
        MODEL.encode(), "model.uvl", "A line", "Its model", [author]
    )
    published = marketplace.publish(draft["dataset_id"])
    doi = published["doi"]
    assert doi and published["files"][0]["name"] == "model.uvl"
    assert published["files"][0]["raw_url"].endswith(f"/doi/{doi}/files/raw/model.uvl/")
    # The record credits the developer, not the marketplace's account.
    deposit = provider.calls[0][1]
    assert [creator.name for creator in deposit.creators] == ["Lovelace, Ada"]

    found = marketplace.lookup_doi(doi)
    assert found["dataset_id"] == draft["dataset_id"]

    second = marketplace.new_version(
        draft["dataset_id"],
        (MODEL + "constraints\n    Leaf => Root\n").encode(),
        "model.uvl",
    )
    assert second["doi"] and second["doi"] != doi
    assert second["version"] == 2
    lineage = marketplace.versions(draft["dataset_id"])
    assert [entry["doi"] for entry in lineage["versions"]] == [doi, second["doi"]]
    assert lineage["latest"]["doi"] == second["doi"]


def test_the_marketplace_never_reads_a_publication_under_way_as_nothing_minted(
    marketplace, provider, stalled, monkeypatch, test_client
):
    monkeypatch.setitem(test_client.application.config, "DATASET_PUBLISH_WAIT", 0)
    draft = marketplace.upload(MODEL.encode(), "model.uvl", "A line", "d", [ADA])

    with pytest.raises(Unavailable):
        marketplace.publish(draft["dataset_id"])


def test_the_marketplace_never_reads_a_publish_that_may_have_minted_as_a_refusal(
    marketplace, provider
):
    draft = marketplace.upload(MODEL.encode(), "model.uvl", "A line", "d", [ADA])
    provider.fail["publish"] = ProviderUnavailable("connection reset")

    with pytest.raises(Unavailable):
        marketplace.publish(draft["dataset_id"])


def test_what_was_refused_before_anything_was_minted_is_a_refusal(
    marketplace, provider
):
    draft = marketplace.upload(MODEL.encode(), "model.uvl", "A line", "d", [ADA])
    provider.fail["create"] = ProviderValidationError("title: required")

    with pytest.raises(Rejected):
        marketplace.publish(draft["dataset_id"])


def test_a_dataset_that_names_nobody_is_not_published_as_anonymous(
    marketplace, provider
):
    """It went out as "Anonymous" when nobody chose that (A11-08): now it is
    refused before the provider is called, and stays a draft."""
    draft = marketplace.upload(MODEL.encode(), "model.uvl", "A line", "d", [])

    with pytest.raises(Rejected) as refused:
        marketplace.publish(draft["dataset_id"])

    assert refused.value.args == (400,)
    assert provider.calls == []
