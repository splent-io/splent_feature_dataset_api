"""API v1 of the datasets and their files: /api/v1/datasets*, /api/v1/me/
datasets and /api/v1/files*.

The routes dataset served up to 0.10.0, at the same addresses, with the
same methods and answers (CO-1, the frozen manifest of the products that
keep uvlhub's): only their endpoints moved, from ``dataset.*`` to
``dataset_api.*``. Each says what it needs to the resource layer
(resource.py), answers with the schemas of schemas.py, and tells apidocs
both (its ``openapi`` attribute, docs.py). The writes go to the audit trail
with the token that made them (trail.py).

A token travels in Authorization: Bearer, or raw in a header the product
names in APIKEYS_HEADER_ALIASES (X-API-Key); apikeys reads both. What is
published is read without one too, a number of calls a minute per address
(APIKEYS_PUBLIC_READS_PER_MINUTE, AP-4). The upload also takes a session,
the way flamapyIDE posts a model; POST /api/v1/datasets takes the same
upload with a token alone. Every route is outside CSRF: the session reaches
the upload only while its cookie is SameSite=Lax (the framework's default),
so no other site can post as the user; a product that relaxes the cookie
gives the upload a CSRF defence of its own first.

The upload, publish and new-version take an optional Idempotency-Key
(dataset's idempotency.py); publish and new-version answer as answers.py
says.
"""

import logging
import os
from datetime import datetime, timezone

from flask import current_app, g, jsonify, make_response, request
from flask_login import current_user
from splent_framework.db import db
from splent_framework.managers.csrf_manager import exempt
from splent_framework.services.service_locator import service_proxy
from sqlalchemy import and_, or_
from sqlalchemy.orm import selectinload

from splent_io.splent_feature_apikeys.decorators import bearer_token, resolve_token
from splent_io.splent_feature_auth.models import User
from splent_io.splent_feature_dataset import creation, credits, sign_in_links
from splent_io.splent_feature_dataset.creation import FileRefused
from splent_io.splent_feature_dataset.access import DatasetAccessPolicy
from splent_io.splent_feature_dataset.authors import authors_from_request
from splent_io.splent_feature_dataset.errors import (
    DatasetMetadataUpdateError,
    DatasetMetadataValidationError,
    DatasetOwnershipError,
)
from splent_io.splent_feature_dataset.fair_metadata import site_publisher
from splent_io.splent_feature_dataset.idempotency import answer_once
from splent_io.splent_feature_dataset.models import (
    DataSet,
    DatasetStatus,
    DSMetaData,
)
from splent_io.splent_feature_dataset.policy import PublicationHeld, UnderReview
from splent_io.splent_feature_dataset.publication import (
    ProviderError,
    PublicationFailed,
)
from splent_io.splent_feature_dataset.publishing import (
    PUBLISHED,
    PUBLISHING,
    SUBMITTED,
    PublicationThrottled,
    PublishDataset,
)
from splent_io.splent_feature_dataset.stacked import required
from splent_io.splent_feature_dataset_api import answers, dataset_api_bp
from splent_io.splent_feature_dataset_api.docs import (
    IDEMPOTENCY_KEY,
    PREFER,
    PUBLIC_REFUSALS,
    TOKEN_REFUSALS,
    operation,
    path_parameter,
)
from splent_io.splent_feature_dataset_api.pagination import (
    PAGE_PARAMETERS,
    InvalidPage,
    page_body,
    page_links,
    page_request,
    page_schema,
    paged_list,
    paged_query,
)
from splent_io.splent_feature_dataset_api.resource import (
    DATASET,
    DATASET_BY_DOI,
    FILE,
    OFFER_OF_MINE,
    OFFER_TO_ME,
    OWNER,
    READ_OWNER,
    api_resource,
    error,
    no_new_dataset,
    reaches,
    restricted_ids,
)
from splent_io.splent_feature_dataset_api.schemas import (
    DatasetByDoiV1,
    DatasetV1,
    DraftV1,
    FieldErrors,
    FileMetadataV1,
    FileV1,
    LineageV1,
    NewVersionInV1,
    NewVersionV1,
    OwnDatasetV1,
    PublishedV1,
    PublishInV1,
    SummaryV1,
    TransferInV1,
    TransferListV1,
    TransferV1,
    UploadV1,
    lineage,
    of,
    published,
)
from splent_io.splent_feature_dataset_api.scopes import (
    DELETE,
    PUBLISH,
    READ,
    TRANSFER,
    WRITE,
)
from splent_io.splent_feature_dataset_api.trail import trailed
from splent_io.splent_feature_dataset_api.uploads import (
    NOT_UTF8,
    TOO_LARGE,
    UVL_MAX_BYTES,
    check_uvl,
    takes_uvl,
)
from splent_io.splent_feature_dataset_api.versioning import deprecated

logger = logging.getLogger(__name__)

commands = service_proxy("DatasetCommands")
lineage_service = service_proxy("LineageService")
transfer_service = service_proxy("TransferService")


def _invalid(exc: FieldErrors):
    """A request whose fields do not fit: 400, as v1 refused it, with each
    field's problem."""
    return error(str(exc), 400, "invalid_request", fields=exc.errors)


def _readable_lineage(dataset) -> list[DataSet]:
    """The versions of ``dataset``'s lineage the caller may read. A token
    limited to other datasets reads the published ones alone."""
    user = g.get("api_user")
    policy = DatasetAccessPolicy()
    return [
        version
        for version in lineage_service.get_lineage(dataset)
        if policy.can_read(version, user)
        and (reaches(version) or policy.is_public(version))
    ]


def _readable_by_token(clause):
    """``clause`` (what the token's owner may read), narrowed for a token
    limited to some lineages: what anyone may read, and those."""
    ids = restricted_ids()
    if ids is None:
        return clause
    return or_(
        DatasetAccessPolicy.public_clause(),
        and_(clause, DataSet.lineage_root_id.in_(sorted(ids))),
    )


def _with_what_v1_reads(query):
    """Load what the bodies read with the page, not row by row."""
    options = [selectinload(DataSet.ds_meta_data).selectinload(DSMetaData.authors)]
    if hasattr(DataSet, "hubfiles"):
        options.append(selectinload(DataSet.hubfiles))
    return query.options(*options)


# ── The upload ───────────────────────────────────────────────────────────────


def _sign_in_required():
    """What the upload answers a caller with neither a session nor a token:
    the pages where they can sign in, and sign up when the product has
    them."""
    payload = {
        "authenticated": False,
        "message": f"You need to sign in before uploading to {site_publisher().name}.",
        **sign_in_links(),
    }
    return jsonify(payload), 401


@dataset_api_bp.route("/api/v1/datasets/upload", methods=["POST"])
@trailed("upload")
@exempt
def api_upload_dataset():
    """Create a draft dataset from a file: a UVL model on a hub with the UVL
    layer."""
    # Two ways in: flamapyIDE's session (cookie), and a token with
    # datasets:write. Only the token runs the synchronous check of the
    # model, so the IDE's flow keeps its behaviour. A token counts in any
    # header apikeys reads one from; the session wins when both arrive.
    user = current_user if current_user.is_authenticated else None
    token_owner = None
    if user is None and bearer_token():
        _token, refusal = resolve_token(WRITE)
        if refusal:
            return refusal
        if restricted_ids() is not None:
            return no_new_dataset()
        token_owner = user = g.api_user
    if user is None:
        return _sign_in_required()
    return answer_once(user, lambda resumed: _upload(user, token_owner))


@dataset_api_bp.route("/api/v1/datasets", methods=["POST"])
@trailed("upload")
@api_resource(WRITE, creates=True)
def api_create_dataset():
    """Create a draft dataset from a file, with a token alone."""
    return answer_once(g.api_user, lambda resumed: _upload(g.api_user, g.api_user))


def _upload(user, token_owner):
    """The upload once its caller is known: ``token_owner`` when a token
    made it, None for the IDE's session. A UVL model on a hub with the UVL
    layer, as uvlhub's upload always took, and any file otherwise
    (_upload_file)."""
    try:
        values = UploadV1.read(request)
    except FieldErrors as exc:
        return _invalid(exc)
    if not takes_uvl():
        return _upload_file(user, token_owner, values)
    payload = request.get_json(silent=True) if request.is_json else {}
    uploaded_file = values["uvl_file"]
    title = values["title"]
    description = values["description"] or ""
    filename = values["filename"]
    # content is the name of the text on any hub; uvl_content, uvlhub's.
    uvl_content = values["uvl_content"]
    if uvl_content is None:
        uvl_content = values["content"]

    if uploaded_file:
        filename = uploaded_file.filename or filename
        try:
            uvl_content = uploaded_file.read().decode("utf-8")
        except UnicodeDecodeError:
            return error(NOT_UTF8, 400)

    if not title:
        stem = os.path.splitext(os.path.basename(filename or "model.uvl"))[0]
        title = stem.replace("_", " ").strip() or "Imported model"

    if token_owner is not None and (uvl_content or "").strip():
        if len(uvl_content.encode("utf-8")) > UVL_MAX_BYTES:
            return error(TOO_LARGE, 413)
        problem = check_uvl(uvl_content, filename)
        if problem:
            return error(problem, 400)

    # The credit is optional: the marketplace publishes with its own token
    # while the dataset is credited to the developer. Checked before
    # anything is written, as the model is.
    try:
        authors = authors_from_request(payload, request.form)
    except DatasetMetadataValidationError as exc:
        return error(str(exc), 400)

    try:
        # Through the module, so a test that replaces it replaces it here.
        dataset = creation.import_draft(
            user,
            title,
            uvl_content,
            filename=filename,
            description=description,
            description_markdown=values["description_markdown"],
            authors=authors,
            api_publisher=token_owner,
        )
    except DatasetMetadataValidationError as exc:
        return error(str(exc), 400)
    except Exception as exc:  # noqa: BLE001 - v1 answers it as a 400
        logger.exception("[API UPLOAD] Unexpected error importing a model")
        return error(f"Unexpected error creating dataset: {exc}", 400)

    return jsonify(DraftV1.dump(dataset)), 201


def _upload_file(user, token_owner, values):
    """The upload on a hub without the UVL layer: one file of any kind the
    hub takes, as a file (``file``, or ``uvl_file``) or as the text of one
    (``content``) named by ``filename``. Its bytes are kept as they came,
    and hubfile's ingest says whether the hub takes it: its type, by its
    name (HUBFILE_FILE_EXTENSIONS on a hub of any file), its size (413) and
    the type's check (creation.file_draft). ``uvl_content`` names a UVL
    model, which such a hub does not take."""
    if values["uvl_content"] is not None:
        return error(
            "This hub takes no UVL model: send the file as file, or its text "
            "as content with its filename.",
            400,
        )
    uploaded_file = values["uvl_file"]
    filename = values["filename"]
    if uploaded_file:
        filename = uploaded_file.filename or filename
        content = uploaded_file.read()
    elif values["content"] is not None:
        if not filename:
            return error("Name the file the content is with filename.", 400)
        content = values["content"].encode("utf-8")
    else:
        return error("Send the file as file, or its text as content.", 400)

    title = values["title"]
    if not title:
        stem = os.path.splitext(os.path.basename(filename or ""))[0]
        title = stem.replace("_", " ").strip() or "Imported file"

    payload = request.get_json(silent=True) if request.is_json else {}
    try:
        authors = authors_from_request(payload, request.form)
    except DatasetMetadataValidationError as exc:
        return error(str(exc), 400)

    try:
        dataset = creation.file_draft(
            user,
            title,
            filename,
            content,
            description=values["description"] or "",
            description_markdown=values["description_markdown"],
            authors=authors,
            api_publisher=token_owner,
        )
    except FileRefused as exc:
        return error(str(exc), exc.status)
    except DatasetMetadataValidationError as exc:
        return error(str(exc), 400)
    except Exception as exc:  # noqa: BLE001 - v1 answers it as a 400
        logger.exception("[API UPLOAD] Unexpected error storing a file")
        return error(f"Unexpected error creating dataset: {exc}", 400)

    return jsonify(DraftV1.dump(dataset)), 201


_UPLOAD_ANSWERS = {
    201: ("Draft dataset created", of(DraftV1)),
    400: "A body that does not fit (code invalid_request, with fields), author "
    "data that does not, a UVL model that does not parse, or a file the hub "
    "does not take",
    413: "A UVL model over 1 MB, or a file bigger than its type takes",
    409: "A call with the same Idempotency-Key is still being answered",
    422: "The Idempotency-Key came with another call",
}

api_upload_dataset.openapi = operation(
    "Create a draft dataset from a file",
    scope=WRITE,
    description="""On a hub with the UVL layer, takes a UVL model as a file
    (uvl_file, or file) or as text (uvl_content, or content), as a form or a
    JSON body. With a token, the model is checked before the draft exists.
    flamapyIDE posts it with the user's session instead, from its own site.
    On a hub without it, takes a file of any kind the hub takes, as a file
    (file, or uvl_file) or as text (content, with its filename), checked as
    every file that comes in is. Sending authors is the depositor's declaration
    that the co-authors know their name, affiliation and ORCID are published
    with the dataset, permanently; anyone credited can ask from the dataset
    page to be taken off or corrected.""",
    parameters=[IDEMPOTENCY_KEY],
    body=UploadV1.openapi_body(),
    responses={
        **_UPLOAD_ANSWERS,
        401: "Neither a session nor a token: the body names the pages to sign in "
        "at (login_url, and signup_url and orcid_url when the hub has them)",
        403: TOKEN_REFUSALS[403],
    },
)

api_create_dataset.openapi = operation(
    "Create a draft dataset from a file, with a token",
    scope=WRITE,
    description="""The upload, with a token alone: a session is not read
    here. A token limited to some datasets cannot make another one.""",
    parameters=[IDEMPOTENCY_KEY],
    body=UploadV1.openapi_body(),
    responses={**_UPLOAD_ANSWERS, **TOKEN_REFUSALS},
)


# ── Publish and new-version ──────────────────────────────────────────────────


@dataset_api_bp.route("/api/v1/datasets/<int:dataset_id>/publish", methods=["POST"])
@trailed("publish")
@api_resource(PUBLISH, DATASET, OWNER)
def api_publish_dataset(dataset):
    """Publish a draft dataset."""
    return answer_once(g.api_user, lambda resumed: _publish(dataset, resumed))


def _keep_the_declaration(dataset: DataSet, declared) -> None:
    """The depositor's declaration that the co-authors know (credits.py),
    when the call sends it (``authors_declared``) for a dataset whose credit
    needs one and has none: a draft carried over from uvlhub 2.12. A draft
    the upload made with its authors has it already."""
    if (
        credits.declared(declared)
        and credits.needs_declaration(dataset)
        and not credits.is_declared(dataset)
    ):
        credits.declare(dataset.ds_meta_data, g.api_user)
        db.session.commit()


def _publish(dataset: DataSet, resumed: bool):
    """The publication of ``dataset``. ``resumed``: a call with the same
    Idempotency-Key ran before and did not settle, so a dataset published
    since is that call's answer."""
    if dataset.is_synchronized():
        if resumed and dataset.is_published():
            return answers.answer(published(dataset), 200)
        return error("Dataset already synchronized", 400)
    try:
        values = PublishInV1.read(request)
    except FieldErrors as exc:
        return _invalid(exc)
    before = dataset.get_status() is DatasetStatus.PUBLISHING
    asynchronous = answers.asynchronous()
    _keep_the_declaration(dataset, values["authors_declared"])
    provider = values["provider"]
    try:
        # A pause answers 423 and sends nothing to review: a client cannot
        # follow a review it did not ask for.
        outcome = PublishDataset().request(
            dataset,
            provider=provider.strip() if provider else None,
            wait=answers.wait(),
            asynchronous=asynchronous,
            submit_when_paused=False,
        )
    except PublicationHeld as exc:
        return answers.held(exc, dataset)
    except (ProviderError, PublicationThrottled) as exc:
        return answers.refused(exc)
    except DatasetMetadataValidationError as exc:
        return error(str(exc), 400)
    except Exception as exc:  # noqa: BLE001 - a 5xx: the client must not read it as nothing done
        logger.exception("[API PUBLISH ERROR] %s", exc)
        return error("The publication could not be completed.", 500)

    # Indexing: explore listens to dataset-published, sent on publication.
    if outcome.state == PUBLISHED:
        return answers.answer(published(outcome.dataset), 200)
    if outcome.state == PUBLISHING:
        return answers.under_way(outcome.dataset, asynchronous, before)
    if outcome.state == SUBMITTED:
        return answers.held(UnderReview(), outcome.dataset)
    return answers.refused(PublicationFailed(outcome.error))


_HELD = """The hub's policy holds the publication, and nothing was minted. code
says why: publication_paused while publication is paused (with Retry-After;
nothing changed, send it again later), email_unconfirmed for an owner whose
address is to be confirmed, publication_under_review for a dataset sent to
review, published once a curator approves it (status_url says when), and
publication_review_unavailable for a hub with nobody to review."""

api_publish_dataset.openapi = operation(
    "Publish a draft dataset",
    scope=PUBLISH,
    description="""Mints the dataset's identifier at its provider (a DOI at
    Zenodo), which cannot be taken back. The call waits for it at most the
    hub's DATASET_PUBLISH_WAIT seconds, and answers 200 only with the
    identifier minted. Past the wait it answers 503 publication_pending: the
    publication goes on, and status_url says when it ends. Do not send it
    again then; with the same Idempotency-Key, sending it again answers how it
    ended. A request with Prefer: respond-async is answered 202 at once
    instead.""",
    parameters=[
        path_parameter("dataset_id", "The draft to publish"),
        PREFER,
        IDEMPOTENCY_KEY,
    ],
    body=PublishInV1.openapi_body(),
    responses={
        200: ("Published, with the identifier it was minted under", of(PublishedV1)),
        202: "Only with Prefer: respond-async: under way; Location and status_url "
        "say where to follow it",
        400: "Published already, or it cannot be published: no files, no author "
        "while it is not anonymous, no provider",
        401: TOKEN_REFUSALS[401],
        403: "Not the owner's, or the token cannot (" + TOKEN_REFUSALS[403] + ")",
        404: "No such dataset",
        409: "Being published already, or a call with the same Idempotency-Key is "
        "still being answered; nothing new was started",
        422: "The provider refused the metadata (nothing was minted), or the "
        "Idempotency-Key came with another call",
        423: _HELD,
        429: "Too many publications of this account under way at once "
        "(DATASET_PUBLISH_MAX_IN_FLIGHT); Retry-After says when to try again",
        502: "Publishing is not set up on this hub (its provider's credentials)",
        503: "The provider could not be reached, or the publication is still under "
        "way (publication_pending). minted is false when nothing was minted and "
        "null when it may have been: then do not send it again",
    },
)


@dataset_api_bp.route("/api/v1/datasets/<int:dataset_id>/new-version", methods=["POST"])
@trailed("new_version")
@api_resource(PUBLISH, DATASET, OWNER)
def api_new_dataset_version(dataset):
    """Publish a new version of a published dataset with a replaced UVL."""
    return answer_once(g.api_user, lambda resumed: _new_version(dataset, resumed))


def _new_version(dataset: DataSet, resumed: bool):
    """The new version of ``dataset``. ``resumed`` as for _publish: the
    version a call with the same key started answers for it."""
    if resumed and dataset.dataset_versions:
        successor = max(
            dataset.dataset_versions, key=lambda v: (v.dataset_version or 1, v.id)
        )
        if successor.is_published():
            return answers.answer(NewVersionV1.dump(successor), 200)
        if successor.get_status() is DatasetStatus.PUBLISHING:
            return answers.under_way(successor, False, True)
        if successor.get_status() is DatasetStatus.SUBMITTED:
            return answers.held(UnderReview(), successor)

    try:
        values = NewVersionInV1.read(request)
    except FieldErrors as exc:
        return _invalid(exc)
    uploaded_file = values["file"]
    if uploaded_file is None:
        return error("A .uvl file is required.", 400)

    # Checked before the provider is asked: a new version mints a permanent
    # identifier, so what does not parse is refused here.
    raw_content = uploaded_file.read()
    if len(raw_content) > UVL_MAX_BYTES:
        return error(TOO_LARGE, 413)
    try:
        uvl_content = raw_content.decode("utf-8")
    except UnicodeDecodeError:
        return error(NOT_UTF8, 400)
    problem = check_uvl(uvl_content, uploaded_file.filename)
    if problem:
        return error(problem, 400)
    # The version reads the file again.
    uploaded_file.stream.seek(0)

    asynchronous = answers.asynchronous()
    try:
        new_dataset = lineage_service.new_version(
            dataset,
            uploaded_file,
            g.api_user,
            wait=answers.wait(),
            asynchronous=asynchronous,
            submit_when_paused=False,
            replaces=values["replaces"] or None,
        )
    except (
        ProviderError,
        PublicationFailed,
        PublicationThrottled,
        PublicationHeld,
    ) as exc:
        return answers.refused(exc)
    except (DatasetMetadataValidationError, DatasetMetadataUpdateError) as exc:
        return error(str(exc), 400)
    except Exception as exc:  # noqa: BLE001 - a 5xx: the client must not read it as nothing done
        logger.exception(
            "[API NEW VERSION] Unexpected error for dataset %s", dataset.id
        )
        return error(f"Unexpected error creating the new version: {exc}", 500)

    # Indexing: explore listens to dataset-published, sent on publication.
    if new_dataset.is_published():
        return answers.answer(NewVersionV1.dump(new_dataset), 200)
    if new_dataset.get_status() is DatasetStatus.SUBMITTED:
        return answers.held(UnderReview(), new_dataset)
    return answers.under_way(new_dataset, asynchronous, False)


api_new_dataset_version.openapi = operation(
    "Publish a new version of a published dataset with a replaced UVL",
    scope=PUBLISH,
    description="""The new version holds every file of the version it comes
    from, and the uploaded file replaces the one at its path (whatever the case
    of its extension), or the only file of a dataset that has one, and joins
    the others otherwise; replaces names the file it replaces. It mints the new
    version's identifier at the provider of the dataset, which cannot be taken
    back, and waits for it as publish does: 200 only with the identifier, 503
    publication_pending past the wait, 202 at once with Prefer: respond-async.
    A version that fails before anything was minted is removed again.""",
    parameters=[
        path_parameter("dataset_id", "The published dataset to version"),
        PREFER,
        IDEMPOTENCY_KEY,
    ],
    body=NewVersionInV1.openapi_body(json=False),
    responses={
        200: ("New version published", of(NewVersionV1)),
        202: "Only with Prefer: respond-async: the new version is being published",
        400: "A missing or invalid .uvl file, a replaces the dataset does not have, "
        "a dataset not published yet, or one whose new version is being prepared "
        "on the web already",
        401: TOKEN_REFUSALS[401],
        403: "Not the owner's, or the token cannot (" + TOKEN_REFUSALS[403] + ")",
        404: "No such dataset",
        409: "A call with the same Idempotency-Key is still being answered",
        413: "A UVL model over 1 MB",
        422: "The provider refused the metadata, or the Idempotency-Key came with "
        "another call",
        423: _HELD + " A new version sent to review names its dataset_id; one held "
        "otherwise was not made.",
        429: "Too many publications of this account under way at once",
        502: "Publishing is not set up on this hub",
        503: "The provider could not be reached, or the new version is still being "
        "published",
    },
)


# ── Transfers ────────────────────────────────────────────────────────────────


def _transfer_target(values: dict):
    """The account a transfer is aimed at, by ``user_id`` first, else by
    ``email``, or an error answer. A deactivated account is found, so it is
    said to be one, instead of looking like a typo in the address."""
    if values["user_id"] is not None:
        return db.session.get(User, int(values["user_id"])), None
    if values["email"]:
        return User.query.filter_by(email=values["email"].strip().lower()).first(), None
    return None, error("A target account is required (user_id or email).", 400)


@dataset_api_bp.route("/api/v1/datasets/<int:dataset_id>/transfer", methods=["POST"])
@trailed("transfer_offer")
@api_resource(TRANSFER, DATASET, OWNER)
def api_transfer_dataset_ownership(dataset):
    """Offer a dataset and its whole version lineage to another account."""
    try:
        values = TransferInV1.read(request)
    except FieldErrors as exc:
        return _invalid(exc)
    new_owner, refusal = _transfer_target(values)
    if refusal:
        return refusal
    if new_owner is None:
        return error("Target account not found", 404)
    if not new_owner.active:
        return error("The target account is not active.", 400)

    try:
        transfer = transfer_service.request(
            dataset, g.api_user, new_owner, message=values["message"]
        )
    except DatasetOwnershipError as exc:
        return error(str(exc), 400)
    except Exception as exc:  # noqa: BLE001 - surface storage/DB failures to the client
        logger.exception(
            "[API TRANSFER] Unexpected error offering dataset %s", dataset.id
        )
        return error(f"Unexpected error offering the transfer: {exc}", 400)

    versions = lineage_service.get_lineage(dataset)
    return jsonify(
        {
            **TransferV1.dump(transfer),
            "message": "Transfer offered. It moves once the receiving account accepts.",
            "lineage_dataset_ids": [version.id for version in versions],
        }
    ), 202


api_transfer_dataset_ownership.openapi = operation(
    "Offer a dataset and its whole version lineage to another account",
    scope=TRANSFER,
    description="""Nothing changes owner until the receiving account accepts;
    it can decline, and the offering account can take the offer back.""",
    parameters=[path_parameter("dataset_id", "Any version of the lineage to transfer")],
    body=TransferInV1.openapi_body(),
    responses={
        202: (
            "Offered, waiting for the receiving account; nothing changed owner yet",
            {
                **of(TransferV1),
                "properties": {
                    **of(TransferV1)["properties"],
                    "lineage_dataset_ids": {
                        "type": "array",
                        "items": {"type": "integer"},
                    },
                },
            },
        ),
        400: "No target account, the owner itself, an offer already pending, a "
        "lineage that cannot move, or a body that does not fit",
        401: TOKEN_REFUSALS[401],
        403: "Not the owner's, or the token cannot (" + TOKEN_REFUSALS[403] + ")",
        404: "No such dataset, or no such target account",
    },
)


@dataset_api_bp.route("/api/v1/datasets/transfers", methods=["GET"])
@api_resource(READ)
def api_list_dataset_transfers():
    """List the dataset transfers this account sent or received."""
    user = g.api_user
    try:
        transfers = transfer_service.involving(user.id, request.args.get("status"))
    except DatasetOwnershipError as exc:
        return error(str(exc), 400)
    if restricted_ids() is not None:
        transfers = [t for t in transfers if reaches(t.dataset)]
    paging = {}
    # Paged only when the caller asks for a page: v1 always answered all.
    if "page" in request.args or "per_page" in request.args:
        try:
            wanted = page_request()
        except InvalidPage as exc:
            return exc.answer()
        paging = page_links(wanted, len(transfers))
        transfers = paged_list(transfers, wanted)
    incoming = [t for t in transfers if t.to_user_id == user.id]
    outgoing = [t for t in transfers if t.from_user_id == user.id]
    return jsonify({**TransferListV1.dump((incoming, outgoing)), **paging})


api_list_dataset_transfers.openapi = operation(
    "List the dataset transfers this account sent or received",
    scope=READ,
    description="""Newest first. With page or per_page, a page of them, and
    the keys of every page besides (page, per_page, total, pages, next,
    prev).""",
    parameters=[
        {
            "name": "status",
            "in": "query",
            "required": False,
            "description": "pending, accepted, declined or cancelled",
            "schema": {"type": "string"},
        },
        *PAGE_PARAMETERS,
    ],
    responses={
        200: ("The transfers, sent and received", of(TransferListV1)),
        400: "An unknown status, or a page out of range (invalid_page)",
        **TOKEN_REFUSALS,
    },
)


def _answered(transfer, extra: dict, status: int = 200):
    return jsonify({**TransferV1.dump(transfer), **extra}), status


@dataset_api_bp.route(
    "/api/v1/datasets/transfers/<int:transfer_id>/accept", methods=["POST"]
)
@trailed("transfer_accept", target="transfer")
@api_resource(
    TRANSFER,
    OFFER_TO_ME,
    READ_OWNER,
    forbidden="Forbidden: this dataset was not offered to you",
)
def api_accept_dataset_transfer(transfer):
    """Accept a dataset offered to this account and take over its whole
    lineage."""
    previous_owner_id = transfer.from_user_id
    try:
        versions = transfer_service.accept(transfer, g.api_user)
    except DatasetOwnershipError as exc:
        return error(str(exc), 400)
    except Exception as exc:  # noqa: BLE001 - surface storage/DB failures to the client
        logger.exception(
            "[API TRANSFER] Unexpected error accepting transfer %s", transfer.id
        )
        return error(f"Unexpected error transferring ownership: {exc}", 400)

    return _answered(
        transfer,
        {
            "message": "Ownership transferred.",
            "previous_owner_id": previous_owner_id,
            "new_owner_id": g.api_user.id,
            "transferred_dataset_ids": [version.id for version in versions],
            "versions": lineage(versions)["versions"],
        },
    )


@dataset_api_bp.route(
    "/api/v1/datasets/transfers/<int:transfer_id>/decline", methods=["POST"]
)
@trailed("transfer_decline", target="transfer")
@api_resource(
    TRANSFER,
    OFFER_TO_ME,
    READ_OWNER,
    forbidden="Forbidden: this dataset was not offered to you",
)
def api_decline_dataset_transfer(transfer):
    """Decline a dataset offered to this account."""
    try:
        transfer_service.decline(transfer, g.api_user)
    except DatasetOwnershipError as exc:
        return error(str(exc), 400)
    return _answered(transfer, {"message": "Transfer declined."})


@dataset_api_bp.route(
    "/api/v1/datasets/transfers/<int:transfer_id>/cancel", methods=["POST"]
)
@trailed("transfer_cancel", target="transfer")
@api_resource(
    TRANSFER,
    OFFER_OF_MINE,
    READ_OWNER,
    forbidden="Forbidden: you did not offer this dataset",
)
def api_cancel_dataset_transfer(transfer):
    """Withdraw a transfer this account offered."""
    try:
        transfer_service.cancel(transfer, g.api_user)
    except DatasetOwnershipError as exc:
        return error(str(exc), 400)
    return _answered(transfer, {"message": "Transfer cancelled."})


def _answer_of_transfer(summary: str, ok: str, who: str, extra: dict | None = None):
    schema = of(TransferV1)
    if extra:
        schema = {**schema, "properties": {**schema["properties"], **extra}}
    return operation(
        summary,
        scope=TRANSFER,
        parameters=[path_parameter("transfer_id", "The pending transfer")],
        responses={
            200: (ok, schema),
            400: "Resolved already, or the lineage cannot be moved",
            401: TOKEN_REFUSALS[401],
            403: f"Not {who}, or the token cannot ({TOKEN_REFUSALS[403]})",
            404: "No such transfer, or one this account is no party to",
        },
    )


_IDS = {"type": "array", "items": {"type": "integer"}}

api_accept_dataset_transfer.openapi = _answer_of_transfer(
    "Accept a dataset offered to this account and take over its whole lineage",
    "Ownership transferred",
    "the receiving account",
    {
        "previous_owner_id": {"type": "integer"},
        "new_owner_id": {"type": "integer"},
        "transferred_dataset_ids": _IDS,
        "versions": of(LineageV1)["properties"]["versions"],
    },
)
api_decline_dataset_transfer.openapi = _answer_of_transfer(
    "Decline a dataset offered to this account",
    "Declined: nothing changed owner",
    "the receiving account",
)
api_cancel_dataset_transfer.openapi = _answer_of_transfer(
    "Withdraw a transfer this account offered", "Withdrawn", "the offering account"
)


# ── Delete ───────────────────────────────────────────────────────────────────


@dataset_api_bp.route("/api/v1/datasets/<int:dataset_id>", methods=["DELETE"])
@trailed("delete")
@api_resource(
    DELETE, DATASET, READ_OWNER, forbidden="Forbidden: you don't own this dataset"
)
def api_delete_dataset(dataset):
    """Delete a dataset owned by the current API key holder."""
    if not dataset.is_deletable():
        return error(
            "Forbidden: a published dataset has a DOI and cannot be deleted", 403
        )
    dataset_id = dataset.id
    try:
        commands.delete(dataset)
    except Exception as exc:  # noqa: BLE001 - v1 answers it as a 500
        current_app.logger.exception("Error deleting dataset %s: %s", dataset_id, exc)
        return error(str(exc), 500)
    return jsonify({"message": "Dataset deleted successfully"}), 200


api_delete_dataset.openapi = operation(
    "Delete a draft dataset of the token's owner",
    scope=DELETE,
    description="""A dataset that was ever published is withdrawn on the web,
    never deleted: its DOI answers with a tombstone.""",
    parameters=[path_parameter("dataset_id", "The dataset to delete")],
    responses={
        200: (
            "Deleted",
            {"type": "object", "properties": {"message": {"type": "string"}}},
        ),
        401: TOKEN_REFUSALS[401],
        403: "Not the owner's, published, or the token cannot ("
        + TOKEN_REFUSALS[403]
        + ")",
        404: "No such dataset, or one the caller may not read",
    },
)


# ── Reading: by DOI, versions, lists, detail, summary ───────────────────────


@dataset_api_bp.route("/api/v1/datasets/doi/<path:doi>", methods=["GET"])
@api_resource(READ, DATASET_BY_DOI, public=True)
def api_dataset_by_doi(dataset):
    """Get a dataset by DOI."""
    return jsonify(DatasetByDoiV1.dump((dataset, lineage(_readable_lineage(dataset)))))


api_dataset_by_doi.openapi = operation(
    "Get a dataset by DOI",
    scope=READ,
    public=True,
    description="With its place in the version lineage.",
    parameters=[path_parameter("doi", "The DOI of the dataset", "string")],
    responses={
        200: ("The dataset the DOI names", of(DatasetByDoiV1)),
        404: "No dataset the caller may read has that DOI",
        410: "Withdrawn: the DOI's tombstone (451 when the law took it down)",
        **PUBLIC_REFUSALS,
    },
)


@dataset_api_bp.route("/api/v1/datasets/<int:dataset_id>/versions", methods=["GET"])
@api_resource(READ, DATASET, public=True)
def api_dataset_versions(dataset):
    """List the whole version lineage of a dataset."""
    body = lineage(_readable_lineage(dataset))
    body["dataset_id"] = dataset.id
    return jsonify(body)


api_dataset_versions.openapi = operation(
    "List the whole version lineage of a dataset",
    scope=READ,
    public=True,
    description="Every version the caller may read, oldest first.",
    parameters=[path_parameter("dataset_id", "Any version of the lineage")],
    responses={
        200: (
            "The lineage",
            {
                **of(LineageV1),
                "properties": {
                    **of(LineageV1)["properties"],
                    "dataset_id": {"type": "integer"},
                },
            },
        ),
        404: "No such dataset, or one the caller may not read",
        **PUBLIC_REFUSALS,
    },
)


@dataset_api_bp.route(
    "/api/v1/datasets/concept-doi/<path:concept_doi>", methods=["GET"]
)
@api_resource(READ, public=True)
def api_dataset_lineage_by_concept_doi(concept_doi):
    """Resolve a version lineage by its concept DOI."""
    user = g.get("api_user")
    policy = DatasetAccessPolicy()
    versions = [
        version
        for version in lineage_service.get_lineage_by_concept_doi(concept_doi)
        if policy.can_read(version, user)
        and (reaches(version) or policy.is_public(version))
    ]
    if not versions:
        return error("Dataset not found", 404)
    body = lineage(versions)
    body["concept_doi"] = concept_doi
    return jsonify(body)


api_dataset_lineage_by_concept_doi.openapi = operation(
    "Resolve a version lineage by its concept DOI",
    scope=READ,
    public=True,
    parameters=[
        path_parameter("concept_doi", "The DOI every version shares", "string")
    ],
    responses={
        200: ("The lineage, oldest first", of(LineageV1)),
        404: "No lineage the caller may read has that concept DOI",
        **PUBLIC_REFUSALS,
    },
)


@dataset_api_bp.route("/api/v1/datasets", methods=["GET"])
@api_resource(READ, public=True)
def api_list_datasets():
    """List datasets."""
    try:
        wanted = page_request()
    except InvalidPage as exc:
        return exc.answer()
    clause = _readable_by_token(
        DatasetAccessPolicy().readable_clause(g.get("api_user"))
    )
    query = _with_what_v1_reads(DataSet.query.filter(clause).order_by(DataSet.id))
    rows, total = paged_query(query, wanted)
    return jsonify(page_body(wanted, total, "datasets", DatasetV1.many(rows)))


api_list_datasets.openapi = operation(
    "List datasets",
    scope=READ,
    public=True,
    description="""What the caller may read, by id: what is published, and
    with a token its owner's own too. /api/v1/me/datasets lists the owner's
    drafts apart.""",
    parameters=PAGE_PARAMETERS,
    responses={
        200: (
            "A page of datasets",
            page_schema("DatasetPageV1", "datasets", of(DatasetV1)),
        ),
        400: "A page out of range (invalid_page)",
        **PUBLIC_REFUSALS,
    },
)


@dataset_api_bp.route("/api/v1/me/datasets", methods=["GET"])
@api_resource(READ)
def api_my_datasets():
    """List the datasets of the token's owner that are not public yet."""
    try:
        wanted = page_request()
    except InvalidPage as exc:
        return exc.answer()
    public = [DatasetStatus.PUBLISHED.value, DatasetStatus.SYNC_PENDING.value]
    query = DataSet.query.filter(
        DataSet.user_id == g.api_user.id,
        DataSet.status.notin_([*public, DatasetStatus.WITHDRAWN.value]),
    )
    ids = restricted_ids()
    if ids is not None:
        query = query.filter(DataSet.lineage_root_id.in_(sorted(ids)))
    query = _with_what_v1_reads(
        query.order_by(DataSet.created_at.desc(), DataSet.id.desc())
    )
    rows, total = paged_query(query, wanted)
    return jsonify(page_body(wanted, total, "datasets", OwnDatasetV1.many(rows)))


api_my_datasets.openapi = operation(
    "List the datasets of the token's owner that are not public yet",
    scope=READ,
    description="""The owner's drafts, publications under way and failed ones,
    newest first, each as /api/v1/datasets/<id> answers it, with its
    visibility. /api/v1/datasets lists what anyone may read.""",
    parameters=PAGE_PARAMETERS,
    responses={
        200: (
            "A page of the owner's datasets",
            page_schema("OwnDatasetPageV1", "datasets", of(OwnDatasetV1)),
        ),
        400: "A page out of range (invalid_page)",
        **TOKEN_REFUSALS,
    },
)


@dataset_api_bp.route("/api/v1/datasets/<int:dataset_id>", methods=["GET"])
@api_resource(READ, DATASET, public=True)
def api_dataset_detail(dataset):
    """Get dataset detail."""
    return jsonify(DatasetV1.dump(dataset))


api_dataset_detail.openapi = operation(
    "Get a dataset",
    scope=READ,
    public=True,
    description="""Also the status_url of a publication under way: status says
    when it is published.""",
    parameters=[path_parameter("dataset_id", "The dataset")],
    responses={
        200: ("The dataset", of(DatasetV1)),
        404: "No such dataset, or one the caller may not read",
        **PUBLIC_REFUSALS,
    },
)


@dataset_api_bp.route("/api/v1/datasets/<int:dataset_id>/summary", methods=["GET"])
@api_resource(READ, DATASET, public=True)
def api_dataset_summary(dataset):
    """Get dataset summary."""
    return jsonify(SummaryV1.dump(dataset))


api_dataset_summary.openapi = operation(
    "Get a dataset in a few words",
    scope=READ,
    public=True,
    parameters=[path_parameter("dataset_id", "The dataset")],
    responses={
        200: ("Its summary", of(SummaryV1)),
        404: "No such dataset, or one the caller may not read",
        **PUBLIC_REFUSALS,
    },
)


# ── Files ────────────────────────────────────────────────────────────────────


@dataset_api_bp.route("/api/v1/datasets/<int:dataset_id>/files", methods=["GET"])
@api_resource(READ, DATASET, public=True)
def api_list_files(dataset):
    """List files in a dataset."""
    try:
        wanted = page_request()
    except InvalidPage as exc:
        return exc.answer()
    files = dataset.files()
    return jsonify(
        page_body(wanted, len(files), "files", FileV1.many(paged_list(files, wanted)))
    )


api_list_files.openapi = operation(
    "List the files of a dataset",
    scope=READ,
    public=True,
    parameters=[path_parameter("dataset_id", "The dataset"), *PAGE_PARAMETERS],
    responses={
        200: ("A page of its files", page_schema("FilePageV1", "files", of(FileV1))),
        400: "A page out of range (invalid_page)",
        404: "No such dataset, or one the caller may not read",
        **PUBLIC_REFUSALS,
    },
)


@dataset_api_bp.route("/api/v1/files/<int:file_id>", methods=["GET"])
@api_resource(READ, FILE, public=True)
def api_file_detail(file):
    """Get file details."""
    return jsonify(FileV1.dump(file))


api_file_detail.openapi = operation(
    "Get a file",
    scope=READ,
    public=True,
    tags=("Files",),
    parameters=[path_parameter("file_id", "The file")],
    responses={
        200: ("The file", of(FileV1)),
        404: "No such file, or one of a dataset the caller may not read",
        **PUBLIC_REFUSALS,
    },
)


@dataset_api_bp.route("/api/v1/files/<int:file_id>/raw", methods=["GET"])
@api_resource(READ, FILE, public=True)
def api_file_raw(file):
    """Get raw file content."""
    try:
        content = required("StorageService").read_text(file)
    except Exception as exc:  # noqa: BLE001 - v1 answers it as a 500
        return error(str(exc), 500)
    return content, 200, {"Content-Type": "text/plain; charset=utf-8"}


api_file_raw.openapi = operation(
    "Get the content of a file",
    scope=READ,
    public=True,
    tags=("Files",),
    parameters=[path_parameter("file_id", "The file")],
    responses={
        200: "The file's text (text/plain)",
        404: "No such file, or one of a dataset the caller may not read",
        500: "The file could not be read",
        **PUBLIC_REFUSALS,
    },
)

#: When /api/v1/files/<id>/metadata was deprecated: dataset_api 0.1.0.
METADATA_DEPRECATED = datetime(2026, 10, 25, tzinfo=timezone.utc)


@dataset_api_bp.route("/api/v1/files/<int:file_id>/metadata", methods=["GET"])
@api_resource(READ, FILE, public=True)
def api_file_metadata(file):
    """Get metadata of the file's feature model."""
    # A feature model has had no metadata of its own since uvl merged the
    # UVL layer (H4), so this answers the 404 it documents for every file.
    # The route is frozen (CO-1); its removal waits for v2 (AP-8).
    meta = getattr(getattr(file, "feature_model", None), "fm_meta_data", None)
    if not meta:
        response = make_response(*error("Metadata not available", 404))
    else:
        response = make_response(jsonify(FileMetadataV1.dump(meta)))
    return deprecated(response, METADATA_DEPRECATED)


api_file_metadata.openapi = operation(
    "Get the metadata of a file's feature model",
    scope=READ,
    public=True,
    tags=("Files",),
    deprecated=True,
    description="""No feature keeps a feature model's metadata any more, so
    every file answers 404. Kept for the clients of uvlhub 2.12 until v2. A
    dataset's metadata is /api/v1/datasets/<id>.""",
    parameters=[path_parameter("file_id", "The file")],
    responses={
        200: ("Its feature model's metadata", of(FileMetadataV1)),
        404: "No such file, one the caller may not read, or no metadata (always)",
        **PUBLIC_REFUSALS,
    },
)
