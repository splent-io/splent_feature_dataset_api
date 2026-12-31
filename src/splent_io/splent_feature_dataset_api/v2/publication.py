"""API v2's publication: /api/v2/datasets/{public_id}/publication, and the
new version of POST .../versions.

Publishing mints an identifier at a provider, which takes long. So POST
.../publication claims the dataset, starts the publication in the
background and answers 202 at once (the framework's ``accepted``), with
``Location`` at the publication itself, whose GET reads how it stands from
the dataset (its status and publication_error, publishing.py): ``pending``,
``published``, ``failed``, or ``under_review`` on a hub that reviews what it
publishes. No task of this process is named: another worker of the app
answers the GET as well.

Publishing goes through dataset's PublishDataset, v1's way (routes._publish)
with its refusals as problem+json:

- the hub's policy holds it (paused, an address to confirm, nobody to
  review): 423 with the policy's code, nothing minted, Retry-After when it
  says; one it sends to review is a 423 ``publication_under_review`` too,
  whose Location is the publication to follow;
- too many publications of the account under way: 429
  ``publication_throttled``;
- the provider not set up or not reachable: its status (502, 503) and code;
- a dataset that cannot be published (no file, no author): 422
  ``not_publishable``; one published already, 409 ``already_published``.

A publication under way already is not started again: the POST answers 202
with how it stands. With an Idempotency-Key, a call sent again finds where
the first one got to.
"""

import logging

from flask import g, jsonify
from splent_framework.api import Problem, accepted, conditional
from splent_framework.services.service_locator import service_proxy

from splent_io.splent_feature_dataset.access import DatasetAccessPolicy
from splent_io.splent_feature_dataset.errors import (
    DatasetMetadataUpdateError,
    DatasetMetadataValidationError,
    DatasetStateError,
)
from splent_io.splent_feature_dataset.models import DatasetStatus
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
from splent_io.splent_feature_dataset_api import dataset_api_bp
from splent_io.splent_feature_dataset_api.answers import POLL_AFTER
from splent_io.splent_feature_dataset_api.schemas import of
from splent_io.splent_feature_dataset_api.scopes import PUBLISH, READ
from splent_io.splent_feature_dataset_api.services import DatasetApiService
from splent_io.splent_feature_dataset_api.trail import trailed
from splent_io.splent_feature_dataset_api.uploads import (
    NOT_UTF8,
    TOO_LARGE,
    UVL_MAX_BYTES,
    check_uvl,
    takes_uvl,
)
from splent_io.splent_feature_dataset_api.v2 import PREFIX
from splent_io.splent_feature_dataset_api.v2 import docs as d
from splent_io.splent_feature_dataset_api.v2.datasets import dump, v2_new_version
from splent_io.splent_feature_dataset_api.v2.resource import (
    DATASET,
    OWNER,
    api_v2,
    fields_of,
    once,
    vary,
)
from splent_io.splent_feature_dataset_api.v2.schemas import (
    DatasetV2,
    NewVersionInV2,
    PublicationV2,
    PublishInV2,
    link,
)

logger = logging.getLogger(__name__)

lineage_service = service_proxy("LineageService")


def where(dataset) -> str:
    """The address of ``dataset``'s publication."""
    return link("v2_publication", public_id=dataset.public_id)


@dataset_api_bp.route(f"{PREFIX}/datasets/<public_id>/publication", methods=["GET"])
@api_v2(READ, DATASET, public=True)
def v2_publication(dataset):
    """How the publication of a dataset stands."""
    public = DatasetAccessPolicy.is_public(dataset)
    return vary(conditional(jsonify(PublicationV2.dump(dataset)), private=not public))


v2_publication.openapi = d.operation(
    "How the publication of a dataset stands",
    scope=READ,
    public=True,
    description="""What POST .../publication answers 202 with, and where its
    Location leads: state says how it goes, and error why a failed one did
    not end. Ask again after Retry-After seconds while it is pending.""",
    parameters=[d.PUBLIC_ID],
    responses={
        200: ("Its publication", of(PublicationV2)),
        304: "It has not changed since the ETag in If-None-Match",
        404: "No such dataset, or one the caller may not read",
        **d.PUBLIC_REFUSALS,
    },
)


# ── What a publication that did not start answers ────────────────────────────


def _retry(seconds) -> dict:
    return {"Retry-After": str(int(seconds))} if seconds else {}


def held(exc: PublicationHeld, dataset=None) -> Problem:
    """423: the hub's policy holds the publication, and nothing was minted.
    One sent to review names the publication to follow."""
    headers = _retry(exc.retry_after)
    if dataset is not None:
        headers["Location"] = where(dataset)
    return Problem(423, exc.code, exc.message, headers=headers)


def refused(exc) -> Problem:
    """The Problem of a publication that did not happen."""
    if isinstance(exc, PublicationHeld):
        return held(exc)
    if isinstance(exc, PublicationThrottled):
        return Problem(
            429, "publication_throttled", str(exc), headers=_retry(exc.retry_after)
        )
    if isinstance(exc, (ProviderError, PublicationFailed)):
        return Problem(
            exc.http_status,
            exc.code,
            exc.user_message,
            headers=_retry(exc.retry_after),
        )
    if isinstance(exc, DatasetStateError):
        return Problem(409, "invalid_state", str(exc))
    return Problem(422, "not_publishable", str(exc))


def standing(dataset, state: str, error=None):
    """The answer of a publication once it is asked for: 200 when it is
    published already, 202 while it goes on, and the refusal of one sent to
    review or that failed."""
    if state == PUBLISHED:
        response = jsonify(PublicationV2.dump(dataset))
        response.headers["Content-Location"] = where(dataset)
        return response
    if state == PUBLISHING:
        return accepted(
            where(dataset), PublicationV2.dump(dataset), retry_after=POLL_AFTER
        )
    if state == SUBMITTED:
        raise held(UnderReview(), dataset)
    raise refused(PublicationFailed(error))


# ── POST .../publication ─────────────────────────────────────────────────────


@dataset_api_bp.route(f"{PREFIX}/datasets/<public_id>/publication", methods=["POST"])
@trailed("publish")
@api_v2(PUBLISH, DATASET, OWNER)
def v2_publish(dataset):
    """Publish a draft dataset."""
    return once(g.api_user, lambda resumed: _publish(dataset, resumed))


def _publish(dataset, resumed: bool):
    """The publication of ``dataset``. ``resumed``: a call with the same
    Idempotency-Key ran before and did not settle, so a dataset published
    since is that call's answer."""
    if dataset.is_synchronized():
        if resumed and dataset.is_published():
            return standing(dataset, PUBLISHED)
        problem = Problem(
            409, "already_published", "This dataset is published already."
        )
        problem.headers["Location"] = where(dataset)
        raise problem
    values = fields_of(PublishInV2)
    DatasetApiService().keep_the_declaration(
        dataset, values["authors_declared"], g.api_user
    )
    provider = (values["provider"] or "").strip() or None
    try:
        # A pause refuses it and sends nothing to review: a client cannot
        # follow a review it did not ask for.
        outcome = PublishDataset().request(
            dataset,
            provider=provider,
            asynchronous=True,
            submit_when_paused=False,
        )
    except (
        PublicationHeld,
        PublicationThrottled,
        ProviderError,
        DatasetMetadataValidationError,
    ) as exc:
        raise refused(exc) from None
    return standing(outcome.dataset or dataset, outcome.state, outcome.error)


_HELD = """The hub's policy holds the publication, and nothing was minted.
code says why: publication_paused while publication is paused (with
Retry-After; send it again later), email_unconfirmed for an owner whose
address is to be confirmed, publication_review_unavailable for a hub with
nobody to review, and publication_under_review for a dataset sent to review,
published once a curator approves it: Location is its publication."""

v2_publish.openapi = d.operation(
    "Publish a draft dataset",
    scope=PUBLISH,
    description="""Mints the dataset's identifier at its provider (a DOI at
    Zenodo), which cannot be taken back. Answers 202 at once, with Location
    at the publication, whose state says when it is published; a dataset
    being published already is answered the same, and nothing is started
    again. With an Idempotency-Key, a call sent again answers how the first
    one ended.""",
    parameters=[d.PUBLIC_ID, d.IDEMPOTENCY_KEY],
    body=PublishInV2.openapi_body(),
    responses={
        200: (
            "Published already, by the call an Idempotency-Key names",
            of(PublicationV2),
        ),
        202: ("Under way: Location is the publication to follow", of(PublicationV2)),
        400: "A field of the wrong type (invalid_request)",
        403: "Not the owner's (not_owner), or the token cannot ("
        + d.TOKEN_REFUSALS[403]
        + ")",
        404: "No such dataset, or one the caller may not read",
        409: "Published already (already_published), a state that cannot be "
        "published (invalid_state), or " + d.IDEMPOTENCY_REFUSALS[409],
        422: "It cannot be published: no file, no author while it is not "
        "anonymous, no provider (not_publishable); the provider refused its "
        "metadata (provider_validation); or " + d.IDEMPOTENCY_REFUSALS[422],
        423: _HELD,
        429: "Too many publications of this account under way at once "
        "(publication_throttled), with Retry-After",
        502: "Publishing is not set up on this hub (provider_auth)",
        503: "The provider could not be reached (provider_unavailable)",
        401: d.TOKEN_REFUSALS[401],
    },
)


# ── POST .../versions ────────────────────────────────────────────────────────


def _checked_model(uploaded) -> None:
    """On a hub of UVL models, the model of a new version is checked before
    the provider is asked, as v1 checks it: a new version mints a permanent
    identifier, so what does not parse is refused here."""
    if not takes_uvl():
        return
    raw = uploaded.read()
    uploaded.stream.seek(0)
    if len(raw) > UVL_MAX_BYTES:
        raise Problem(413, "too_large", TOO_LARGE)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Problem(422, "invalid_model", NOT_UTF8) from None
    problem = check_uvl(text, uploaded.filename)
    if problem:
        raise Problem(422, "invalid_model", problem)


def _version_standing(version):
    """The answer of a new version: 201 with the version once it is
    published, 202 with its publication while that goes on, and the
    refusal of one sent to review or that failed."""
    status = version.get_status()
    if version.is_published():
        response = jsonify(dump(version))
        response.status_code = 201
        response.headers["Location"] = link("v2_dataset", public_id=version.public_id)
        return response
    if status is DatasetStatus.SUBMITTED:
        raise held(UnderReview(), version)
    if status is DatasetStatus.FAILED:
        raise refused(PublicationFailed(version.publication_error))
    return accepted(where(version), PublicationV2.dump(version), retry_after=POLL_AFTER)


def new_version(dataset, resumed: bool):
    """The new version of ``dataset`` (POST .../versions). ``resumed`` as
    for _publish: the version a call with the same key started answers for
    it."""
    if resumed and dataset.dataset_versions:
        successor = max(
            dataset.dataset_versions, key=lambda v: (v.dataset_version or 1, v.id)
        )
        return _version_standing(successor)
    values = fields_of(NewVersionInV2)
    uploaded = values["file"]
    if uploaded is None:
        message = "Send the file of the new version as file."
        raise Problem(400, "invalid_request", message, errors={"file": message})
    _checked_model(uploaded)
    try:
        version = lineage_service.new_version(
            dataset,
            uploaded,
            g.api_user,
            asynchronous=True,
            submit_when_paused=False,
            replaces=values["replaces"] or None,
        )
    except (
        PublicationHeld,
        PublicationThrottled,
        ProviderError,
        PublicationFailed,
        DatasetMetadataValidationError,
    ) as exc:
        raise refused(exc) from None
    except DatasetMetadataUpdateError as exc:
        raise Problem(422, "not_publishable", str(exc)) from None
    g.api_target_id = dataset.id
    return _version_standing(version)


v2_new_version.openapi = d.operation(
    "Publish a new version of a published dataset",
    scope=PUBLISH,
    description="""The new version holds every file of the version it comes
    from, and the uploaded file replaces the one at its path, or the only
    file of a dataset that has one, and joins the others otherwise; replaces
    names the file it replaces. It mints the new version's identifier at the
    provider of the dataset, which cannot be taken back: the answer is 202
    with Location at the new version's publication while that goes on, or
    201 with Location at the new version once it is published. A version
    that fails before anything was minted is removed again.""",
    parameters=[d.PUBLIC_ID, d.IDEMPOTENCY_KEY],
    body=NewVersionInV2.openapi_body(json=False),
    responses={
        201: ("The new version, published", of(DatasetV2)),
        202: ("The new version's publication, under way", of(PublicationV2)),
        400: "No file, or a field of the wrong type (invalid_request)",
        403: "Not the owner's (not_owner), or the token cannot ("
        + d.TOKEN_REFUSALS[403]
        + ")",
        404: "No such dataset, or one the caller may not read",
        409: "A state that cannot be versioned (invalid_state), or "
        + d.IDEMPOTENCY_REFUSALS[409],
        413: "A UVL model over 1 MB (too_large)",
        422: "A model that does not parse (invalid_model), a dataset not "
        "published yet or a replaces it does not have (not_publishable), the "
        "provider refused the metadata, or " + d.IDEMPOTENCY_REFUSALS[422],
        423: _HELD + " A new version sent to review is made, and Location is its "
        "publication; one held otherwise was not made.",
        429: "Too many publications of this account under way at once",
        502: "Publishing is not set up on this hub",
        503: "The provider could not be reached",
        401: d.TOKEN_REFUSALS[401],
    },
)
