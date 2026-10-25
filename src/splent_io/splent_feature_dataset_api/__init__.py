"""API v1 of the datasets and their files, out of dataset (H7).

The routes are routes.py's, at the addresses dataset served them at up to
0.10.0 (CO-1). This feature declares what a token may do with them, the
``datasets:*`` scopes and uvlhub 2.12's names for them (scopes.py), and what
it may be limited to: the account's datasets, a lineage at a time (AP-4).
While this feature is installed, dataset serves none of them itself.
"""

from flask_babel import lazy_gettext as _l
from splent_framework.blueprints.base_blueprint import create_blueprint

from splent_io.splent_feature_apikeys.resources import register_api_resource

dataset_api_bp = create_blueprint(__name__)


def init_feature(app):
    from splent_io.splent_feature_dataset_api.resource import DATASET_KIND
    from splent_io.splent_feature_dataset_api.scopes import register_scopes

    register_scopes()
    register_api_resource(DATASET_KIND, _l("Datasets"), choices=lineages_of)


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


def inject_context_vars(app):
    return {}
