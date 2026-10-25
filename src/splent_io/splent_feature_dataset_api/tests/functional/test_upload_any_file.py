"""The upload of a hub without the UVL layer (filehub, H11): any file the
hub takes, through hubfile's ingest, its bytes and its name as they came;
and the upload of a hub with it, a UVL model, as uvlhub's always was."""

import io

import pytest

from splent_io.splent_feature_dataset_api.tests.helpers import MODEL, auth

UPLOAD_URL = "/api/v1/datasets/upload"


@pytest.fixture
def without_uvl(monkeypatch):
    """A hub where nothing knows UVL, whatever the app loads."""
    from splent_io.splent_feature_dataset_api import routes

    monkeypatch.setattr(routes, "takes_uvl", lambda: False)


@pytest.fixture
def with_uvl(monkeypatch):
    """A hub with the UVL layer, whatever the app loads: the check of a model
    is uvl's, and passes when uvl is not there (uploads.check_uvl)."""
    from splent_io.splent_feature_dataset_api import routes

    monkeypatch.setattr(routes, "takes_uvl", lambda: True)


def test_any_file_comes_in_as_it_is(test_client, token, without_uvl):
    from splent_io.splent_feature_dataset.models import DataSet

    response = test_client.post(
        UPLOAD_URL,
        headers=auth(token),
        data={
            "file": (io.BytesIO(b"\x89PNG\x00\xff"), "readings.png"),
            "authors": '[{"name": "Lovelace, Ada"}]',
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    assert (body["files_created"], body["feature_models_created"]) == (1, 0)
    with test_client.application.app_context():
        dataset = DataSet.query.get(body["dataset_id"])
        assert dataset.ds_meta_data.title == "readings"
        [file] = dataset.files()
        assert (file.name, file.size) == ("readings.png", 6)


def test_the_text_of_a_file_comes_in_under_its_name(test_client, token, without_uvl):
    named = test_client.post(
        UPLOAD_URL,
        headers=auth(token),
        json={"content": "t,v\n1,2\n", "filename": "readings.csv", "authors": []},
    )
    unnamed = test_client.post(
        UPLOAD_URL, headers=auth(token), json={"content": "t,v\n1,2\n"}
    )
    nothing = test_client.post(UPLOAD_URL, headers=auth(token), json={"title": "t"})

    assert named.status_code == 201, named.get_json()
    assert named.get_json()["files_created"] == 1
    assert unnamed.status_code == 400 and nothing.status_code == 400


def test_a_uvl_model_is_for_a_hub_with_the_uvl_layer(test_client, token, without_uvl):
    response = test_client.post(
        UPLOAD_URL, headers=auth(token), json={"uvl_content": MODEL}
    )

    assert response.status_code == 400
    assert "takes no UVL model" in response.get_json()["error"]


def test_a_file_bigger_than_its_type_takes_is_a_413(
    test_client, token, without_uvl, monkeypatch
):
    monkeypatch.setitem(test_client.application.config, "HUBFILE_FILE_MAX_SIZE", 4)

    response = test_client.post(
        UPLOAD_URL,
        headers=auth(token),
        data={"file": (io.BytesIO(b"too many bytes"), "readings.csv")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 413
    assert "readings.csv" in response.get_json()["error"]


def test_a_hub_with_the_uvl_layer_takes_the_model_as_uvlhub_did(
    test_client, token, with_uvl
):
    """The marketplace's call: uvl_content, the model's name without its
    extension, and feature_models_created read back (CO-1); files_created
    is new."""
    from splent_io.splent_feature_dataset.models import DataSet

    response = test_client.post(
        UPLOAD_URL,
        headers=auth(token),
        json={"title": "Pizza", "filename": "pizza", "uvl_content": MODEL},
    )

    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    assert {
        "message",
        "dataset_id",
        "feature_models_created",
        "files_created",
        "authors",
        "edit_url",
        "view_url",
        "list_url",
    } == set(body)
    assert body["message"] == "Dataset draft created successfully."
    with test_client.application.app_context():
        dataset = DataSet.query.get(body["dataset_id"])
        assert [file.name for file in dataset.files()] == ["pizza.uvl"]
        assert dataset.ds_meta_data.description == "Imported from flamapyIDE."
