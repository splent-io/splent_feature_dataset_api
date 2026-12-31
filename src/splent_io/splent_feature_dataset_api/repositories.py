"""The queries of API v1 and v2. A list is given back as its query, which the
route pages, by number (pagination.py) or by key (v2/resource.py).
"""

from __future__ import annotations

from splent_framework.db import db
from splent_framework.repositories.BaseRepository import BaseRepository
from sqlalchemy import func, or_
from sqlalchemy.orm import selectinload

from splent_io.splent_feature_dataset.models import (
    DataSet,
    DatasetStatus,
    DSMetaData,
)

# The offers are dataset_transfer's, an optional feature: only a product with
# it makes a TransferRepository, and the guard tells the contract so.
try:
    from splent_io.splent_feature_dataset_transfer.models import (
        DatasetTransferRequest,
        DatasetTransferStatus,
        utcnow,
    )
except ImportError:
    pass


def hubfile_model():
    """hubfile's Hubfile, the files of a dataset (DataSet.hubfiles), or
    None in a product without it."""
    relation = getattr(DataSet, "hubfiles", None)
    return relation.property.mapper.class_ if relation is not None else None


def _with_what_v1_reads(query):
    """Load what the bodies read with the page, not row by row."""
    options = [selectinload(DataSet.ds_meta_data).selectinload(DSMetaData.authors)]
    if hasattr(DataSet, "hubfiles"):
        options.append(selectinload(DataSet.hubfiles))
    return query.options(*options)


def _with_what_v2_reads(query):
    return query.options(
        selectinload(DataSet.ds_meta_data).selectinload(DSMetaData.authors),
        selectinload(DataSet.dataset_origin),
    )


class DatasetRepository(BaseRepository):
    """A ``clause`` is one of dataset's access policy; ``lineages``, the ids
    of the only ones wanted, or None for any."""

    def __init__(self):
        super().__init__(DataSet)

    # ── What a token is limited to ───────────────────────────────────────

    def not_withdrawn_of(self, user_id: int) -> list[DataSet]:
        """Those an account owns, the newest first."""
        return (
            DataSet.query.filter(
                DataSet.user_id == user_id,
                DataSet.status != DatasetStatus.WITHDRAWN.value,
            )
            .order_by(DataSet.created_at.desc(), DataSet.id.desc())
            .all()
        )

    def public_ids(self, ids) -> dict[int, str]:
        rows = DataSet.query.with_entities(DataSet.id, DataSet.public_id).filter(
            DataSet.id.in_(ids)
        )
        return {dataset_id: public_id for dataset_id, public_id in rows}

    def lineage_roots(self, public_ids) -> dict[str, int]:
        """The first version of the lineage of each public id."""
        rows = DataSet.query.with_entities(
            DataSet.public_id, DataSet.id, DataSet.lineage_root_id
        ).filter(DataSet.public_id.in_(public_ids))
        return {public_id: root or dataset_id for public_id, dataset_id, root in rows}

    # ── API v1 ───────────────────────────────────────────────────────────

    def meeting(self, *clauses):
        """The query of those that meet every clause, by id."""
        return _with_what_v1_reads(DataSet.query.filter(*clauses).order_by(DataSet.id))

    def not_public_of(self, user_id: int, lineages=None):
        """The query of the drafts, publications under way and failed ones of
        an account, the newest first."""
        query = DataSet.query.filter(
            DataSet.user_id == user_id,
            DataSet.status.notin_(
                [
                    DatasetStatus.PUBLISHED.value,
                    DatasetStatus.SYNC_PENDING.value,
                    DatasetStatus.WITHDRAWN.value,
                ]
            ),
        )
        if lineages is not None:
            query = query.filter(DataSet.lineage_root_id.in_(sorted(lineages)))
        return _with_what_v1_reads(
            query.order_by(DataSet.created_at.desc(), DataSet.id.desc())
        )

    # ── API v2 ───────────────────────────────────────────────────────────

    def filtered(
        self,
        clause,
        *,
        tags=(),
        publication_type=None,
        published_after=None,
        published_before=None,
        doi=None,
        concept_doi=None,
        provider=None,
    ):
        """The query of those that meet ``clause`` and every filter given."""
        query = DataSet.query.join(DataSet.ds_meta_data).filter(clause)
        for tag in tags:
            # Tags are kept comma separated: one is a whole item of the list.
            listed = func.concat(",", func.replace(DSMetaData.tags, ", ", ","), ",")
            query = query.filter(listed.contains(f",{tag},", autoescape=True))
        if publication_type is not None:
            query = query.filter(DSMetaData.publication_type == publication_type)
        if published_after is not None:
            query = query.filter(DataSet.published_at >= published_after)
        if published_before is not None:
            query = query.filter(DataSet.published_at < published_before)
        if doi:
            query = query.filter(DSMetaData.dataset_doi == doi)
        if concept_doi:
            query = query.filter(DSMetaData.dataset_concept_doi == concept_doi)
        if provider:
            query = query.filter(DataSet.provider == provider)
        return _with_what_v2_reads(query)

    def owned_by(self, user_id: int, status: str | None = None, lineages=None):
        """The query of those of an account that are not withdrawn."""
        query = DataSet.query.join(DataSet.ds_meta_data).filter(
            DataSet.user_id == user_id,
            DataSet.status != DatasetStatus.WITHDRAWN.value,
        )
        if status:
            query = query.filter(DataSet.status == status)
        if lineages is not None:
            query = query.filter(DataSet.lineage_root_id.in_(sorted(lineages)))
        return _with_what_v2_reads(query)

    def versions(self, root: int, clause):
        """The query of the versions of a lineage that meet ``clause``."""
        return _with_what_v2_reads(
            DataSet.query.filter(DataSet.lineage_root_id == root, clause)
        )

    def newest_version(self, root: int, clause) -> DataSet | None:
        return (
            DataSet.query.filter(DataSet.lineage_root_id == root, clause)
            .order_by(DataSet.dataset_version.desc(), DataSet.id.desc())
            .first()
        )

    def some(self, ids) -> list[DataSet]:
        return _with_what_v2_reads(DataSet.query.filter(DataSet.id.in_(ids))).all()


class FileRepository(BaseRepository):
    """The files, of ``hubfile_model()``."""

    def of_dataset(self, dataset_id: int):
        """The query of the files of a dataset."""
        return self.model.query.filter(self.model.dataset_id == dataset_id)

    def some(self, ids) -> list:
        return self.model.query.filter(self.model.id.in_(ids)).all()

    def totals(self, dataset_ids) -> dict[int, tuple[int, int]]:
        """``{dataset id: (files, bytes)}``, in one query."""
        rows = (
            db.session.query(
                self.model.dataset_id,
                func.count(self.model.id),
                func.coalesce(func.sum(self.model.size), 0),
            )
            .filter(self.model.dataset_id.in_(dataset_ids))
            .group_by(self.model.dataset_id)
        )
        return {dataset_id: (int(count), int(size)) for dataset_id, count, size in rows}


class TransferRepository(BaseRepository):
    def __init__(self):
        super().__init__(DatasetTransferRequest)

    @staticmethod
    def _involves(user_id: int):
        return or_(
            DatasetTransferRequest.from_user_id == user_id,
            DatasetTransferRequest.to_user_id == user_id,
        )

    def overdue(self, user_id: int) -> list[DatasetTransferRequest]:
        """The pending offers of an account past their expiry."""
        return DatasetTransferRequest.query.filter(
            self._involves(user_id),
            DatasetTransferRequest.status == DatasetTransferStatus.PENDING,
            DatasetTransferRequest.expires_at <= utcnow(),
        ).all()

    def of_account(
        self,
        user_id: int,
        direction: str | None = None,
        status: str | None = None,
        lineages=None,
    ):
        """The query of the offers an account received (``incoming``), made
        (``outgoing``), or both, those of ``lineages`` when it is given."""
        query = DatasetTransferRequest.query
        if direction == "incoming":
            query = query.filter(DatasetTransferRequest.to_user_id == user_id)
        elif direction == "outgoing":
            query = query.filter(DatasetTransferRequest.from_user_id == user_id)
        else:
            query = query.filter(self._involves(user_id))
        if status:
            query = query.filter(
                DatasetTransferRequest.status == DatasetTransferStatus(status)
            )
        if lineages is not None:
            query = query.join(
                DataSet, DataSet.id == DatasetTransferRequest.dataset_id
            ).filter(DataSet.lineage_root_id.in_(sorted(lineages)))
        return query
