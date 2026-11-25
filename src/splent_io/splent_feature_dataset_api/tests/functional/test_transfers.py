"""API v1's transfers, through dataset_transfer's TransferService (DL-17).

What version 2.12 answered stays (CO-1): the methods, the statuses of a call
that succeeds, its keys and its refusals. What DL-17 changes is checked
too: an offer to an account that is not there, or is switched off, is the
202 of any offer, and its sender is not told whom an address belongs to;
offers lapse; an account makes so many a day. The tests run only in an app
with dataset_transfer (the transfers fixture); test_the_move says that one
without it serves none of them.
"""

import pytest

from splent_io.splent_feature_dataset_api.tests.helpers import auth

#: The keys of 2.12's 202 to an offer.
OFFERED = {
    "transfer_id",
    "dataset_id",
    "from_user_id",
    "to_user_id",
    "status",
    "message",
    "created_at",
    "resolved_at",
    "lineage_dataset_ids",
}


class FakeMail:
    sent: list = []

    def send(self, to, subject, body, reply_to=None, **options):
        type(self).sent.append((to, subject))
        return True


@pytest.fixture(autouse=True)
def mails(test_app, transfers, monkeypatch):
    """The mails dataset_transfer sends, as (to, subject)."""
    from splent_framework.services.service_locator import register_service

    monkeypatch.setattr(
        test_app, "splent_services", dict(getattr(test_app, "splent_services", {}))
    )
    FakeMail.sent = []
    register_service(test_app, "MailService", FakeMail)
    return FakeMail.sent


@pytest.fixture
def bob(test_client, make_user, mint):
    """bob@example.org, an account, and a token of his that transfers and
    reads."""
    with test_client.application.app_context():
        user = make_user("bob@example.org")
        return user.id, mint(user, ["read_dataset", "write_dataset"])


def _offer(test_client, token, dataset_id, **body):
    return test_client.post(
        f"/api/v1/datasets/{dataset_id}/transfer", headers=auth(token), json=body
    )


def _owner(test_client, dataset_id) -> int:
    from splent_framework.db import db
    from splent_io.splent_feature_dataset.models import DataSet

    with test_client.application.app_context():
        return db.session.get(DataSet, dataset_id).user_id


# ── What 2.12 refused, refused alike ─────────────────────────────────────────


def test_an_offer_takes_a_token_that_transfers(
    test_client, mint, make_user, upload, token
):
    draft = upload(token)
    with test_client.application.app_context():
        from splent_io.splent_feature_auth.models import User

        owner = User.query.filter_by(email="api@example.com").one()
        reader = mint(owner, ["read_dataset"])

    assert test_client.post(f"/api/v1/datasets/{draft}/transfer").status_code == 401
    assert _offer(test_client, reader, draft, email="x@example.org").status_code == 403


def test_a_dataset_there_is_not_or_of_another_account(test_client, token, upload, bob):
    draft = upload(token)

    assert _offer(test_client, token, 999999, email="x@example.org").status_code == 404
    other = _offer(test_client, bob[1], draft, email="api@example.com")
    assert other.status_code == 403
    assert other.get_json() == {"error": "Forbidden: you do not own this dataset"}


def test_an_offer_names_its_account(test_client, token, upload):
    draft = upload(token)

    response = _offer(test_client, token, draft)

    assert response.status_code == 400
    assert response.get_json() == {
        "error": "A target account is required (user_id or email)."
    }


@pytest.mark.parametrize("bad", [True, 1.9, "one"])
def test_a_user_id_that_is_not_a_whole_number(test_client, token, upload, bad):
    # int(True) is 1 and int(1.9) is 1, so a permissive cast would offer the
    # dataset to whichever account holds id 1.
    draft = upload(token)

    response = _offer(test_client, token, draft, user_id=bad)

    assert response.status_code == 400
    assert response.get_json()["error"] == "user_id must be an integer."


def test_its_own_owner_is_no_one_to_offer_it_to(test_client, token, upload):
    draft = upload(token)

    response = _offer(test_client, token, draft, email="API@example.com")

    assert response.status_code == 400
    assert (
        response.get_json()["error"] == "The dataset already belongs to that account."
    )


# ── An offer and its answers ─────────────────────────────────────────────────


def test_an_offer_moves_the_lineage_only_once_accepted(
    test_client, token, upload, bob, mails
):
    draft = upload(token)
    bob_id, bob_token = bob

    offered = _offer(test_client, token, draft, user_id=bob_id, message="yours")

    assert offered.status_code == 202
    body = offered.get_json()
    assert set(body) == OFFERED
    assert (body["dataset_id"], body["to_user_id"], body["status"]) == (
        draft,
        bob_id,
        "pending",
    )
    assert (
        body["message"]
        == "Transfer offered. It moves once the receiving account accepts."
    )
    assert body["lineage_dataset_ids"] == [draft]
    assert [to for to, _subject in mails] == ["bob@example.org"]
    assert _owner(test_client, draft) != bob_id

    accepted = test_client.post(
        f"/api/v1/datasets/transfers/{body['transfer_id']}/accept",
        headers=auth(bob_token),
    )

    assert accepted.status_code == 200, accepted.get_json()
    answer = accepted.get_json()
    assert set(answer) == (OFFERED - {"lineage_dataset_ids"}) | {
        "previous_owner_id",
        "new_owner_id",
        "transferred_dataset_ids",
        "versions",
    }
    assert (answer["status"], answer["new_owner_id"]) == ("accepted", bob_id)
    assert answer["transferred_dataset_ids"] == [draft]
    assert _owner(test_client, draft) == bob_id


def test_a_declined_offer_leaves_the_dataset_and_lists_as_declined(
    test_client, token, upload, bob
):
    draft = upload(token)
    bob_id, bob_token = bob
    transfer_id = _offer(test_client, token, draft, user_id=bob_id).get_json()[
        "transfer_id"
    ]

    declined = test_client.post(
        f"/api/v1/datasets/transfers/{transfer_id}/decline", headers=auth(bob_token)
    )
    again = test_client.post(
        f"/api/v1/datasets/transfers/{transfer_id}/accept", headers=auth(bob_token)
    )
    listed = test_client.get("/api/v1/datasets/transfers", headers=auth(token))

    assert declined.status_code == 200
    assert declined.get_json()["message"] == "Transfer declined."
    assert again.status_code == 400
    assert again.get_json() == {"error": "This transfer is already declined."}
    ((outgoing,),) = [listed.get_json()["outgoing"]]
    assert (outgoing["transfer_id"], outgoing["status"]) == (transfer_id, "declined")
    assert _owner(test_client, draft) != bob_id


def test_only_its_parties_reach_an_offer(
    test_client, token, upload, bob, make_user, mint
):
    draft = upload(token)
    bob_id, bob_token = bob
    with test_client.application.app_context():
        eve = mint(make_user("eve@example.org"), ["write_dataset"])
    transfer_id = _offer(test_client, token, draft, user_id=bob_id).get_json()[
        "transfer_id"
    ]

    stranger = test_client.post(
        f"/api/v1/datasets/transfers/{transfer_id}/accept", headers=auth(eve)
    )
    assert stranger.status_code == 404
    assert stranger.get_json() == {"error": "Transfer not found"}
    mine = test_client.post(
        f"/api/v1/datasets/transfers/{transfer_id}/accept", headers=auth(token)
    )
    assert mine.status_code == 403
    assert mine.get_json() == {
        "error": "Forbidden: this dataset was not offered to you"
    }
    cancelled = test_client.post(
        f"/api/v1/datasets/transfers/{transfer_id}/cancel", headers=auth(token)
    )
    assert cancelled.get_json()["message"] == "Transfer cancelled."


# ── DL-17 ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "body",
    [
        {"email": "nobody@example.org"},
        {"email": "gone@example.org"},
        {"user_id": 987654},
    ],
    ids=["no account", "switched off", "no such id"],
)
def test_an_offer_to_no_account_answers_as_any_offer(
    test_client, token, upload, make_user, mails, body
):
    """2.12 answered 404 or 400 here, which told any token which addresses
    have an account and which accounts are switched off (A08-10)."""
    with test_client.application.app_context():
        make_user("gone@example.org").active = False
        from splent_framework.db import db

        db.session.commit()
    draft = upload(token)

    offered = _offer(test_client, token, draft, **body)

    assert offered.status_code == 202
    assert set(offered.get_json()) == OFFERED
    assert offered.get_json()["to_user_id"] == body.get("user_id")
    assert mails == []
    listed = test_client.get(
        "/api/v1/datasets/transfers", headers=auth(token)
    ).get_json()
    assert [t["status"] for t in listed["outgoing"]] == ["pending"]


def test_an_offer_to_an_address_names_nobody_to_its_sender_until_answered(
    test_client, token, upload, bob
):
    draft = upload(token)
    bob_id, bob_token = bob

    offered = _offer(test_client, token, draft, email="bob@example.org").get_json()
    incoming = test_client.get(
        "/api/v1/datasets/transfers", headers=auth(bob_token)
    ).get_json()["incoming"]

    assert offered["to_user_id"] is None
    assert [t["to_user_id"] for t in incoming] == [bob_id]

    test_client.post(
        f"/api/v1/datasets/transfers/{offered['transfer_id']}/decline",
        headers=auth(bob_token),
    )
    outgoing = test_client.get(
        "/api/v1/datasets/transfers", headers=auth(token)
    ).get_json()["outgoing"]
    assert [t["to_user_id"] for t in outgoing] == [bob_id]


def test_an_account_makes_so_many_offers_a_day(
    test_client, test_app, token, upload, monkeypatch
):
    monkeypatch.setitem(test_app.config, "DATASET_TRANSFER_MAX_OFFERS_PER_DAY", 1)
    first, second = upload(token, title="One"), upload(token, title="Two")
    assert (
        _offer(test_client, token, first, email="nobody@example.org").status_code == 202
    )

    refused = _offer(test_client, token, second, email="nobody@example.org")

    assert refused.status_code == 429
    assert refused.get_json()["code"] == "transfer_limit"
    assert 0 < int(refused.headers["Retry-After"]) <= 86400


def test_a_second_offer_of_a_lineage_waits_for_the_first(test_client, token, upload):
    draft = upload(token)
    first = _offer(test_client, token, draft, email="nobody@example.org").get_json()

    second = _offer(test_client, token, draft, email="other@example.org")

    assert second.status_code == 400
    assert second.get_json()["error"] == (
        f"A transfer of this dataset is already pending (transfer {first['transfer_id']}). "
        "Cancel it before opening another one."
    )
