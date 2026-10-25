"""What publish and new-version answer, whatever happened (PB-2, PB-4, D5).

The two calls that mint a record keep v1's contract with the clients that
call them, the marketplace's uvlhub.py first (D5 (a)): 200 only with the
identifier minted, after waiting for the publication at most
DATASET_PUBLISH_WAIT seconds, and 202 only to a request that says
``Prefer: respond-async``. When the wait runs out the answer is a 503,
never a 4xx: a client reads a 4xx as "nothing was minted, send it again".

What the hub's policy holds (dataset's policy.py, PB-8) is a 423, with a
``code`` that says why and a ``message`` for a person, and nothing was
minted: ``publication_paused`` while publication is paused
(DATASET_PUBLISH_PAUSED, the cutover), with Retry-After; ``email_unconfirmed``
for an owner whose address the policy wants confirmed;
``publication_under_review`` for a dataset sent to review, published once a
curator approves it, whose status_url says when; and
``publication_review_unavailable`` for a hub that reviews and has nobody to.
"""

from flask import current_app, jsonify, request, url_for

from splent_io.splent_feature_dataset.models import DataSet, DatasetStatus
from splent_io.splent_feature_dataset.policy import PublicationHeld
from splent_io.splent_feature_dataset.publication import (
    ProviderError,
    PublicationFailed,
)
from splent_io.splent_feature_dataset.publishing import PublicationThrottled

#: Seconds a client that gets the 202 of a publication under way, or the 503
#: of one that is still running, is told to wait before it asks again.
POLL_AFTER = 5
PENDING_RETRY_AFTER = 30


def preferences() -> dict:
    """The preferences of the request's Prefer header (RFC 7240), by name:
    ``respond-async`` and ``wait=<seconds>`` are the ones read here."""
    found = {}
    for header in request.headers.getlist("Prefer"):
        for token in header.split(","):
            name, _, value = token.split(";")[0].strip().partition("=")
            if name:
                found[name.strip().lower()] = value.strip().strip('"')
    return found


def asynchronous() -> bool:
    return "respond-async" in preferences()


def wait() -> float:
    """How long the call waits for the publication: DATASET_PUBLISH_WAIT,
    or less when the request's Prefer: wait says so."""
    limit = float(current_app.config.get("DATASET_PUBLISH_WAIT") or 0)
    try:
        asked = float(preferences().get("wait", ""))
    except ValueError:
        return limit
    return max(min(asked, limit), 0.0)


def status_url(dataset_id: int) -> str:
    return url_for(
        "dataset_api.api_dataset_detail", dataset_id=dataset_id, _external=True
    )


def answer(body: dict, status: int, retry_after=None, **headers):
    response = jsonify(body)
    response.status_code = status
    if retry_after:
        response.headers["Retry-After"] = str(int(retry_after))
    for name, value in headers.items():
        response.headers[name.replace("_", "-")] = value
    return response


def refused(exc):
    """What a publication that did not happen answers (PB-4): the status
    its error says (422 for what the provider refused, 502 for a hub whose
    provider is not set up, 503 for one that cannot be reached, 429 for an
    account with too many publications under way, 400 for a dataset that
    cannot be published), with the message a person reads. ``minted`` is
    false when nothing was minted and null when the provider may have
    minted and could not say: a client must not send that one again, the
    hub finds out (reconciliation)."""
    if isinstance(exc, PublicationHeld):
        return held(exc)
    if isinstance(exc, PublicationThrottled):
        return answer(
            {"error": str(exc), "code": "publication_throttled"},
            429,
            retry_after=exc.retry_after,
        )
    if isinstance(exc, (ProviderError, PublicationFailed)):
        body = {"error": exc.user_message, "code": exc.code}
        if isinstance(exc, PublicationFailed):
            body["minted"] = exc.error.get("minted", False)
        return answer(body, exc.http_status, retry_after=exc.retry_after)
    return answer({"error": str(exc)}, 400)


def held(exc: PublicationHeld, dataset: DataSet | None = None):
    """What a publication the hub's policy holds answers: 423, nothing
    minted. ``error`` is the code, as frozen_urls fixes it for the pause
    (``publication_paused``), and ``message`` says it for a person. A
    dataset sent to review names where to follow it."""
    body = {"error": exc.code, "code": exc.code, "message": exc.message}
    if dataset is not None:
        body.update(
            {
                "dataset_id": dataset.id,
                "status": dataset.status,
                "status_url": status_url(dataset.id),
            }
        )
    return answer(body, 423, retry_after=exc.retry_after)


def under_way(dataset: DataSet, asynchronous: bool, before: bool):
    """A publication that has not ended. 202 to a request that asked not to
    wait. 409 when it was under way before this request came, which then
    claimed nothing. Otherwise the wait ran out: 503, since the record may
    be minted any moment, and a 4xx would read as "send it again"."""
    body = {
        "dataset_id": dataset.id,
        "status": DatasetStatus.PUBLISHING.value,
        "status_url": status_url(dataset.id),
    }
    if before:
        return answer(
            {
                "error": "This dataset is being published already.",
                "code": "publication_in_progress",
                **body,
            },
            409,
            retry_after=POLL_AFTER,
        )
    if asynchronous:
        return answer(
            {"message": "The publication is under way.", **body},
            202,
            retry_after=POLL_AFTER,
            Location=body["status_url"],
            Preference_Applied="respond-async",
        )
    return answer(
        {
            "error": (
                "The publication is still under way, and its identifier is not "
                "known yet. Do not publish it again: its status_url says when it "
                "is published."
            ),
            "code": "publication_pending",
            **body,
        },
        503,
        retry_after=PENDING_RETRY_AFTER,
    )
