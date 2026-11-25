"""The description API v1 takes and answers (D21): the HTML a client of
version 2.12 sends, cleaned and kept as inherited HTML, and Markdown, the new
key description_markdown, which wins when both come. Answers keep
description as HTML, rendered and cleaned, and add the Markdown and its
format after the keys v1 had."""

import pytest

from splent_io.splent_feature_dataset_api.tests.helpers import MODEL, auth

UPLOAD_URL = "/api/v1/datasets/upload"


def _upload(test_client, token, **fields):
    response = test_client.post(
        UPLOAD_URL,
        headers=auth(token),
        json={
            "title": "Described",
            "filename": "model.uvl",
            "content": MODEL,
            "authors": [{"name": "Lovelace, Ada"}],
            **fields,
        },
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()["dataset_id"]


def _stored(test_client, dataset_id):
    from splent_io.splent_feature_dataset.models import DataSet

    with test_client.application.app_context():
        meta = DataSet.query.get(dataset_id).ds_meta_data
        return meta.description, meta.description_format


def test_the_html_of_a_212_client_is_cleaned_and_kept_as_html(test_client, token):
    dataset_id = _upload(
        test_client,
        token,
        description='<p>From <b>2.12</b></p><script>steal()</script><a href="javascript:x()">x</a>',
    )

    description, fmt = _stored(test_client, dataset_id)
    assert fmt == "html_legacy"
    assert description == '<p>From <b>2.12</b></p><a rel="nofollow ugc noopener">x</a>'


def test_markdown_comes_in_as_its_author_wrote_it_and_wins_over_html(
    test_client, token
):
    dataset_id = _upload(
        test_client,
        token,
        description="<p>For a hub of 2.12</p>",
        description_markdown="From **3.0**\n\n- one",
    )

    assert _stored(test_client, dataset_id) == ("From **3.0**\n\n- one", "markdown")


def test_a_description_that_is_no_string_is_refused(test_client, token):
    response = test_client.post(
        UPLOAD_URL,
        headers=auth(token),
        json={"title": "t", "content": MODEL, "description_markdown": ["no"]},
    )

    assert response.status_code == 400
    assert "description_markdown" in response.get_json()["fields"]


@pytest.mark.parametrize(
    "fields, html, markdown, fmt",
    [
        (
            {"description_markdown": "Some **models**"},
            "<p>Some <strong>models</strong></p>",
            "Some **models**",
            "markdown",
        ),
        (
            {"description": "<p>Some <b>models</b></p>"},
            "<p>Some <b>models</b></p>",
            None,
            "html_legacy",
        ),
    ],
)
def test_the_detail_answers_html_and_the_markdown_beside_it(
    test_client, token, fields, html, markdown, fmt
):
    dataset_id = _upload(test_client, token, **fields)

    body = test_client.get(f"/api/v1/datasets/{dataset_id}", headers=auth(token))

    assert body.status_code == 200, body.get_json()
    answer = body.get_json()
    assert answer["description"] == html
    assert answer["description_markdown"] == markdown
    assert answer["description_format"] == fmt
