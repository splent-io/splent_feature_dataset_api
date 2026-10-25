"""API v1 left dataset for this feature (H7): the same rules and methods,
served once, by this feature's endpoints, and the same bodies (CO-1)."""

import pytest

from splent_io.splent_feature_dataset_api.tests.helpers import auth, serves_transfers

#: The 19 frozen rules of uvlhub 2.12 (uvlhub_splent's frozen_urls.toml,
#: rows 9 and 10) and the methods its clients call them with, plus
#: /api/v1/me/datasets, which dataset added, and POST /api/v1/datasets, new
#: here.
RULES = {
    ("/api/v1/datasets/upload", "POST"): "api_upload_dataset",
    ("/api/v1/datasets/<int:dataset_id>/publish", "POST"): "api_publish_dataset",
    (
        "/api/v1/datasets/<int:dataset_id>/new-version",
        "POST",
    ): "api_new_dataset_version",
    ("/api/v1/datasets/<int:dataset_id>", "DELETE"): "api_delete_dataset",
    ("/api/v1/datasets/doi/<path:doi>", "GET"): "api_dataset_by_doi",
    ("/api/v1/datasets/<int:dataset_id>/versions", "GET"): "api_dataset_versions",
    (
        "/api/v1/datasets/concept-doi/<path:concept_doi>",
        "GET",
    ): "api_dataset_lineage_by_concept_doi",
    ("/api/v1/datasets", "GET"): "api_list_datasets",
    ("/api/v1/datasets/<int:dataset_id>", "GET"): "api_dataset_detail",
    ("/api/v1/datasets/<int:dataset_id>/summary", "GET"): "api_dataset_summary",
    ("/api/v1/datasets/<int:dataset_id>/files", "GET"): "api_list_files",
    ("/api/v1/files/<int:file_id>", "GET"): "api_file_detail",
    ("/api/v1/files/<int:file_id>/raw", "GET"): "api_file_raw",
    ("/api/v1/files/<int:file_id>/metadata", "GET"): "api_file_metadata",
    ("/api/v1/me/datasets", "GET"): "api_my_datasets",
    ("/api/v1/datasets", "POST"): "api_create_dataset",
}

#: The five of them about transfers, served only in a product with
#: dataset_transfer, whose offers they are since dataset 0.14.0 (DL-17).
TRANSFER_RULES = {
    (
        "/api/v1/datasets/<int:dataset_id>/transfer",
        "POST",
    ): "api_transfer_dataset_ownership",
    ("/api/v1/datasets/transfers", "GET"): "api_list_dataset_transfers",
    (
        "/api/v1/datasets/transfers/<int:transfer_id>/accept",
        "POST",
    ): "api_accept_dataset_transfer",
    (
        "/api/v1/datasets/transfers/<int:transfer_id>/decline",
        "POST",
    ): "api_decline_dataset_transfer",
    (
        "/api/v1/datasets/transfers/<int:transfer_id>/cancel",
        "POST",
    ): "api_cancel_dataset_transfer",
}


def _serving(app, rule, method):
    return [
        r.endpoint
        for r in app.url_map.iter_rules()
        if r.rule == rule and method in r.methods
    ]


@pytest.mark.parametrize("rule, method", sorted(RULES))
def test_each_rule_is_served_once_by_this_feature(test_app, rule, method):
    assert _serving(test_app, rule, method) == [f"dataset_api.{RULES[(rule, method)]}"]


@pytest.mark.parametrize("rule, method", sorted(TRANSFER_RULES))
def test_each_transfer_rule_is_served_once_with_dataset_transfer_alone(
    test_app, rule, method
):
    """By this feature's endpoint in a product with dataset_transfer, by
    nobody without it: dataset keeps no offers since 0.14.0."""
    endpoint = f"dataset_api.{TRANSFER_RULES[(rule, method)]}"
    from splent_io.splent_feature_dataset_api import serves_transfers as serves

    with test_app.app_context():
        assert serves() is serves_transfers(test_app)
    expected = [endpoint] if serves_transfers(test_app) else []
    assert _serving(test_app, rule, method) == expected


def test_dataset_serves_none_of_them(test_app):
    from splent_io.splent_feature_dataset import serves_api_v1

    with test_app.app_context():
        assert serves_api_v1() is False
    assert not [e for e in test_app.view_functions if e.startswith("dataset.api_")]


def test_every_view_is_out_of_csrf(test_app, monkeypatch):
    """With the check on, as in production, each view is exempt: the
    framework's CSRFProtect of the app takes the exemptions the views
    declared as they were imported (the test app checks no token)."""
    from splent_framework.managers.csrf_manager import CSRFManager

    monkeypatch.setitem(test_app.config, "WTF_CSRF_ENABLED", True)
    monkeypatch.setitem(test_app.extensions, "splent_csrf", None)
    exempt = CSRFManager.prepare(test_app)._exempt_views
    served = {**RULES, **(TRANSFER_RULES if serves_transfers(test_app) else {})}
    for endpoint in served.values():
        view = test_app.view_functions[f"dataset_api.{endpoint}"]
        assert f"{view.__module__}.{view.__name__}" in exempt, endpoint


def test_the_bodies_are_the_ones_dataset_answered(test_client, published, token):
    """The schemas build what dataset's api_export built, key for key, while
    dataset still has it (it goes with the deprecated routes in 0.12.0)."""
    api_export = pytest.importorskip("splent_io.splent_feature_dataset.api_export")
    from splent_framework.db import db
    from splent_io.splent_feature_dataset.models import DataSet

    from splent_io.splent_feature_dataset_api.schemas import (
        DatasetV1,
        FileV1,
        lineage,
        published as published_body,
    )

    with test_client.application.test_request_context():
        dataset = db.session.get(DataSet, published[0])
        assert DatasetV1.dump(dataset) == api_export.dataset_payload(dataset)
        assert published_body(dataset, "m") == api_export.published_payload(
            dataset, "m"
        )
        assert lineage([dataset]) == api_export.lineage_payload([dataset])
        assert [FileV1.dump(f) for f in dataset.files()] == [
            f.to_dict() for f in dataset.files()
        ]
    detail = test_client.get(f"/api/v1/datasets/{published[0]}", headers=auth(token))
    with test_client.application.test_request_context():
        assert detail.get_json() == api_export.dataset_payload(
            db.session.get(DataSet, published[0])
        )


def test_every_url_of_a_dataset_answers(test_client, published, token):
    """AP-2: an address a body hands out is one the hub answers, but v1's
    ``download``, uvlhub 2.12's, which legacy_urls answers."""
    body = test_client.get(f"/api/v1/datasets/{published[0]}").get_json()
    urls = [body["url"], body["landing_url"]] + [f["url"] for f in body["files"]]
    by_doi = test_client.get(f"/api/v1/datasets/doi/{body['dataset_doi']}").get_json()
    urls += [by_doi["versions_url"]] + [f["raw_url"] for f in by_doi["files"]]

    for url in urls:
        path = url.split("://", 1)[1].split("/", 1)[1]
        response = test_client.get("/" + path)
        assert response.status_code in (200, 301, 302, 308), url
