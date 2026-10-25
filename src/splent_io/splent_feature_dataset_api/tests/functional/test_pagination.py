"""The lists of API v1 page one way (AP-3): page and per_page checked, v1's
keys kept, and the links to the pages around."""

import pytest

from splent_io.splent_feature_dataset_api.tests.helpers import auth


@pytest.fixture
def seven_drafts(token, upload):
    return [upload(token, f"Draft {n}") for n in range(7)]


def test_a_page_keeps_v1s_keys_and_links_the_next(test_client, token, seven_drafts):
    body = test_client.get("/api/v1/me/datasets", headers=auth(token)).get_json()

    assert (body["page"], body["per_page"], body["total"], body["pages"]) == (
        1,
        5,
        7,
        2,
    )
    assert len(body["datasets"]) == 5
    assert body["prev"] is None
    assert body["next"].endswith("/api/v1/me/datasets?page=2")

    second = test_client.get(body["next"], headers=auth(token)).get_json()
    assert len(second["datasets"]) == 2
    assert second["next"] is None
    assert second["prev"].endswith("page=1")


def test_the_order_is_stable(test_client, token, seven_drafts):
    pages = [
        test_client.get(f"/api/v1/datasets?page={n}", headers=auth(token)).get_json()
        for n in (1, 2)
    ]

    ids = [d["id"] for page in pages for d in page["datasets"]]
    assert ids == sorted(seven_drafts)


def test_per_page_is_the_callers_up_to_a_hundred(test_client, token, seven_drafts):
    body = test_client.get(
        "/api/v1/me/datasets?per_page=7", headers=auth(token)
    ).get_json()

    assert len(body["datasets"]) == 7
    assert body["pages"] == 1


@pytest.mark.parametrize(
    "query, field",
    [
        ("page=0", "page"),
        ("page=abc", "page"),
        ("per_page=101", "per_page"),
        ("per_page=0", "per_page"),
    ],
)
def test_a_page_out_of_range_is_refused(test_client, token, query, field):
    response = test_client.get(f"/api/v1/datasets?{query}", headers=auth(token))

    assert response.status_code == 400
    body = response.get_json()
    assert body["code"] == "invalid_page"
    assert list(body["fields"]) == [field]


def test_the_files_page_the_same_way(test_client, published):
    body = test_client.get(
        f"/api/v1/datasets/{published[0]}/files?per_page=1"
    ).get_json()

    assert (body["page"], body["per_page"], body["total"]) == (1, 1, 1)
    assert body["next"] is None


def test_the_transfers_page_only_when_asked(test_client, token, transfers):
    whole = test_client.get(
        "/api/v1/datasets/transfers", headers=auth(token)
    ).get_json()
    paged = test_client.get(
        "/api/v1/datasets/transfers?page=1", headers=auth(token)
    ).get_json()

    assert set(whole) == {"incoming", "outgoing"}
    assert {"incoming", "outgoing", "page", "per_page", "total", "pages"} <= set(paged)
