"""The schemas of API v1 (AP-2): what a request sends, checked field by
field, and what each route tells apidocs, built from the same schemas."""

import pytest
from werkzeug.datastructures import FileStorage

from splent_io.splent_feature_dataset_api.schemas import (
    DatasetV1,
    FieldErrors,
    TransferInV1,
    UploadV1,
)


@pytest.fixture
def ask(test_app):
    def _ask(**options):
        return test_app.test_request_context("/", method="POST", **options)

    return _ask


def test_a_json_field_of_the_wrong_type_is_named(ask):
    with ask(json={"title": 5, "uvl_content": ["x"]}) as context:
        with pytest.raises(FieldErrors) as refused:
            UploadV1.read(context.request)

    assert refused.value.errors == {
        "title": "title must be a string.",
        "uvl_content": "uvl_content must be a string.",
    }
    assert str(refused.value) == "title must be a string."


def test_the_file_is_uvl_file_or_file(ask):
    import io

    with ask(data={"file": (io.BytesIO(b"features"), "m.uvl")}) as context:
        values = UploadV1.read(context.request)

    assert isinstance(values["uvl_file"], FileStorage)
    assert values["uvl_file"].filename == "m.uvl"


def test_v1s_messages_for_a_transfer_stay(ask):
    for body, message in (
        ({"user_id": True}, "user_id must be an integer."),
        ({"user_id": 1.9}, "user_id must be an integer."),
        ({"email": 7}, "email must be a string."),
        ({"email": "a@b.c", "message": 3}, "message must be a string."),
    ):
        with ask(json=body) as context:
            with pytest.raises(FieldErrors) as refused:
                TransferInV1.read(context.request)
        assert str(refused.value) == message


def test_a_transfer_note_is_held_to_its_column(ask):
    with ask(json={"user_id": 2, "message": "x" * 501}) as context:
        with pytest.raises(FieldErrors) as refused:
            TransferInV1.read(context.request)

    assert "500" in refused.value.errors["message"]


def test_an_empty_user_id_of_a_form_is_none(ask):
    with ask(data={"user_id": "", "email": "a@b.c"}) as context:
        assert TransferInV1.read(context.request)["user_id"] is None


def test_the_dataset_schema_says_every_key_v1_answers():
    schema = DatasetV1.json_schema()

    assert schema["title"] == "DatasetV1"
    assert schema["properties"]["landing_url"]["type"] == ["string", "null"]
    assert schema["required"][:3] == ["title", "id", "created_at"]


def test_every_route_tells_apidocs_its_scope_and_answers(test_app):
    from splent_io.splent_feature_dataset_api.scopes import READ
    from splent_io.splent_feature_dataset_api.tests.helpers import serves_transfers

    operations = {
        endpoint: view.openapi
        for endpoint, view in test_app.view_functions.items()
        if endpoint.startswith("dataset_api.")
    }

    v2 = {e: o for e, o in operations.items() if e.startswith("dataset_api.v2_")}
    v1 = {e: o for e, o in operations.items() if e not in v2}
    # The transfers' five of v1 and four of v2 only in an app with
    # dataset_transfer (DL-17).
    transfers = serves_transfers(test_app)
    assert len(v1) == 16 + (5 if transfers else 0)
    assert len(v2) == 15 + (4 if transfers else 0)
    for endpoint, operation in operations.items():
        assert operation["summary"], endpoint
        assert operation["responses"], endpoint
        assert operation["security"][-1]["ApiKeyAuth"], endpoint
    detail = operations["dataset_api.api_dataset_detail"]
    assert detail["security"] == [{}, {"ApiKeyAuth": [READ]}]
    schema = detail["responses"]["200"]["content"]["application/json"]["schema"]
    assert schema["title"] == "DatasetV1"
    assert operations["dataset_api.api_file_metadata"]["deprecated"] is True
    # v2's errors are problem+json.
    missing = v2["dataset_api.v2_dataset"]["responses"]["404"]["content"]
    assert missing["application/problem+json"]["schema"]["title"] == "ProblemV2"
