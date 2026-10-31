"""API v2's search (explore's /api/v2/search) shows a dataset it finds as
/api/v2/datasets/{public_id} answers it (v2/search.py). Searched in memory,
as on a hub without a search node; skipped in an app without explore."""

import pytest


@pytest.fixture
def in_memory(test_app, monkeypatch):
    pytest.importorskip("splent_io.splent_feature_explore.api_v2")
    from splent_io.splent_feature_search import memory
    from splent_io.splent_feature_search.services import SearchService

    monkeypatch.setattr(SearchService, "engine", lambda self: None)
    memory.forget()
    yield
    memory.forget()


def test_a_dataset_found_is_shown_as_v2_shows_it(test_client, published, in_memory):
    from splent_io.splent_feature_dataset.models import DataSet

    with test_client.application.app_context():
        public_id = DataSet.query.get(published[0]).public_id

    body = test_client.get("/api/v2/search?type=dataset").get_json()

    [found] = [r for r in body["data"] if r["type"] == "dataset"]
    assert found["id"] == public_id
    assert found["doi"] == published[1]
    assert found["links"]["self"].endswith(f"/api/v2/datasets/{public_id}")
    assert "content" not in found
