"""API v2's datasets: /api/v2/datasets, one of them, its lineage and its
ZIP, and /api/v2/me/datasets.

- ``GET /datasets`` lists what anyone may read, filtered by name (``tag``,
  ``publication_type``, ``published_after``...) and in the order ``sort``
  asks for, a page at a time. ``GET /me/datasets`` lists the caller's own,
  drafts too. It is here and not in apikeys, beside /me, because it lists
  datasets: apikeys knows no dataset.
- ``POST /datasets`` makes a draft of one file, as v1's upload does, with
  the metadata of the upload form; ``PATCH`` changes the metadata of a
  draft, and ``DELETE`` deletes one.
- ``GET .../versions`` is the lineage, ``POST .../versions`` publishes a new
  version, the publication's way (publication.py).
- ``GET .../archive`` is its files in one ZIP, in the formats ``formats``
  names.
"""

import logging
import os
import shutil
from datetime import datetime, timezone

from flask import g, jsonify, make_response, request, send_file
from splent_framework.api import Problem, conditional, page_answer
from splent_framework.db import db
from splent_framework.services.service_locator import service_proxy
from sqlalchemy import func
from sqlalchemy.orm import selectinload
from werkzeug.datastructures import MultiDict

from splent_io.splent_feature_dataset import authors as author_rules
from splent_io.splent_feature_dataset import credits, descriptions, downloads
from splent_io.splent_feature_dataset.access import DatasetAccessPolicy
from splent_io.splent_feature_dataset.authors import authors_from_request
from splent_io.splent_feature_dataset.creation import (
    CreateDataset,
    DatasetDraft,
    FileRefused,
)
from splent_io.splent_feature_dataset.editing import CONFIRM_NAMED_FIELD
from splent_io.splent_feature_dataset.errors import (
    DatasetMetadataValidationError,
    DatasetStateError,
)
from splent_io.splent_feature_dataset.models import (
    DataSet,
    DatasetStatus,
    DSMetaData,
    PublicationType,
)
from splent_io.splent_feature_dataset_api import dataset_api_bp
from splent_io.splent_feature_dataset_api.schemas import of
from splent_io.splent_feature_dataset_api.scopes import DELETE, PUBLISH, READ, WRITE
from splent_io.splent_feature_dataset_api.trail import trailed
from splent_io.splent_feature_dataset_api.v2 import PREFIX
from splent_io.splent_feature_dataset_api.v2 import docs as d
from splent_io.splent_feature_dataset_api.v2.resource import (
    DATASET,
    DATASET_BY_DOI,
    OWNER,
    api_v2,
    fields_of,
    keyset_page,
    once,
    payload,
    private,
    readable_clause,
    restricted_ids,
    sort_of,
    vary,
)
from splent_io.splent_feature_dataset_api.v2.schemas import (
    STATUSES,
    DatasetPatchV2,
    DatasetV2,
    DraftInV2,
    link,
)

logger = logging.getLogger(__name__)

commands = service_proxy("DatasetCommands")

YES = ("1", "true", "yes", "on")


# ── What the bodies read ─────────────────────────────────────────────────────


def hubfile_model():
    """hubfile's Hubfile, the files of a dataset (DataSet.hubfiles), or
    None in a product without it."""
    relation = getattr(DataSet, "hubfiles", None)
    return relation.property.mapper.class_ if relation is not None else None


def totals_of(datasets) -> dict:
    """``{dataset id: (files, bytes)}`` of ``datasets``, in one query."""
    ids = [dataset.id for dataset in datasets]
    model = hubfile_model()
    if not ids or model is None:
        return {}
    rows = (
        db.session.query(
            model.dataset_id,
            func.count(model.id),
            func.coalesce(func.sum(model.size), 0),
        )
        .filter(model.dataset_id.in_(ids))
        .group_by(model.dataset_id)
    )
    return {dataset_id: (int(count), int(size)) for dataset_id, count, size in rows}


def dumped(datasets) -> list[dict]:
    totals = totals_of(datasets)
    return DatasetV2.many((dataset, totals) for dataset in datasets)


def dump(dataset) -> dict:
    return dumped([dataset])[0]


def with_what_v2_reads(query):
    """Load what the bodies read with the page, not row by row."""
    return query.options(
        selectinload(DataSet.ds_meta_data).selectinload(DSMetaData.authors),
        selectinload(DataSet.dataset_origin),
    )


def _yes(value) -> bool:
    return value is True or str(value or "").strip().lower() in YES


def _tags(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [tag for tag in value.split(",")]
    return [str(tag) for tag in value]


def _moment(name: str):
    """The query parameter ``name``, a date or a moment in ISO 8601, as
    the columns hold it (naive UTC); None when it is not sent."""
    raw = (request.args.get(name) or "").strip()
    if not raw:
        return None
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        message = "A date or a moment in ISO 8601, such as 2026-01-31."
        raise Problem(400, "invalid_parameter", message, errors={name: message})
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    return moment


def _publication_type(raw: str | None):
    try:
        return PublicationType(raw)
    except ValueError:
        message = "One of: " + ", ".join(kind.value for kind in PublicationType)
        raise Problem(
            400, "invalid_parameter", message, errors={"publication_type": message}
        ) from None


# ── The list ─────────────────────────────────────────────────────────────────

#: What GET /datasets orders by.
PUBLIC_SORTS = {
    "published_at": DataSet.published_at,
    "created_at": DataSet.created_at,
    "updated_at": DataSet.updated_at,
    "title": DSMetaData.title,
}


@dataset_api_bp.route(f"{PREFIX}/datasets", methods=["GET"])
@api_v2(READ, public=True)
def v2_datasets():
    """List the published datasets."""
    query = DataSet.query.join(DataSet.ds_meta_data).filter(
        DatasetAccessPolicy.public_clause()
    )
    for tag in request.args.getlist("tag"):
        tag = " ".join(tag.split())
        if tag:
            # Tags are kept comma separated: one is a whole item of the list.
            listed = func.concat(",", func.replace(DSMetaData.tags, ", ", ","), ",")
            query = query.filter(listed.contains(f",{tag},", autoescape=True))
    kind = request.args.get("publication_type")
    if kind:
        query = query.filter(DSMetaData.publication_type == _publication_type(kind))
    for name, compare in (
        ("published_after", lambda column, moment: column >= moment),
        ("published_before", lambda column, moment: column < moment),
    ):
        moment = _moment(name)
        if moment is not None:
            query = query.filter(compare(DataSet.published_at, moment))
    for name, column in (
        ("doi", DSMetaData.dataset_doi),
        ("concept_doi", DSMetaData.dataset_concept_doi),
        ("provider", DataSet.provider),
    ):
        value = (request.args.get(name) or "").strip()
        if value:
            query = query.filter(column == value)
    order = sort_of(PUBLIC_SORTS, "-published_at", DataSet.public_id)
    page = keyset_page(with_what_v2_reads(query), order)
    return vary(conditional(page_answer(dumped(page.items), page)))


v2_datasets.openapi = d.operation(
    "List the published datasets",
    scope=READ,
    public=True,
    description="""What anyone may read, newest published first unless sort
    says otherwise, a page at a time. The caller's own drafts are
    /api/v2/me/datasets.""",
    parameters=[
        d.query("tag", "Only those with this tag; repeat it for all of several"),
        d.query("publication_type", "Only those of this kind (article, book...)"),
        d.query(
            "published_after",
            "Only those published from this date or moment on (ISO 8601)",
        ),
        d.query("published_before", "Only those published before it (ISO 8601)"),
        d.query("doi", "Only the one with this DOI"),
        d.query("concept_doi", "Only the versions that share this concept DOI"),
        d.query("provider", "Only those published through it (zenodo...)"),
        d.query(
            "sort",
            "published_at, created_at, updated_at or title, comma separated, each "
            "with a minus in front for the other way. -published_at by default",
        ),
        *d.PAGE,
    ],
    responses={
        200: ("A page of datasets", d.page_of("DatasetPageV2", of(DatasetV2))),
        304: "The page has not changed since the ETag in If-None-Match",
        400: "A filter, sort or page parameter that does not fit (invalid_parameter, "
        "invalid_cursor), named under errors",
        **d.PUBLIC_REFUSALS,
    },
)


@dataset_api_bp.route(f"{PREFIX}/me/datasets", methods=["GET"])
@api_v2(READ)
def v2_my_datasets():
    """List the datasets of the token's owner."""
    query = DataSet.query.join(DataSet.ds_meta_data).filter(
        DataSet.user_id == g.api_user.id,
        DataSet.status != DatasetStatus.WITHDRAWN.value,
    )
    status = (request.args.get("status") or "").strip()
    if status:
        if status not in STATUSES:
            message = "One of: " + ", ".join(STATUSES)
            raise Problem(400, "invalid_parameter", message, errors={"status": message})
        query = query.filter(DataSet.status == status)
    ids = restricted_ids()
    if ids is not None:
        query = query.filter(DataSet.lineage_root_id.in_(sorted(ids)))
    order = sort_of(
        {
            "created_at": DataSet.created_at,
            "updated_at": DataSet.updated_at,
            "title": DSMetaData.title,
        },
        "-created_at",
        DataSet.public_id,
    )
    page = keyset_page(with_what_v2_reads(query), order)
    return vary(conditional(page_answer(dumped(page.items), page), private=True))


v2_my_datasets.openapi = d.operation(
    "List the datasets of the token's owner",
    scope=READ,
    description="""Its drafts, publications under way, failed and published
    ones, newest first unless sort says otherwise. A token limited to some
    datasets lists those.""",
    parameters=[
        d.query("status", "Only those in this status: draft, published..."),
        d.query(
            "sort",
            "created_at, updated_at or title, comma separated, each with a minus "
            "in front for the other way. -created_at by default",
        ),
        *d.PAGE,
    ],
    responses={
        200: ("A page of datasets", d.page_of("OwnDatasetPageV2", of(DatasetV2))),
        304: "The page has not changed since the ETag in If-None-Match",
        400: d.BAD_PAGE + ", or an unknown status or sort",
        **d.TOKEN_REFUSALS,
    },
)


# ── A draft ──────────────────────────────────────────────────────────────────


@dataset_api_bp.route(f"{PREFIX}/datasets", methods=["POST"])
@trailed("upload")
@api_v2(WRITE, creates=True)
def v2_create_dataset():
    """Create a draft dataset from a file."""
    return once(g.api_user, lambda resumed: _create(g.api_user))


def _the_file(values) -> tuple[str, bytes]:
    """The name and bytes of the file the request sends: ``file``, or the
    text ``content`` named by ``filename``."""
    uploaded = values["file"]
    if uploaded:
        filename, content = uploaded.filename or values["filename"], uploaded.read()
    elif values["content"] is not None:
        filename, content = values["filename"], values["content"].encode("utf-8")
        if not filename:
            message = "Name the file the content is with filename."
            raise Problem(400, "invalid_request", message, errors={"filename": message})
    else:
        message = "Send the file as file, or its text as content with its filename."
        raise Problem(400, "invalid_request", message, errors={"file": message})
    name = os.path.basename((filename or "").replace("\\", "/")).strip()
    if not name:
        message = "The file has no name."
        raise Problem(400, "invalid_request", message, errors={"filename": message})
    return name, content


def _create(user):
    values = fields_of(DraftInV2)
    name, content = _the_file(values)
    title = values["title"]
    if not title:
        title = os.path.splitext(name)[0].replace("_", " ").strip() or "Imported file"
    try:
        # Sending authors is the depositor's declaration that the co-authors
        # know (credits.py); without them, the account's profile is credited.
        authors = authors_from_request(payload(), request.form)
        declared = authors is not None
        if authors is None:
            author = author_rules.profile_author(getattr(user, "profile", None))
            authors = [author] if author else []
        draft = DatasetDraft.build(
            title=title,
            description=values["description"] or "",
            publication_type=values["publication_type"] or None,
            publication_doi=values["publication_doi"] or "",
            tags=_tags(values["tags"]),
            authors=authors,
            dataset_type="anonymous" if _yes(values["anonymous"]) else "draft",
            max_authors=author_rules.MAX_API_AUTHORS,
            depositor=user,
            declared=declared,
        )
        dataset = CreateDataset().from_content(
            user, draft, name, content, api_publisher=user
        )
    except FileRefused as exc:
        raise Problem(exc.status, "file_refused", str(exc)) from None
    except DatasetMetadataValidationError as exc:
        raise Problem(422, "invalid_metadata", str(exc)) from None
    g.api_target_id = dataset.id
    response = jsonify(dump(dataset))
    response.status_code = 201
    response.headers["Location"] = link("v2_dataset", public_id=dataset.public_id)
    return response


v2_create_dataset.openapi = d.operation(
    "Create a draft dataset from a file",
    scope=WRITE,
    description="""Takes one file, as a multipart part (file) or as text
    (content, with its filename), and the metadata of the draft, as form
    fields or a JSON body. The file is checked as every file that comes in
    is: its type, its size and its type's check. Nothing is published: a
    draft is published with POST .../publication. A token limited to some
    datasets cannot make another one.""",
    parameters=[d.IDEMPOTENCY_KEY],
    body=DraftInV2.openapi_body(),
    responses={
        201: ("The draft, with Location", of(DatasetV2)),
        400: "A field of the wrong type, or no file (invalid_request), or a file "
        "the hub does not take (file_refused)",
        413: "A file bigger than its type takes (file_refused)",
        422: "Metadata that does not fit (invalid_metadata), or "
        + d.IDEMPOTENCY_REFUSALS[422],
        409: d.IDEMPOTENCY_REFUSALS[409],
        **d.TOKEN_REFUSALS,
    },
)


@dataset_api_bp.route(f"{PREFIX}/datasets/<public_id>", methods=["GET"])
@api_v2(READ, DATASET, public=True)
def v2_dataset(dataset):
    """Get a dataset."""
    public = DatasetAccessPolicy.is_public(dataset)
    return vary(conditional(jsonify(dump(dataset)), private=not public))


v2_dataset.openapi = d.operation(
    "Get a dataset",
    scope=READ,
    public=True,
    parameters=[d.PUBLIC_ID],
    responses={
        200: ("The dataset", of(DatasetV2)),
        304: "It has not changed since the ETag in If-None-Match",
        404: "No such dataset, or one the caller may not read (not_found)",
        **d.PUBLIC_REFUSALS,
    },
)


def _patch_form(dataset, values: dict, sent: dict) -> MultiDict:
    """The edit form update_metadata reads, from the dataset as it is and
    what the request changes: a field left out keeps its value."""
    meta = dataset.ds_meta_data
    form = MultiDict()
    form["title"] = values["title"] if "title" in sent else meta.title
    if "description" in sent:
        form["description"] = values["description"] or ""
    else:
        # Sent back as it is, an inherited HTML description stays HTML.
        form["description"] = descriptions.of(meta)[0]
    form["publication_doi"] = (
        values["publication_doi"] or ""
        if "publication_doi" in sent
        else meta.publication_doi or ""
    )
    if "publication_type" in sent:
        kind = values["publication_type"] or ""
        if kind and kind not in {member.value for member in PublicationType}:
            raise DatasetMetadataValidationError(f"Unknown publication type: {kind}.")
        form["publication_type"] = kind
    elif meta.publication_type:
        form["publication_type"] = meta.publication_type.value
    tags = _tags(values["tags"]) if "tags" in sent else _tags(meta.tags)
    for tag in tags:
        form.add("tags[]", tag)
    if "anonymous" in sent:
        form["dataset_type"] = "anonymous" if _yes(values["anonymous"]) else "draft"
        # Sending it is the request to name the authors of an anonymous draft.
        form[CONFIRM_NAMED_FIELD] = "true"
    if "authors" in sent:
        authors = authors_from_request(sent, None) or []
        if not isinstance(authors, list):
            raise DatasetMetadataValidationError(
                "The authors field must be a JSON array of author objects."
            )
        for index, author in enumerate(authors):
            if not isinstance(author, dict):
                raise DatasetMetadataValidationError(
                    "The authors field must be a JSON array of author objects."
                )
            for field in ("name", "given_name", "family_name", "affiliation", "orcid"):
                form[f"authors[{index}][{field}]"] = author.get(field) or ""
    if _yes(values.get("authors_declared")):
        form[credits.DECLARATION_FIELD] = "true"
    return form


@dataset_api_bp.route(f"{PREFIX}/datasets/<public_id>", methods=["PATCH"])
@trailed("update")
@api_v2(WRITE, DATASET, OWNER)
def v2_update_dataset(dataset):
    """Change the metadata of a draft."""
    if dataset.is_synchronized() or not DatasetAccessPolicy().can_write(
        dataset, g.api_user
    ):
        raise Problem(
            409,
            "not_a_draft",
            f"Only a draft changes here: this one is {dataset.get_status().value}.",
        )
    sent = payload()
    if not sent:
        message = "Send the fields to change as a JSON object."
        raise Problem(400, "invalid_request", message)
    values = fields_of(DatasetPatchV2)
    try:
        commands.update_metadata(
            dataset, _patch_form(dataset, values, sent), g.api_user
        )
    except DatasetStateError as exc:
        raise Problem(409, "invalid_state", str(exc)) from None
    except DatasetMetadataValidationError as exc:
        raise Problem(422, "invalid_metadata", str(exc)) from None
    return jsonify(dump(dataset))


v2_update_dataset.openapi = d.operation(
    "Change the metadata of a draft",
    scope=WRITE,
    description="""A JSON object of the fields to change; a field left out
    keeps its value. authors replaces the whole credit. A published dataset
    changes on the web, or with a new version.""",
    parameters=[d.PUBLIC_ID],
    body=d.json_body(DatasetPatchV2),
    responses={
        200: ("The draft as it is now", of(DatasetV2)),
        400: "No JSON object, or a field of the wrong type (invalid_request)",
        403: "Not the owner's (not_owner), or the token cannot ("
        + d.TOKEN_REFUSALS[403]
        + ")",
        404: "No such dataset, or one the caller may not read",
        409: "Not a draft (not_a_draft), or a change its state does not allow "
        "(invalid_state)",
        422: "Metadata that does not fit (invalid_metadata)",
        401: d.TOKEN_REFUSALS[401],
    },
)


@dataset_api_bp.route(f"{PREFIX}/datasets/<public_id>", methods=["DELETE"])
@trailed("delete")
@api_v2(DELETE, DATASET, OWNER)
def v2_delete_dataset(dataset):
    """Delete a draft."""
    if not dataset.is_deletable():
        raise Problem(
            409,
            "not_deletable",
            "Only a draft is deleted: a dataset that was ever published is "
            "withdrawn on the web, and one being published, or with later "
            "versions, stays.",
        )
    commands.delete(dataset)
    return "", 204


v2_delete_dataset.openapi = d.operation(
    "Delete a draft",
    scope=DELETE,
    parameters=[d.PUBLIC_ID],
    responses={
        204: "Deleted",
        403: "Not the owner's (not_owner), or the token cannot ("
        + d.TOKEN_REFUSALS[403]
        + ")",
        404: "No such dataset, or one the caller may not read",
        409: "Not a draft (not_deletable)",
        401: d.TOKEN_REFUSALS[401],
    },
)


@dataset_api_bp.route(f"{PREFIX}/datasets/by-doi/<path:doi>", methods=["GET"])
@api_v2(READ, DATASET_BY_DOI, public=True)
def v2_dataset_by_doi(dataset):
    """Get the dataset a DOI names."""
    public = DatasetAccessPolicy.is_public(dataset)
    response = jsonify(dump(dataset))
    response.headers["Content-Location"] = link(
        "v2_dataset", public_id=dataset.public_id
    )
    return vary(conditional(response, private=not public))


v2_dataset_by_doi.openapi = d.operation(
    "Get the dataset a DOI names",
    scope=READ,
    public=True,
    description="""The dataset as /api/v2/datasets/{public_id} answers it,
    which Content-Location names.""",
    parameters=[
        d.docs.path_parameter("doi", "The DOI, such as 10.5281/zenodo.123", "string")
    ],
    responses={
        200: ("The dataset", of(DatasetV2)),
        304: "It has not changed since the ETag in If-None-Match",
        404: "No dataset the caller may read has that DOI",
        410: "Withdrawn (withdrawn): the DOI's tombstone",
        451: "Withdrawn for legal reasons (withdrawn)",
        **d.PUBLIC_REFUSALS,
    },
)


# ── The lineage ──────────────────────────────────────────────────────────────


def _latest(root: int) -> str | None:
    """The public id of the version a client is sent to: the newest one
    anyone may read."""
    newest = (
        DataSet.query.filter(
            DataSet.lineage_root_id == root, DatasetAccessPolicy.public_clause()
        )
        .order_by(DataSet.dataset_version.desc(), DataSet.id.desc())
        .first()
    )
    return newest.public_id if newest is not None else None


@dataset_api_bp.route(f"{PREFIX}/datasets/<public_id>/versions", methods=["GET"])
@api_v2(READ, DATASET, public=True)
def v2_dataset_versions(dataset):
    """List the versions of a dataset's lineage."""
    root = dataset.lineage_root_id or dataset.id
    query = DataSet.query.filter(DataSet.lineage_root_id == root, readable_clause())
    order = [(DataSet.dataset_version, "asc"), (DataSet.public_id, "asc")]
    page = keyset_page(with_what_v2_reads(query), order)
    response = page_answer(dumped(page.items), page, latest=_latest(root))
    return vary(conditional(response, private=private()))


v2_dataset_versions.openapi = d.operation(
    "List the versions of a dataset's lineage",
    scope=READ,
    public=True,
    description="""Every version the caller may read, oldest first; latest
    names the newest anyone may read, the one a client is sent to.""",
    parameters=[d.PUBLIC_ID, *d.PAGE],
    responses={
        200: (
            "A page of versions",
            d.page_of(
                "VersionPageV2",
                of(DatasetV2),
                latest={"type": ["string", "null"], "description": "Its public id"},
            ),
        ),
        304: "The page has not changed since the ETag in If-None-Match",
        400: d.BAD_PAGE,
        404: "No such dataset, or one the caller may not read",
        **d.PUBLIC_REFUSALS,
    },
)


@dataset_api_bp.route(f"{PREFIX}/datasets/<public_id>/versions", methods=["POST"])
@trailed("new_version")
@api_v2(PUBLISH, DATASET, OWNER)
def v2_new_version(dataset):
    """Publish a new version of a published dataset."""
    from splent_io.splent_feature_dataset_api.v2.publication import new_version

    return once(g.api_user, lambda resumed: new_version(dataset, resumed))


# Its openapi attribute is publication.py's, beside the publication's.


# ── Its ZIP ──────────────────────────────────────────────────────────────────


def _formats() -> list[str] | None:
    asked = [
        part.strip()
        for value in request.args.getlist("formats")
        for part in value.split(",")
        if part.strip()
    ]
    return asked or None


@dataset_api_bp.route(f"{PREFIX}/datasets/<public_id>/archive", methods=["GET"])
@api_v2(READ, DATASET, public=True)
def v2_dataset_archive(dataset):
    """Download a dataset's files in one ZIP."""
    try:
        path = downloads.zip_of(dataset, formats=_formats())
    except ValueError as exc:
        raise Problem(
            400, "invalid_parameter", str(exc), errors={"formats": str(exc)}
        ) from None
    if not path or not os.path.exists(path):
        raise Problem(
            404, "empty_archive", "The dataset has no file in the formats asked for."
        )
    # A temporary of the storage: send_file opens it at once, so its folder
    # goes now and the download is not cut short.
    try:
        response = make_response(
            send_file(
                path,
                as_attachment=True,
                download_name=f"dataset_{dataset.public_id}.zip",
                mimetype="application/zip",
            )
        )
    finally:
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)
    public = DatasetAccessPolicy.is_public(dataset)
    response.headers["Cache-Control"] = (
        "public, max-age=60" if public else "private, no-cache"
    )
    return vary(response)


v2_dataset_archive.openapi = d.operation(
    "Download a dataset's files in one ZIP",
    scope=READ,
    public=True,
    description="""Each format is a folder of the ZIP: the files as they
    came, and what the hub derives from them (uvl, glencoe, dimacs, splot on
    a hub of UVL models).""",
    parameters=[
        d.PUBLIC_ID,
        d.query(
            "formats",
            "The folders to put in it, comma separated or repeated; every one "
            "by default",
        ),
    ],
    responses={
        200: "The ZIP (application/zip)",
        400: "A format the hub does not have (invalid_parameter)",
        404: "No such dataset, one the caller may not read, or no file in the "
        "formats asked for (empty_archive)",
        **d.PUBLIC_REFUSALS,
    },
)
