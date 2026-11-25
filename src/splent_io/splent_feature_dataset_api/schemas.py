"""The shapes of API v1, each declared once (AP-2).

Every body a route of API v1 answers with is built here, from a schema, and
the same schema is what the route tells apidocs it answers (its ``openapi``
attribute, routes.py): the document and the answer cannot drift apart. The
model answers what a dataset is; what the API says of it is this module's,
so a column renamed in dataset changes no body.

A schema is versioned by its name. The ``V1`` ones are frozen (CO-1, the
policy in docs/versioning.md): a field keeps its name, its meaning and its
value, and a new one is only ever added. JSON objects are written with
their keys sorted, so where it is added does not change a byte of the
others. What v1 cannot fix without breaking a client waits for v2, whose
schemas will live beside these: ``created_at`` without its zone,
``download`` naming version 2.12's address, a draft's ``url`` and its
``/doi/None``.

What a request sends is declared the same way (the ``In`` schemas): its
fields, their types and the limits the columns they end in set. A body that
does not fit is refused 400 before anything is written, as v1 always
refused one, with ``code`` ``invalid_request`` and ``fields``, the problem
of each field, added.
"""

from __future__ import annotations

from functools import cached_property
from typing import Callable, NamedTuple

from flask import g, url_for

from splent_io.splent_feature_dataset import descriptions
from splent_io.splent_feature_dataset.creation import TITLE_MAX_LENGTH
from splent_io.splent_feature_dataset.sizes import human_size
from splent_io.splent_feature_dataset.urls import download_url, site_root

# ── JSON Schema, as the declarations write it ────────────────────────────────


def string(description: str = "", **more) -> dict:
    return {"type": "string", **_described(description), **more}


def integer(description: str = "", **more) -> dict:
    return {"type": "integer", **_described(description), **more}


def boolean(description: str = "", **more) -> dict:
    return {"type": "boolean", **_described(description), **more}


def array(items: dict, description: str = "", **more) -> dict:
    return {"type": "array", "items": items, **_described(description), **more}


def nullable(schema: dict) -> dict:
    """``schema``, or null."""
    kind = schema.get("type")
    if isinstance(kind, str):
        return {**schema, "type": [kind, "null"]}
    return {"anyOf": [schema, {"type": "null"}]}


def date_time(description: str = "") -> dict:
    return string(description, format="date-time")


def _described(description: str) -> dict:
    return {"description": description} if description else {}


def _caller_id() -> int | None:
    """The id of the account a call is made for, which a transfer names its
    recipient to as it may know it."""
    user = g.get("api_user")
    return getattr(user, "id", None)


def _iso(value) -> str | None:
    return value.isoformat() if value else None


# ── Schemas ──────────────────────────────────────────────────────────────────


class Field(NamedTuple):
    """One key of a body: its name, its JSON Schema and how its value is
    read, ``get(subject)``. ``optional``: left out when its value is None,
    as v1's file entries leave out a ``raw_url`` they have none of."""

    name: str
    schema: dict
    get: Callable
    optional: bool = False


class Schema:
    """A body of the API, named and versioned (``DatasetV1``).

    ``dump(obj)`` builds it from ``obj``; ``prepare(obj)``, when given, is
    what the fields read instead, for what several of them share (a
    dataset's files, read once). ``json_schema()`` is what apidocs shows.
    """

    def __init__(
        self,
        name: str,
        fields: list[Field],
        description: str = "",
        prepare: Callable | None = None,
    ):
        self.name = name
        self.fields = list(fields)
        self.description = description
        self.prepare = prepare

    def dump(self, obj) -> dict:
        subject = self.prepare(obj) if self.prepare else obj
        body = {}
        for field in self.fields:
            value = field.get(subject)
            if value is None and field.optional:
                continue
            body[field.name] = value
        return body

    def many(self, objects) -> list[dict]:
        return [self.dump(obj) for obj in objects]

    def extended(self, name: str, fields: list[Field], description: str = ""):
        """This schema with ``fields`` after its own, under another name."""
        return Schema(
            name,
            self.fields + list(fields),
            description or self.description,
            self.prepare,
        )

    def json_schema(self) -> dict:
        schema = {
            "title": self.name,
            "type": "object",
            "properties": {field.name: field.schema for field in self.fields},
            "required": [field.name for field in self.fields if not field.optional],
        }
        if self.description:
            schema["description"] = self.description
        return schema


def of(schema: Schema, description: str = "") -> dict:
    """``schema``'s JSON Schema, to nest in another or in an operation."""
    nested = schema.json_schema()
    if description:
        nested["description"] = description
    return nested


# ── What a dataset is made of ────────────────────────────────────────────────

AuthorV1 = Schema(
    "AuthorV1",
    [
        Field(
            "name",
            string("As credited: Family, Given, or the name as written"),
            lambda a: a.name,
        ),
        Field("affiliation", nullable(string()), lambda a: a.affiliation),
        Field("orcid", nullable(string("0000-0002-1825-0097")), lambda a: a.orcid),
        # Since dataset 0.9.0.
        Field("given_name", nullable(string()), lambda a: a.given_name),
        Field("family_name", nullable(string()), lambda a: a.family_name),
    ],
    "An author a dataset credits, in the order the credit names them",
)

FileV1 = Schema(
    "FileV1",
    [
        Field("id", integer(), lambda f: f.id),
        Field("name", string(), lambda f: f.name),
        Field("checksum", nullable(string()), lambda f: f.checksum),
        Field("size_in_bytes", integer(), lambda f: f.size),
        Field(
            "size_in_human_format", string("1.5 KB"), lambda f: f.get_formatted_size()
        ),
        Field(
            "url",
            string("Where the file is downloaded", format="uri"),
            lambda f: url_for("hubfile.download_file", file_id=f.id, _external=True),
        ),
    ],
    "A file of a dataset",
)


class _DatasetFacts:
    """What the fields of a dataset share, read once: its metadata, its
    files and their size."""

    def __init__(self, dataset):
        self.dataset = dataset
        self.meta = dataset.ds_meta_data

    @cached_property
    def files(self) -> list:
        return self.dataset.files()

    @cached_property
    def size(self) -> int:
        return sum(file.size for file in self.files)


def _pid_scheme(dataset) -> str | None:
    return dataset.pid_scheme or ("doi" if dataset.has_doi() else None)


DatasetV1 = Schema(
    "DatasetV1",
    [
        Field("title", string(maxLength=TITLE_MAX_LENGTH), lambda s: s.meta.title),
        Field("id", integer(), lambda s: s.dataset.id),
        Field(
            "created_at",
            nullable(
                date_time("When it was created, in UTC, written without the zone (v1)")
            ),
            lambda s: _iso(s.dataset.created_at),
        ),
        Field(
            "created_at_timestamp",
            integer("The same moment, in seconds since the epoch"),
            lambda s: int(s.dataset.created_at.timestamp()),
        ),
        Field(
            "description",
            nullable(
                string(
                    "HTML, as v1 always answered it: the description rendered "
                    "and cleaned, its Markdown or the HTML inherited from 2.12"
                )
            ),
            lambda s: str(s.meta.description_html),
        ),
        Field(
            "authors",
            array(of(AuthorV1), "Empty for an anonymous dataset"),
            lambda s: AuthorV1.many(s.dataset.public_authors()),
        ),
        Field(
            "publication_type",
            nullable(string()),
            lambda s: s.dataset.get_cleaned_publication_type(),
        ),
        Field(
            "publication_doi",
            nullable(string("The DOI of the paper it comes with")),
            lambda s: s.meta.publication_doi,
        ),
        Field(
            "dataset_doi",
            nullable(string("Its DOI, null for a draft")),
            lambda s: s.meta.dataset_doi,
        ),
        Field(
            "dataset_concept_doi",
            nullable(string("The DOI of every version, which resolves to the newest")),
            lambda s: s.meta.dataset_concept_doi,
        ),
        Field(
            "dataset_version",
            integer("1 for an original"),
            lambda s: s.dataset.dataset_version,
        ),
        Field(
            "dataset_origin_id",
            nullable(integer("The version it comes from")),
            lambda s: s.dataset.dataset_origin_id,
        ),
        Field("metadata_synced", nullable(boolean()), lambda s: s.meta.metadata_synced),
        Field(
            "tags",
            array(string()),
            lambda s: s.meta.tags.split(",") if s.meta.tags else [],
        ),
        Field(
            "url",
            string("Its landing page. A draft's names /doi/None (v1)", format="uri"),
            lambda s: s.dataset.landing_url(),
        ),
        Field(
            "download",
            string(
                "The download address of version 2.12, /dataset/download/<id> (v1)",
                format="uri",
            ),
            lambda s: download_url(s.dataset),
        ),
        Field(
            "zenodo",
            nullable(string("Its record at its provider", format="uri")),
            lambda s: s.dataset.record_url(),
        ),
        Field("files", array(of(FileV1)), lambda s: FileV1.many(s.files)),
        Field("files_count", integer(), lambda s: len(s.files)),
        Field("total_size_in_bytes", integer(), lambda s: s.size),
        Field("total_size_in_human_format", string(), lambda s: human_size(s.size)),
        # Since dataset 0.7.0: its lifecycle, and its identifier whatever its
        # scheme (F5-3).
        Field(
            "status",
            string(
                "draft, publishing, published, sync_pending, failed, submitted, approved or withdrawn"
            ),
            lambda s: s.dataset.get_status().value,
        ),
        Field(
            "provider",
            nullable(string("zenodo, local_publication")),
            lambda s: s.dataset.provider,
        ),
        Field(
            "pid",
            nullable(string("Its identifier, a DOI or the hub's own")),
            lambda s: s.dataset.get_pid(),
        ),
        Field(
            "pid_scheme",
            nullable(string("doi, or the hub's own scheme")),
            lambda s: _pid_scheme(s.dataset),
        ),
        Field(
            "landing_url",
            nullable(string("Its landing page, null for a draft", format="uri")),
            lambda s: s.dataset.landing_url() if s.dataset.is_synchronized() else None,
        ),
        # Since dataset 0.13.0 (D21): the description as its author wrote it.
        Field(
            "description_markdown",
            nullable(
                string(
                    "The Markdown its author wrote, null for a description "
                    "inherited from version 2.12 as HTML. A client that shows "
                    "it renders and cleans it, as the hub does"
                )
            ),
            lambda s: s.meta.description_markdown,
        ),
        Field(
            "description_format",
            string("markdown, or html_legacy", enum=["markdown", "html_legacy"]),
            lambda s: descriptions.of(s.meta)[1],
        ),
    ],
    "A dataset, as the list and the detail answer it",
    prepare=_DatasetFacts,
)

OwnDatasetV1 = DatasetV1.extended(
    "OwnDatasetV1",
    [
        Field(
            "visibility",
            string("public, anonymous or private"),
            lambda s: s.dataset.visibility,
        ),
    ],
    "One of the token owner's datasets that is not public yet",
)

SummaryV1 = Schema(
    "SummaryV1",
    [
        Field("id", integer(), lambda d: d.id),
        Field("title", string(), lambda d: d.name()),
        Field("description", nullable(string()), lambda d: d.description()),
        Field(
            "publication_type",
            nullable(string()),
            lambda d: d.get_cleaned_publication_type(),
        ),
        Field("files_count", integer(), lambda d: d.get_files_count()),
        Field("total_size_in_bytes", integer(), lambda d: d.get_file_total_size()),
        Field(
            "total_size_human", string(), lambda d: d.get_file_total_size_for_human()
        ),
        Field("doi", nullable(string()), lambda d: d.ds_meta_data.dataset_doi),
        Field("created_at", date_time(), lambda d: d.created_at.isoformat()),
    ],
    "A dataset in a few words",
)


def _raw_url(dataset, hubfile) -> str | None:
    """The public raw address of a file: /doi/<doi>/files/raw/<name>/ when
    its dataset has a DOI, hubfile's /hubfiles/raw/<id>/<name> when it is
    published under an identifier that is no DOI, none for a draft."""
    doi = dataset.ds_meta_data.dataset_doi
    if doi:
        return f"{site_root()}/doi/{doi}/files/raw/{hubfile.name}/"
    if dataset.is_synchronized():
        return f"{site_root()}/hubfiles/raw/{hubfile.id}/{hubfile.name}"
    return None


PublicFileV1 = Schema(
    "PublicFileV1",
    [
        Field("name", string(), lambda pair: pair[1].name),
        Field(
            "raw_url",
            string(
                "Its public raw address, for a published dataset only", format="uri"
            ),
            lambda pair: _raw_url(*pair),
            optional=True,
        ),
    ],
    "A file of a dataset, by the address anyone reads it at",
)


def public_files(dataset) -> list[dict]:
    return PublicFileV1.many((dataset, hubfile) for hubfile in dataset.files())


PublishedV1 = Schema(
    "PublishedV1",
    [
        Field("message", string(), lambda pair: pair[1]),
        Field("dataset_id", integer(), lambda pair: pair[0].id),
        Field(
            "doi",
            nullable(string("The DOI, null for an identifier of the hub's own")),
            lambda pair: pair[0].ds_meta_data.dataset_doi,
        ),
        Field(
            "concept_doi",
            nullable(string("The DOI of every version, which resolves to the newest")),
            lambda pair: pair[0].ds_meta_data.dataset_concept_doi,
        ),
        Field(
            "deposition_id",
            nullable(integer()),
            lambda pair: pair[0].deposition_id(),
        ),
        Field("files", array(of(PublicFileV1)), lambda pair: public_files(pair[0])),
        # Since dataset 0.7.0.
        Field("pid", nullable(string()), lambda pair: pair[0].get_pid()),
        Field("pid_scheme", nullable(string()), lambda pair: _pid_scheme(pair[0])),
        Field("provider", nullable(string()), lambda pair: pair[0].provider),
        Field("landing_url", string(format="uri"), lambda pair: pair[0].landing_url()),
    ],
    "What publish answers for a dataset it published, with the identifier it was minted under",
)


def published(dataset, message: str = "Dataset published successfully.") -> dict:
    return PublishedV1.dump((dataset, message))


NewVersionV1 = Schema(
    "NewVersionV1",
    [
        Field("message", string(), lambda v: "New version published."),
        Field("dataset_id", integer(), lambda v: v.id),
        Field("doi", nullable(string()), lambda v: v.ds_meta_data.dataset_doi),
        Field(
            "concept_doi",
            nullable(string("The same for every version of the dataset")),
            lambda v: v.ds_meta_data.dataset_concept_doi,
        ),
        Field("version", integer(), lambda v: v.dataset_version),
        Field("files", array(of(PublicFileV1)), lambda v: public_files(v)),
        Field("pid", nullable(string()), lambda v: v.get_pid()),
        Field("pid_scheme", nullable(string()), lambda v: _pid_scheme(v)),
        Field("provider", nullable(string()), lambda v: v.provider),
        Field("landing_url", string(format="uri"), lambda v: v.landing_url()),
    ],
    "The version new-version published",
)


DraftV1 = Schema(
    "DraftV1",
    [
        Field("message", string(), lambda d: "Dataset draft created successfully."),
        Field("dataset_id", integer(), lambda d: d.id),
        Field(
            "feature_models_created",
            integer("The UVL models of the draft (uvl's), 0 without the UVL layer"),
            lambda d: len(getattr(d, "feature_models", None) or []),
        ),
        Field(
            "files_created",
            integer("The files of the draft, whatever their kind"),
            lambda d: len(d.files()),
        ),
        Field(
            "authors",
            array(of(AuthorV1)),
            lambda d: AuthorV1.many(d.ds_meta_data.authors),
        ),
        Field(
            "edit_url",
            string("Where its owner edits it, on the web", format="uri"),
            lambda d: url_for("dataset.edit_metadata", dataset_id=d.id, _external=True),
        ),
        Field(
            "view_url",
            string("Where its owner sees it, on the web", format="uri"),
            lambda d: url_for(
                "dataset.get_unsynchronized_dataset", dataset_id=d.id, _external=True
            ),
        ),
        Field(
            "list_url",
            string("The owner's datasets, on the web", format="uri"),
            lambda d: url_for("dataset.list_dataset", _external=True),
        ),
    ],
    "The draft an upload made",
)


# ── Versions ─────────────────────────────────────────────────────────────────


def latest_of(lineage: list):
    """The version a client is sent to: the newest published one, or the
    newest at all when none is. The last of the lineage alone would send
    clients to a version whose publication failed, with a null DOI."""
    published_versions = [d for d in lineage if d.ds_meta_data.dataset_doi]
    return (published_versions or lineage)[-1]


LatestV1 = Schema(
    "LatestV1",
    [
        Field("dataset_id", integer(), lambda d: d.id),
        Field("version", integer(), lambda d: d.dataset_version),
        Field("doi", nullable(string()), lambda d: d.ds_meta_data.dataset_doi),
    ],
    "The version a client should be sent to: the newest published one",
)

VersionEntryV1 = Schema(
    "VersionEntryV1",
    [
        Field("dataset_id", integer(), lambda pair: pair[0].id),
        Field("version", integer(), lambda pair: pair[0].dataset_version),
        Field("doi", nullable(string()), lambda pair: pair[0].ds_meta_data.dataset_doi),
        Field(
            "publication_date",
            nullable(date_time("When the version was made, null while it has no DOI")),
            lambda pair: _iso(pair[0].created_at)
            if pair[0].ds_meta_data.dataset_doi
            else None,
        ),
        Field(
            "created_at", nullable(date_time()), lambda pair: _iso(pair[0].created_at)
        ),
        Field("is_latest", boolean(), lambda pair: pair[0].id == pair[1]),
    ],
    "One version of a lineage",
)


class _Lineage:
    def __init__(self, lineage: list):
        self.versions = list(lineage)
        self.latest = latest_of(self.versions)


def _concept_doi(lineage: _Lineage) -> str | None:
    return next(
        (
            d.ds_meta_data.dataset_concept_doi
            for d in lineage.versions
            if d.ds_meta_data.dataset_concept_doi
        ),
        None,
    )


LineageV1 = Schema(
    "LineageV1",
    [
        Field("concept_doi", nullable(string()), _concept_doi),
        Field("total_versions", integer(), lambda lin: len(lin.versions)),
        Field("latest", of(LatestV1), lambda lin: LatestV1.dump(lin.latest)),
        Field(
            "versions",
            array(of(VersionEntryV1), "Oldest first"),
            lambda lin: VersionEntryV1.many((d, lin.latest.id) for d in lin.versions),
        ),
    ],
    "Every version of a dataset the caller may read, oldest first",
    prepare=_Lineage,
)


def lineage(versions: list) -> dict:
    return LineageV1.dump(versions)


DatasetByDoiV1 = Schema(
    "DatasetByDoiV1",
    [
        Field("dataset_id", integer(), lambda pair: pair[0].id),
        Field("doi", nullable(string()), lambda pair: pair[0].ds_meta_data.dataset_doi),
        Field("title", string(), lambda pair: pair[0].ds_meta_data.title),
        Field("files", array(of(PublicFileV1)), lambda pair: public_files(pair[0])),
        # After the keys 2.12 had, in this order: additive only.
        Field("concept_doi", nullable(string()), lambda pair: pair[1]["concept_doi"]),
        Field("version", integer(), lambda pair: pair[0].dataset_version),
        Field("total_versions", integer(), lambda pair: pair[1]["total_versions"]),
        Field(
            "is_latest",
            boolean(),
            lambda pair: pair[0].id == pair[1]["latest"]["dataset_id"],
        ),
        Field("latest", of(LatestV1), lambda pair: pair[1]["latest"]),
        Field(
            "versions_url",
            string(format="uri"),
            lambda pair: url_for(
                "dataset_api.api_dataset_versions",
                dataset_id=pair[0].id,
                _external=True,
            ),
        ),
    ],
    "The dataset a DOI names, and where it stands in its lineage",
)


# ── Transfers ────────────────────────────────────────────────────────────────

TransferV1 = Schema(
    "TransferV1",
    [
        Field("transfer_id", integer(), lambda t: t.id),
        Field("dataset_id", integer(), lambda t: t.dataset_id),
        Field("from_user_id", integer(), lambda t: t.from_user_id),
        Field(
            "to_user_id",
            nullable(
                integer(
                    "The account it was offered to. Null for its sender while an "
                    "offer to an email waits for an answer, so no answer says "
                    "whether the address has an account (DL-17)"
                )
            ),
            lambda t: t.to_user_id_seen_by(_caller_id()),
        ),
        Field(
            "status",
            nullable(string("pending, accepted, declined or cancelled")),
            lambda t: t.status.value if t.status else None,
        ),
        Field("message", nullable(string()), lambda t: t.message),
        Field("created_at", nullable(date_time()), lambda t: _iso(t.created_at)),
        Field("resolved_at", nullable(date_time()), lambda t: _iso(t.resolved_at)),
    ],
    "An offer of a dataset lineage to another account",
)

TransferListV1 = Schema(
    "TransferListV1",
    [
        Field("incoming", array(of(TransferV1)), lambda pair: TransferV1.many(pair[0])),
        Field("outgoing", array(of(TransferV1)), lambda pair: TransferV1.many(pair[1])),
    ],
    "The transfers an account sent and received, newest first",
)


# ── Errors and the deprecated metadata ───────────────────────────────────────

ErrorV1 = {
    "title": "ErrorV1",
    "type": "object",
    "required": ["error"],
    "properties": {
        "error": string("What went wrong, for a person"),
        "code": string("What went wrong, for a program, when v1 says it"),
        "fields": {
            "type": "object",
            "additionalProperties": string(),
            "description": "The problem of each field of a request that does not fit",
        },
    },
}

FileMetadataV1 = Schema(
    "FileMetadataV1",
    [
        Field("title", string(), lambda m: m.title),
        Field("description", nullable(string()), lambda m: m.description),
        Field("tags", array(string()), lambda m: m.tags.split(",") if m.tags else []),
        Field("publication_type", string(), lambda m: m.publication_type.name),
        Field("uvl_version", nullable(string()), lambda m: m.uvl_version),
        Field("publication_doi", nullable(string()), lambda m: m.publication_doi),
        Field(
            "authors", array(of(AuthorV1)), lambda m: [a.to_dict() for a in m.authors]
        ),
    ],
    "The metadata of a file's feature model, which no feature keeps any more",
)


# ── What a request sends ─────────────────────────────────────────────────────


class FieldErrors(ValueError):
    """A request whose fields do not fit: ``errors`` by field name, the
    first message as the error a person reads."""

    def __init__(self, errors: dict[str, str]):
        self.errors = dict(errors)
        super().__init__(next(iter(self.errors.values())))


class In(NamedTuple):
    """One field a request may send, as a form field or a key of a JSON
    body: its name, its type (``str``, ``int``, ``bool``, ``list``, a file),
    the most characters a text may have, and the message v1 gives a value
    of the wrong type."""

    name: str
    type: str
    description: str = ""
    max_length: int | None = None
    wrong_type: str = ""
    aliases: tuple[str, ...] = ()

    def json_schema(self) -> dict:
        schema = {
            "str": string(),
            "int": integer(),
            "bool": boolean(),
            "list": array({}),
            "file": string(format="binary"),
        }[self.type]
        if self.max_length:
            schema["maxLength"] = self.max_length
        if self.description:
            schema["description"] = self.description
        return schema


#: The longest note of an offer: its column's, dataset_transfer's
#: MESSAGE_LENGTH, as version 2.12 kept it. A literal, so the schemas import
#: in a product without dataset_transfer.
TRANSFER_MESSAGE_MAX_LENGTH = 500


class RequestSchema:
    """The fields a request sends (see In). ``read(request)`` answers them
    by name, from the JSON body first and the form after, or raises
    FieldErrors; a field left out is None."""

    def __init__(self, name: str, fields: list[In]):
        self.name = name
        self.fields = list(fields)

    def read(self, request) -> dict:
        payload = request.get_json(silent=True) if request.is_json else None
        payload = payload if isinstance(payload, dict) else {}
        values, errors = {}, {}
        for field in self.fields:
            if field.type == "file":
                # A part with no file name holds no file, and the alias is
                # tried next.
                upload = None
                for name in (field.name, *field.aliases):
                    upload = request.files.get(name)
                    if upload:
                        break
                values[field.name] = upload or None
                continue
            value = payload.get(field.name)
            if value is None:
                value = request.form.get(field.name)
            if field.type == "int" and value == "":
                # An empty form field sends no number: the field is left out.
                value = None
            values[field.name] = value
            problem = _problem(field, value)
            if problem:
                errors[field.name] = problem
        if errors:
            raise FieldErrors(errors)
        return values

    def openapi_body(self, json: bool = True) -> dict:
        """The requestBody apidocs shows: a multipart form, and a JSON body
        of the same fields but the files when ``json``."""
        properties = {field.name: field.json_schema() for field in self.fields}
        content = {
            "multipart/form-data": {
                "schema": {
                    "title": self.name,
                    "type": "object",
                    "properties": properties,
                }
            }
        }
        if json:
            content["application/json"] = {
                "schema": {
                    "title": self.name,
                    "type": "object",
                    "properties": {
                        name: schema
                        for name, schema in properties.items()
                        if schema.get("format") != "binary"
                    },
                }
            }
        return {"content": content}


def _problem(field: In, value) -> str | None:
    """What is wrong with ``value`` for ``field``, or None. A form sends
    text alone, so only a JSON body can send a value of another type."""
    if value is None:
        return None
    wrong = field.wrong_type or f"{field.name} must be a {_TYPE_NAMES[field.type]}."
    if field.type == "str":
        if not isinstance(value, str):
            return wrong
        if field.max_length and len(value) > field.max_length:
            return f"{field.name} is longer than the {field.max_length} characters it may have."
    elif field.type == "int":
        if isinstance(value, bool) or not (
            isinstance(value, int)
            or (isinstance(value, str) and value.strip().lstrip("+-").isdigit())
        ):
            return wrong
    elif field.type == "list":
        if not isinstance(value, (list, str)):
            return wrong
    return None


_TYPE_NAMES = {
    "str": "string",
    "int": "whole number",
    "bool": "boolean",
    "list": "list",
}


UploadV1 = RequestSchema(
    "UploadV1",
    [
        In(
            "title",
            "str",
            "Draft title. Without it, the file's name",
            wrong_type="title must be a string.",
        ),
        In(
            "description",
            "str",
            "Optional draft description, HTML as a client of version 2.12 sends "
            "it: cleaned, and kept as inherited HTML",
            wrong_type="description must be a string.",
        ),
        In(
            "description_markdown",
            "str",
            "Optional draft description in Markdown (D21), which wins over "
            "description when both come",
            wrong_type="description_markdown must be a string.",
        ),
        In(
            "filename",
            "str",
            "Original file name",
            wrong_type="filename must be a string.",
        ),
        In(
            "uvl_file",
            "file",
            "The file to import, a UVL model on a hub with the UVL layer (also "
            "taken as file)",
            aliases=("file",),
        ),
        In(
            "uvl_content",
            "str",
            "Raw model text when no file is sent, on a hub with the UVL layer",
            wrong_type="uvl_content must be a string.",
        ),
        In(
            "content",
            "str",
            "Raw text of the file when no file is sent, named by filename (the "
            "model's on a hub with the UVL layer)",
            wrong_type="content must be a string.",
        ),
        In(
            "authors",
            "list",
            "The authors to credit, in their order, each with name (or given_name "
            "and family_name), affiliation and orcid; a JSON array, or the same array "
            "as the text of a form field. Without it, the account's own profile",
            wrong_type="The authors field must be a JSON array of author objects.",
        ),
    ],
)

TransferInV1 = RequestSchema(
    "TransferInV1",
    [
        In(
            "user_id",
            "int",
            "The account the dataset is offered to",
            wrong_type="user_id must be an integer.",
        ),
        In(
            "email",
            "str",
            "Its address, when user_id is not known",
            wrong_type="email must be a string.",
        ),
        In(
            "message",
            "str",
            "A note for the receiving account",
            max_length=TRANSFER_MESSAGE_MAX_LENGTH,
            wrong_type="message must be a string.",
        ),
    ],
)

PublishInV1 = RequestSchema(
    "PublishInV1",
    [
        In(
            "provider",
            "str",
            "The provider to publish through, when the hub has several (zenodo, local_publication)",
        ),
        In(
            "authors_declared",
            "bool",
            "The depositor's declaration that the co-authors know their name, affiliation "
            "and ORCID are published, for a draft carried over from version 2.12 that has none",
        ),
    ],
)

NewVersionInV1 = RequestSchema(
    "NewVersionInV1",
    [
        In("file", "file", "The model of the new version"),
        In(
            "replaces",
            "str",
            "The path in the dataset of the file it replaces, when that is not the uploaded file's own",
        ),
    ],
)
