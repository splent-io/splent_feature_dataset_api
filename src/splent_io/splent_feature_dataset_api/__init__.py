"""API v1 of the datasets and their files, out of dataset (H7).

The routes are routes.py's, at the addresses dataset served them at up to
0.10.0 (CO-1). This feature declares what a token may do with them, the
``datasets:*`` scopes and uvlhub 2.12's names for them (scopes.py), and what
it may be limited to: the account's datasets, a lineage at a time (AP-4).
While this feature is installed, dataset serves none of them itself.

The transfers' (transfers.py) ask splent_feature_dataset_transfer, whose
offers they are since dataset 0.14.0 (DL-17), and are served in a product
that has it alone (serves_transfers).

API v2 lives beside v1, under /api/v2, in the v2 package: the datasets, their
files, versions, publication and transfers, and /api/v2/me/datasets. A token
limited to some datasets names them there by their public ids.
"""

import importlib.util
import logging

from flask_babel import lazy_gettext as _l
from splent_framework.blueprints.base_blueprint import create_blueprint
from splent_framework.refinement.registry import get_registry

from splent_io.splent_feature_apikeys.resources import register_api_resource

dataset_api_bp = create_blueprint(__name__)

logger = logging.getLogger(__name__)

#: The feature whose offers API v1's transfers answer about.
DATASET_TRANSFER = "splent_feature_dataset_transfer"


def init_feature(app):
    from splent_io.splent_feature_dataset_api.resource import DATASET_KIND
    from splent_io.splent_feature_dataset_api.scopes import register_scopes

    register_scopes(transfers=serves_transfers())
    register_api_resource(
        DATASET_KIND,
        _l("Datasets"),
        choices=lineages_of,
        present=public_ids_of,
        resolve=lineage_ids_of,
    )
    # API v2's search shows the datasets and files it finds as v2 does.
    from splent_io.splent_feature_dataset_api.v2 import search

    search.register()


def serves_transfers() -> bool:
    """Whether this feature answers API v1's transfers: in a product with
    dataset_transfer, whose TransferService they ask. Asked of the features
    the product loads (the framework's registry of them), or, outside a
    product, of what can be imported."""
    features = get_registry().features
    if features:
        return DATASET_TRANSFER in features
    try:
        return importlib.util.find_spec(f"splent_io.{DATASET_TRANSFER}") is not None
    except (ImportError, ValueError):
        return False


def serve_transfers(state) -> None:
    """dataset_api_bp's routes of the transfers, when this feature serves
    them (serves_transfers). Recorded on the blueprint, so it runs as each
    app registers it, with that app's features."""
    if not serves_transfers():
        return
    from splent_io.splent_feature_dataset_api import transfers
    from splent_io.splent_feature_dataset_api.v2 import transfers as v2_transfers

    transfers.register(state)
    v2_transfers.register(state)


def lineages_of(user) -> list[tuple[int, str]]:
    """What ``user`` may limit a token to: each lineage of datasets they own
    (its first version's id), by the title of its newest version, newest
    first. A token limited to one reaches every version of it, the ones it
    publishes later too."""
    from splent_io.splent_feature_dataset.models import DataSet, DatasetStatus

    rows = (
        DataSet.query.filter(
            DataSet.user_id == user.id,
            DataSet.status != DatasetStatus.WITHDRAWN.value,
        )
        .order_by(DataSet.created_at.desc(), DataSet.id.desc())
        .all()
    )
    titles: dict[int, str] = {}
    for dataset in rows:
        root = dataset.lineage_root_id or dataset.id
        titles.setdefault(root, dataset.ds_meta_data.title)
    return list(titles.items())


def public_ids_of(ids) -> dict[int, str]:
    """The public ids of the datasets ``ids`` names: what API v2 calls the
    lineages a token is limited to (by their first versions)."""
    from splent_io.splent_feature_dataset.models import DataSet

    ids = [int(value) for value in ids]
    if not ids:
        return {}
    rows = DataSet.query.with_entities(DataSet.id, DataSet.public_id).filter(
        DataSet.id.in_(ids)
    )
    return {dataset_id: public_id for dataset_id, public_id in rows}


def lineage_ids_of(public_ids) -> dict[str, int]:
    """The lineage each public id belongs to, by its first version's id, as
    a token keeps it: a token is limited to a lineage by any of its
    versions."""
    from splent_io.splent_feature_dataset.models import DataSet
    from splent_io.splent_feature_dataset.public_ids import normalized

    wanted = {value: normalized(value) for value in public_ids}
    known = [value for value in wanted.values() if value]
    if not known:
        return {}
    rows = DataSet.query.with_entities(
        DataSet.public_id, DataSet.id, DataSet.lineage_root_id
    ).filter(DataSet.public_id.in_(known))
    roots = {public_id: root or dataset_id for public_id, dataset_id, root in rows}
    return {value: roots[upper] for value, upper in wanted.items() if upper in roots}


def inject_context_vars(app):
    return {}
