"""Every write of API v1 reaches the audit trail with the token that made
it (AP-10). The trail is the framework's record_event; these tests keep
what it is handed instead of storing it, so they need no audit feature."""

import pytest
from splent_framework.audit import RECORDER_KEY, register_audit_recorder

from splent_io.splent_feature_dataset_api.tests.helpers import auth


@pytest.fixture
def trail(test_app, monkeypatch):
    events = []
    monkeypatch.setitem(test_app.extensions, RECORDER_KEY, None)
    register_audit_recorder(events.append, test_app)
    return events


def _api(events):
    return [e for e in events if e.action.startswith("api.")]


def test_an_upload_and_a_publication_are_recorded_with_their_token(
    test_client, trail, token, upload, provider
):
    from splent_io.splent_feature_apikeys.models import ApiToken

    draft = upload(token)
    test_client.post(f"/api/v1/datasets/{draft}/publish", headers=auth(token))

    uploaded, publish = _api(trail)
    with test_client.application.app_context():
        row = ApiToken.query.one()
        assert (uploaded.action, uploaded.target_type, uploaded.target_id) == (
            "api.upload",
            "dataset",
            str(draft),
        )
        assert publish.action == "api.publish"
        for event in (uploaded, publish):
            assert event.outcome == "success"
            assert event.data["api_token_id"] == row.id
            assert event.data["token_prefix"] == row.prefix
            assert event.data["via"] == "token"
            assert event.actor_id == row.user_id
            assert event.endpoint.startswith("dataset_api.")
            assert event.request_id
    assert publish.data["status"] == 200
    assert uploaded.data["status"] == 201


def test_a_refused_write_is_recorded_as_denied(
    test_client, trail, token, upload, make_user, mint
):
    draft = upload(token)
    with test_client.application.app_context():
        stranger = mint(make_user("grace@example.com"), ["write_dataset"])

    test_client.post(f"/api/v1/datasets/{draft}/publish", headers=auth(stranger))

    [_upload, refused] = _api(trail)
    assert refused.outcome == "denied"
    assert refused.data["status"] == 403
    assert refused.target_id == str(draft)


def test_a_call_nobody_is_behind_is_not_recorded(test_client, trail):
    test_client.post("/api/v1/datasets/1/publish")
    test_client.post("/api/v1/datasets/1/publish", headers=auth("splent_not_issued"))

    assert _api(trail) == []


def test_reads_are_not_recorded(test_client, trail, published):
    trail.clear()

    test_client.get(f"/api/v1/datasets/{published[0]}")

    assert _api(trail) == []


def test_a_transfer_names_its_dataset(
    test_client, trail, token, upload, make_user, transfers
):
    draft = upload(token)
    with test_client.application.app_context():
        make_user("grace@example.com")

    test_client.post(
        f"/api/v1/datasets/{draft}/transfer",
        headers=auth(token),
        json={"email": "grace@example.com"},
    )

    offer = _api(trail)[-1]
    assert offer.action == "api.transfer_offer"
    assert (offer.target_type, offer.target_id) == ("dataset", str(draft))
