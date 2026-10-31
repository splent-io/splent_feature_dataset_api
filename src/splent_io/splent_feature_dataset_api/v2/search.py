"""How API v2's search (explore's /api/v2/search) shows a dataset and a
file it finds: as /api/v2/datasets/{id} and /api/v2/files/{id} answer them.

The search keeps a document of each, and these read the rows it names, a
page at a time, in one query each. One the search still keeps and no one
may read any more (a dataset withdrawn since it was indexed) is left out.
"""

from splent_io.splent_feature_dataset.access import DatasetAccessPolicy
from splent_io.splent_feature_dataset.models import DataSet
from splent_io.splent_feature_dataset_api.v2.datasets import (
    hubfile_model,
    totals_of,
    with_what_v2_reads,
)
from splent_io.splent_feature_dataset_api.v2.schemas import DatasetV2, FileV2


def _ids(documents, key: str) -> list:
    return [document.get(key) for document in documents]


def present_datasets(documents: list[dict]) -> list:
    """The dataset of each document (its ``dataset_id``, the version the
    search shows), or None."""
    ids = _ids(documents, "dataset_id")
    wanted = [value for value in ids if isinstance(value, int)]
    rows = with_what_v2_reads(DataSet.query.filter(DataSet.id.in_(wanted))).all()
    found = {row.id: row for row in rows if DatasetAccessPolicy.is_public(row)}
    totals = totals_of(found.values())
    return [
        DatasetV2.dump((found[value], totals)) if value in found else None
        for value in ids
    ]


def present_files(documents: list[dict]) -> list:
    """The file of each document (its ``hubfile_id``), or None."""
    model = hubfile_model()
    ids = _ids(documents, "hubfile_id")
    if model is None:
        return [None for _ in ids]
    wanted = [value for value in ids if isinstance(value, int)]
    rows = model.query.filter(model.id.in_(wanted)).all()
    found = {row.id: row for row in rows if DatasetAccessPolicy.is_public(row.dataset)}
    return [FileV2.dump(found[value]) if value in found else None for value in ids]


def register() -> None:
    """Show datasets and files so in explore's search, in a product that
    has explore."""
    try:
        from splent_io.splent_feature_explore.api_v2 import register_api_presenter
    except ImportError:
        return
    register_api_presenter("dataset", present_datasets)
    register_api_presenter("hubfile", present_files)
