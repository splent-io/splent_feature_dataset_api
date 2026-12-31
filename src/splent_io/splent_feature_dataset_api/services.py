"""What API v1 and v2 read of the datasets, their files and their transfers.

``lineages`` are the ones the request's token is limited to, or None. A list
is given back as its query, which the route pages.
"""

from __future__ import annotations

from splent_framework.services.BaseService import BaseService
from splent_framework.services.service_locator import service_proxy
from sqlalchemy import and_, or_

from splent_io.splent_feature_dataset import credits
from splent_io.splent_feature_dataset.access import DatasetAccessPolicy
from splent_io.splent_feature_dataset.models import DataSet
from splent_io.splent_feature_dataset.public_ids import normalized
from splent_io.splent_feature_dataset_api.repositories import (
    DatasetRepository,
    FileRepository,
    TransferRepository,
    hubfile_model,
)

transfer_service = service_proxy("TransferService")


def _readable_clause(user, lineages):
    """A filter keeping what ``user`` may read, narrowed for a token limited
    to some lineages to what anyone may read and those."""
    clause = DatasetAccessPolicy().readable_clause(user)
    if lineages is None:
        return clause
    return or_(
        DatasetAccessPolicy.public_clause(),
        and_(clause, DataSet.lineage_root_id.in_(sorted(lineages))),
    )


class DatasetApiService(BaseService):
    def __init__(self):
        super().__init__(DatasetRepository())

    @property
    def files(self) -> FileRepository | None:
        """None in a product without hubfile. Asked for on each use: the
        features may still be loading when the service is made."""
        model = hubfile_model()
        return FileRepository(model) if model is not None else None

    # ── What a token is limited to ───────────────────────────────────────

    def lineages_of(self, user) -> list[tuple[int, str]]:
        """What ``user`` may limit a token to: each lineage of datasets they own
        (its first version's id), by the title of its newest version, newest
        first. A token limited to one reaches every version of it, the ones it
        publishes later too."""
        titles: dict[int, str] = {}
        for dataset in self.repository.not_withdrawn_of(user.id):
            root = dataset.lineage_root_id or dataset.id
            titles.setdefault(root, dataset.ds_meta_data.title)
        return list(titles.items())

    def public_ids_of(self, ids) -> dict[int, str]:
        """The public ids of the datasets ``ids`` names: what API v2 calls the
        lineages a token is limited to (by their first versions)."""
        ids = [int(value) for value in ids]
        return self.repository.public_ids(ids) if ids else {}

    def lineage_ids_of(self, public_ids) -> dict[str, int]:
        """The lineage each public id belongs to, by its first version's id, as
        a token keeps it: a token is limited to a lineage by any of its
        versions."""
        wanted = {value: normalized(value) for value in public_ids}
        known = [value for value in wanted.values() if value]
        if not known:
            return {}
        roots = self.repository.lineage_roots(known)
        return {
            value: roots[upper] for value, upper in wanted.items() if upper in roots
        }

    # ── The lists of v1 ──────────────────────────────────────────────────

    def readable(self, user, lineages=None):
        """What ``user`` may read, None being a visitor."""
        return self.repository.meeting(
            _readable_clause(user, lineages),
            DatasetAccessPolicy().not_hidden_clause(user),
        )

    def not_public_of(self, user, lineages=None):
        return self.repository.not_public_of(user.id, lineages)

    # ── The lists of v2 ──────────────────────────────────────────────────

    def published(self, **filters):
        """What the hub lists for anyone, narrowed by the filters of
        DatasetRepository.filtered."""
        return self.repository.filtered(DatasetAccessPolicy.listed_clause(), **filters)

    def owned_by(self, user, status: str | None = None, lineages=None):
        return self.repository.owned_by(user.id, status, lineages)

    def versions(self, root: int, user, lineages=None):
        """The versions of a lineage ``user`` may read."""
        return self.repository.versions(root, _readable_clause(user, lineages))

    def latest_public_id(self, root: int) -> str | None:
        """The public id of the version a client is sent to: the newest one
        anyone may read."""
        newest = self.repository.newest_version(
            root, DatasetAccessPolicy.public_clause()
        )
        return newest.public_id if newest is not None else None

    # ── What anyone may read, by id ──────────────────────────────────────

    def public_datasets(self, ids) -> dict[int, DataSet]:
        rows = self.repository.some(ids)
        return {row.id: row for row in rows if DatasetAccessPolicy.is_public(row)}

    def public_files(self, ids) -> dict:
        files = self.files
        rows = files.some(ids) if files is not None else []
        return {
            row.id: row for row in rows if DatasetAccessPolicy.is_public(row.dataset)
        }

    # ── Files ────────────────────────────────────────────────────────────

    def files_of(self, dataset):
        """The query of its files, or None in a product without hubfile."""
        files = self.files
        return files.of_dataset(dataset.id) if files is not None else None

    def totals_of(self, datasets) -> dict[int, tuple[int, int]]:
        """``{dataset id: (files, bytes)}`` of ``datasets``."""
        ids = [dataset.id for dataset in datasets]
        files = self.files
        return files.totals(ids) if ids and files is not None else {}

    # ── The declaration ──────────────────────────────────────────────────

    def keep_the_declaration(self, dataset, declared, user) -> None:
        """The depositor's declaration that the co-authors know (credits.py),
        when the call sends it (``authors_declared``) for a dataset whose credit
        needs one and has none: a draft carried over from version 2.12. A draft
        the upload made with its authors has it already."""
        if (
            credits.declared(declared)
            and credits.needs_declaration(dataset)
            and not credits.is_declared(dataset)
        ):
            credits.declare(dataset.ds_meta_data, user)
            self.repository.session.commit()


class TransferListService(BaseService):
    """The offers v2 lists, in a product with dataset_transfer."""

    def __init__(self):
        super().__init__(TransferRepository())

    def of_account(
        self,
        user,
        direction: str | None = None,
        status: str | None = None,
        lineages=None,
    ):
        """The offers ``user`` made and received, those past their expiry
        closed first (TransferService.get closes one as it reads it)."""
        user_id = user.id
        for transfer in self.repository.overdue(user_id):
            transfer_service.get(transfer.id)
        return self.repository.of_account(user_id, direction, status, lineages)
