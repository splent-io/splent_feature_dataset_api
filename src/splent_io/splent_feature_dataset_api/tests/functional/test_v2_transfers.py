"""API v2's transfers (v2/transfers.py): an offer made with POST, listed by
both accounts, answered with PATCH and its status. Only in an app with
dataset_transfer (the transfers fixture), as v1's."""

import pytest

from splent_io.splent_feature_dataset_api.tests.helpers import auth

PROBLEM = "application/problem+json"


class FakeMail:
    def send(self, to, subject, body, reply_to=None, **options):
        return True


@pytest.fixture(autouse=True)
def quiet_mail(test_app, transfers, monkeypatch):
    from splent_framework.services.service_locator import register_service

    monkeypatch.setattr(
        test_app, "splent_services", dict(getattr(test_app, "splent_services", {}))
    )
    register_service(test_app, "MailService", FakeMail)


@pytest.fixture
def bob(test_client, make_user, mint):
    with test_client.application.app_context():
        user = make_user("bob@example.org")
        return user.id, mint(user, ["read_dataset", "write_dataset"])


def _public_id(test_client, dataset_id) -> str:
    from splent_io.splent_feature_dataset.models import DataSet

    with test_client.application.app_context():
        return DataSet.query.get(dataset_id).public_id


def _offer(test_client, token, public_id, **body):
    return test_client.post(
        "/api/v2/transfers", headers=auth(token), json={"dataset": public_id, **body}
    )


def test_an_offer_is_made_listed_and_accepted(test_client, token, upload, bob):
    bob_id, bob_token = bob
    public_id = _public_id(test_client, upload(token))

    offered = _offer(test_client, token, public_id, user_id=bob_id, message="Yours")

    assert offered.status_code == 201, offered.get_json()
    transfer = offered.get_json()
    assert offered.headers["Location"] == transfer["links"]["self"]
    assert transfer["status"] == "pending"
    assert transfer["direction"] == "outgoing"
    assert transfer["dataset"] == public_id
    incoming = test_client.get(
        "/api/v2/transfers?direction=incoming", headers=auth(bob_token)
    ).get_json()
    assert [t["id"] for t in incoming["data"]] == [transfer["id"]]
    assert incoming["data"][0]["direction"] == "incoming"

    accepted = test_client.patch(
        f"/api/v2/transfers/{transfer['id']}",
        headers=auth(bob_token),
        json={"status": "accepted"},
    )

    assert accepted.status_code == 200, accepted.get_json()
    assert accepted.get_json()["status"] == "accepted"
    mine = test_client.get("/api/v2/me/datasets", headers=auth(bob_token)).get_json()
    assert public_id in {d["id"] for d in mine["data"]}


def test_only_the_recipient_accepts_and_only_the_sender_cancels(
    test_client, token, upload, bob
):
    bob_id, bob_token = bob
    public_id = _public_id(test_client, upload(token))
    transfer = _offer(test_client, token, public_id, user_id=bob_id).get_json()
    url = f"/api/v2/transfers/{transfer['id']}"

    by_sender = test_client.patch(url, headers=auth(token), json={"status": "accepted"})
    by_recipient = test_client.patch(
        url, headers=auth(bob_token), json={"status": "cancelled"}
    )
    cancelled = test_client.patch(
        url, headers=auth(token), json={"status": "cancelled"}
    )
    late = test_client.patch(url, headers=auth(bob_token), json={"status": "declined"})

    assert by_sender.status_code == 403
    assert by_sender.get_json()["code"] == "not_recipient"
    assert by_recipient.status_code == 403
    assert cancelled.status_code == 200
    assert cancelled.get_json()["status"] == "cancelled"
    assert late.status_code == 409


def test_a_status_filter_that_does_not_fit_is_named(test_client, token):
    response = test_client.get("/api/v2/transfers?status=maybe", headers=auth(token))

    assert response.status_code == 400
    assert response.mimetype == PROBLEM
    assert "status" in response.get_json()["errors"]


def test_a_dataset_of_someone_else_cannot_be_offered(test_client, token, upload, bob):
    bob_id, bob_token = bob
    public_id = _public_id(test_client, upload(token))

    response = _offer(test_client, bob_token, public_id, user_id=bob_id)

    assert response.status_code == 422
    assert "dataset" in response.get_json()["errors"]


def test_a_transfer_is_not_there_for_who_is_no_party(
    test_client, token, upload, bob, make_user, mint
):
    bob_id, _ = bob
    public_id = _public_id(test_client, upload(token))
    transfer = _offer(test_client, token, public_id, user_id=bob_id).get_json()
    with test_client.application.app_context():
        eve = mint(make_user("eve@example.org"), ["read_dataset"])

    response = test_client.get(f"/api/v2/transfers/{transfer['id']}", headers=auth(eve))

    assert response.status_code == 404
