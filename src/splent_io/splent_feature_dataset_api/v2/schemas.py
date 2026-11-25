"""The shapes of API v2, each declared once, beside v1's (schemas.py).

Built with the same Schema and RequestSchema as v1's, so a body and what the
route tells apidocs it answers cannot drift apart. What v2 changes:

- a dataset is ``id``, its public id, and a file, a transfer and an account
  their id as text;
- every date is in UTC, written with ``Z``;
- every object carries ``links``: ``self`` and what it relates to;
- a dataset names its files' count and size, never the files: they are a
  list of their own;
- the description is the text its author wrote, in its format, and the
  same rendered and cleaned (``description_html``);
- the publication type is its value (``article``), a program's word for it.
"""

from __future__ import annotations

from datetime import timezone

from flask import url_for

from splent_io.splent_feature_dataset import descriptions
from splent_io.splent_feature_dataset.creation import TITLE_MAX_LENGTH
from splent_io.splent_feature_dataset.models import DatasetStatus
from splent_io.splent_feature_dataset_api.schemas import (
    AuthorV1,
    Field,
    In,
    RequestSchema,
    Schema,
    TRANSFER_MESSAGE_MAX_LENGTH,
    array,
    boolean,
    date_time,
    integer,
    nullable,
    of,
    string,
)


def utc(value) -> str | None:
    """A moment as v2 writes it: UTC, to the second, with ``Z``. The
    columns hold naive UTC."""
    if value is None:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def link(endpoint: str, **values) -> str:
    return url_for(f"dataset_api.{endpoint}", _external=True, **values)


def _links(properties: dict, description: str = "") -> dict:
    return {
        "type": "object",
        "description": description or "Where it is, and what it relates to",
        "properties": {
            name: string(text, format="uri") for name, text in properties.items()
        },
    }


def _when(description: str) -> dict:
    return nullable(date_time(f"{description}, in UTC"))


# ── Datasets ─────────────────────────────────────────────────────────────────

AuthorV2 = Schema(
    "AuthorV2",
    AuthorV1.fields,
    "An author a dataset credits, in the order the credit names them",
)

#: What a dataset's status may be.
STATUSES = [status.value for status in DatasetStatus]


class _Facts:
    """What the fields of a dataset read, once: its metadata, and the count
    and size of its files, counted for the whole page at once
    (``totals``)."""

    def __init__(self, dataset, totals: dict | None = None):
        self.dataset = dataset
        self.meta = dataset.ds_meta_data
        self.files_count, self.size = (totals or {}).get(dataset.id, (0, 0))
        self.text, self.format = descriptions.of(self.meta)


def _publication_type(meta) -> str | None:
    return meta.publication_type.value if meta.publication_type else None


def _pid_scheme(dataset) -> str | None:
    return dataset.pid_scheme or ("doi" if dataset.has_doi() else None)


def _dataset_links(facts: _Facts) -> dict:
    dataset = facts.dataset
    public_id = dataset.public_id
    links = {
        "self": link("v2_dataset", public_id=public_id),
        "files": link("v2_dataset_files", public_id=public_id),
        "versions": link("v2_dataset_versions", public_id=public_id),
        "publication": link("v2_publication", public_id=public_id),
        "archive": link("v2_dataset_archive", public_id=public_id),
    }
    origin = dataset.dataset_origin
    if origin is not None:
        links["origin"] = link("v2_dataset", public_id=origin.public_id)
    if dataset.is_synchronized():
        links["landing"] = dataset.landing_url()
    return links


DatasetV2 = Schema(
    "DatasetV2",
    [
        Field(
            "id",
            string("Its public id, a ULID: what the addresses of v2 name it by"),
            lambda s: s.dataset.public_id,
        ),
        Field("title", string(maxLength=TITLE_MAX_LENGTH), lambda s: s.meta.title),
        Field(
            "description",
            string("As its author wrote it, in description_format"),
            lambda s: s.text,
        ),
        Field(
            "description_format",
            string(
                "markdown, or html_legacy for HTML inherited from version 2.12",
                enum=["markdown", "html_legacy"],
            ),
            lambda s: s.format,
        ),
        Field(
            "description_html",
            string("The description rendered and cleaned, as the hub shows it"),
            lambda s: str(s.meta.description_html),
        ),
        Field("status", string(enum=STATUSES), lambda s: s.dataset.get_status().value),
        Field(
            "visibility",
            string("public, anonymous, or restricted_pending_review"),
            lambda s: s.dataset.get_visibility().value,
        ),
        Field(
            "version",
            integer("1 for an original"),
            lambda s: s.dataset.dataset_version or 1,
        ),
        Field(
            "authors",
            array(of(AuthorV2), "Empty for an anonymous dataset"),
            lambda s: AuthorV2.many(s.dataset.public_authors()),
        ),
        Field(
            "publication_type",
            nullable(string("annotationcollection, book, article...")),
            lambda s: _publication_type(s.meta),
        ),
        Field(
            "publication_doi",
            nullable(string("The DOI or address of the paper it comes with")),
            lambda s: s.meta.publication_doi or None,
        ),
        Field(
            "tags",
            array(string()),
            lambda s: [t.strip() for t in (s.meta.tags or "").split(",") if t.strip()],
        ),
        Field(
            "doi",
            nullable(string("Its DOI, when it has one")),
            lambda s: s.meta.dataset_doi,
        ),
        Field(
            "concept_doi",
            nullable(string("The DOI of every version, which resolves to the newest")),
            lambda s: s.meta.dataset_concept_doi,
        ),
        Field(
            "pid",
            nullable(
                string("The identifier it was published under, a DOI or the hub's own")
            ),
            lambda s: s.dataset.get_pid(),
        ),
        Field(
            "pid_scheme",
            nullable(string("doi, or the hub's own scheme")),
            lambda s: _pid_scheme(s.dataset),
        ),
        Field(
            "landing_url",
            nullable(
                string(
                    "Its landing page, null while it has no identifier", format="uri"
                )
            ),
            lambda s: s.dataset.landing_url() if s.dataset.is_synchronized() else None,
        ),
        Field(
            "provider",
            nullable(string("Who publishes it: zenodo, local_publication...")),
            lambda s: s.dataset.provider,
        ),
        Field("files_count", integer(), lambda s: s.files_count),
        Field("size_bytes", integer("Of all its files"), lambda s: s.size),
        Field("created_at", date_time("In UTC"), lambda s: utc(s.dataset.created_at)),
        Field("updated_at", date_time("In UTC"), lambda s: utc(s.dataset.updated_at)),
        Field(
            "published_at",
            _when("When it was published"),
            lambda s: utc(s.dataset.published_at),
        ),
        Field(
            "links",
            _links(
                {
                    "self": "The dataset",
                    "files": "Its files, a page at a time",
                    "versions": "Every version of its lineage",
                    "publication": "How its publication stands",
                    "archive": "Its files in one ZIP",
                    "origin": "The version it comes from, for a version",
                    "landing": "Its landing page, once it has an identifier",
                }
            ),
            _dataset_links,
        ),
    ],
    "A dataset. Its files are a list of their own (links.files)",
    prepare=lambda pair: _Facts(*pair),
)


# ── Files ────────────────────────────────────────────────────────────────────


def _file_links(file) -> dict:
    links = {
        "self": link("v2_file", file_id=file.id),
        "content": link("v2_file_content", file_id=file.id),
    }
    if file.dataset is not None:
        links["dataset"] = link("v2_dataset", public_id=file.dataset.public_id)
    return links


FileV2 = Schema(
    "FileV2",
    [
        Field("id", string("Its id, as text"), lambda f: str(f.id)),
        Field("name", string(), lambda f: f.name),
        Field(
            "path",
            string("Where it is in its dataset, its folders and name"),
            lambda f: f.relative_path,
        ),
        Field("size_bytes", integer(), lambda f: f.size),
        Field(
            "sha256",
            nullable(string("The SHA-256 of its content")),
            lambda f: f.content_sha256
            or (f.checksum if f.checksum_algo == "sha256" else None),
        ),
        Field(
            "type",
            nullable(string("The kind of file the hub takes it as: uvl, file...")),
            lambda f: f.artifact_type,
        ),
        Field(
            "dataset",
            string("The public id of its dataset"),
            lambda f: f.dataset.public_id if f.dataset is not None else None,
        ),
        Field(
            "links",
            _links(
                {
                    "self": "The file",
                    "content": "Its content, with ETag and ranges",
                    "dataset": "Its dataset",
                }
            ),
            _file_links,
        ),
    ],
    "A file of a dataset",
)


# ── The publication ──────────────────────────────────────────────────────────

S = DatasetStatus

#: How a dataset's status reads as the state of its publication.
PUBLICATION_STATES = {
    S.DRAFT: "unpublished",
    S.SUBMITTED: "under_review",
    S.APPROVED: "pending",
    S.PUBLISHING: "pending",
    S.PUBLISHED: "published",
    S.SYNC_PENDING: "published",
    S.FAILED: "failed",
    S.WITHDRAWN: "withdrawn",
}


def publication_state(dataset) -> str:
    return PUBLICATION_STATES[dataset.get_status()]


def _publication_error(dataset) -> dict | None:
    if dataset.get_status() is not S.FAILED:
        return None
    error = dataset.publication_error or {}
    return {
        "code": error.get("code") or "error",
        "message": error.get("message") or "The publication could not be completed.",
        "minted": error.get("minted", False),
    }


PublicationV2 = Schema(
    "PublicationV2",
    [
        Field("dataset", string("The public id of the dataset"), lambda d: d.public_id),
        Field(
            "state",
            string(
                "unpublished (a draft), pending (under way), under_review (waiting "
                "for a curator), published, failed, or withdrawn",
                enum=sorted(set(PUBLICATION_STATES.values())),
            ),
            publication_state,
        ),
        Field("provider", nullable(string()), lambda d: d.provider),
        Field("pid", nullable(string()), lambda d: d.get_pid()),
        Field("pid_scheme", nullable(string()), _pid_scheme),
        Field("doi", nullable(string()), lambda d: d.ds_meta_data.dataset_doi),
        Field(
            "concept_doi",
            nullable(string("The DOI of every version")),
            lambda d: d.ds_meta_data.dataset_concept_doi,
        ),
        Field(
            "landing_url",
            nullable(string(format="uri")),
            lambda d: d.landing_url() if d.is_synchronized() else None,
        ),
        Field(
            "published_at",
            _when("When it was published"),
            lambda d: utc(d.published_at),
        ),
        Field(
            "error",
            nullable(
                {
                    "type": "object",
                    "description": "Why a failed publication did not end. minted is "
                    "false when nothing was minted, null when the provider may have "
                    "minted it: then do not publish it again, the hub finds out",
                    "properties": {
                        "code": string(),
                        "message": string(),
                        "minted": nullable(boolean()),
                    },
                }
            ),
            _publication_error,
        ),
        Field(
            "links",
            _links({"self": "This publication", "dataset": "The dataset"}),
            lambda d: {
                "self": link("v2_publication", public_id=d.public_id),
                "dataset": link("v2_dataset", public_id=d.public_id),
            },
        ),
    ],
    "How the publication of a dataset stands: what POST .../publication starts",
)


# ── Transfers ────────────────────────────────────────────────────────────────


def _seen_recipient(pair) -> str | None:
    transfer, caller_id = pair
    seen = transfer.to_user_id_seen_by(caller_id)
    return None if seen is None else str(seen)


TransferV2 = Schema(
    "TransferV2",
    [
        Field("id", string("Its id, as text"), lambda p: str(p[0].id)),
        Field(
            "dataset",
            string("The public id of the version it offers, with its whole lineage"),
            lambda p: p[0].dataset.public_id,
        ),
        Field(
            "direction",
            string("incoming, offered to the caller; outgoing, offered by it"),
            lambda p: "incoming" if p[0].from_user_id != p[1] else "outgoing",
        ),
        Field(
            "from_user",
            string("The account that offers it"),
            lambda p: str(p[0].from_user_id),
        ),
        Field(
            "to_user",
            nullable(
                string(
                    "The account it is offered to. Null for its sender while an "
                    "offer to an email waits for an answer, so no answer says "
                    "whether the address has an account"
                )
            ),
            _seen_recipient,
        ),
        Field(
            "status",
            string(enum=["pending", "accepted", "declined", "cancelled"]),
            lambda p: p[0].status.value,
        ),
        Field("message", nullable(string()), lambda p: p[0].message),
        Field("created_at", date_time("In UTC"), lambda p: utc(p[0].created_at)),
        Field(
            "expires_at",
            _when("When an offer nobody answers lapses"),
            lambda p: utc(getattr(p[0], "expires_at", None)),
        ),
        Field(
            "resolved_at",
            _when("When it was answered or withdrawn"),
            lambda p: utc(p[0].resolved_at),
        ),
        Field(
            "links",
            _links({"self": "The transfer", "dataset": "The dataset it offers"}),
            lambda p: {
                "self": link("v2_transfer", transfer_id=p[0].id),
                "dataset": link("v2_dataset", public_id=p[0].dataset.public_id),
            },
        ),
    ],
    "An offer of a dataset's lineage to another account",
)


# ── What a request sends ─────────────────────────────────────────────────────

_METADATA = [
    In(
        "title",
        "str",
        "The title. Without it, the file's name",
        max_length=TITLE_MAX_LENGTH,
    ),
    In("description", "str", "The description, in Markdown"),
    In("tags", "list", "Its tags, a JSON array (or a comma separated text in a form)"),
    In(
        "publication_type",
        "str",
        "The kind of publication it comes with, by its value (article, book...)",
    ),
    In("publication_doi", "str", "The DOI or address of the paper it comes with"),
    In(
        "authors",
        "list",
        "The authors to credit, in their order, each with name (or given_name and "
        "family_name), affiliation and orcid; a JSON array, or the same array as "
        "the text of a form field. Sending them is the depositor's declaration "
        "that the co-authors know their name, affiliation and ORCID are published "
        "with the dataset",
        wrong_type="authors must be a JSON array of author objects.",
    ),
    In("anonymous", "bool", "true for a dataset that names no author"),
]

DraftInV2 = RequestSchema(
    "DraftInV2",
    [
        *_METADATA,
        In("file", "file", "The file the draft is made of"),
        In("filename", "str", "The name of the file sent as content"),
        In("content", "str", "The text of the file, when it is not sent as file"),
    ],
)

DatasetPatchV2 = RequestSchema(
    "DatasetPatchV2",
    [
        *_METADATA,
        In(
            "authors_declared",
            "bool",
            "The depositor's declaration that the co-authors know, for a credit "
            "that names someone else and did not have it",
        ),
    ],
)

PublishInV2 = RequestSchema(
    "PublishInV2",
    [
        In(
            "provider",
            "str",
            "The provider to publish through, when the hub has several "
            "(zenodo, local_publication)",
        ),
        In(
            "authors_declared",
            "bool",
            "The depositor's declaration that the co-authors know, for a draft "
            "carried over from version 2.12 that has none",
        ),
    ],
)

NewVersionInV2 = RequestSchema(
    "NewVersionInV2",
    [
        In("file", "file", "The file of the new version"),
        In(
            "replaces",
            "str",
            "The path in the dataset of the file it replaces, when that is not "
            "the uploaded file's own",
        ),
    ],
)

TransferInV2 = RequestSchema(
    "TransferInV2",
    [
        In("dataset", "str", "The public id of any version of the lineage to offer"),
        In("user_id", "int", "The account it is offered to, its id"),
        In("email", "str", "Its address, when its id is not known"),
        In(
            "message",
            "str",
            "A note for the receiving account",
            max_length=TRANSFER_MESSAGE_MAX_LENGTH,
        ),
    ],
)

TransferPatchV2 = RequestSchema(
    "TransferPatchV2",
    [
        In(
            "status",
            "str",
            "accepted or declined, by the account it is offered to; cancelled, by "
            "the one that offered it",
        ),
    ],
)
