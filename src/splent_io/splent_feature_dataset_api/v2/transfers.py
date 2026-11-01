"""API v2's transfers: /api/v2/transfers and /api/v2/transfers/{id}.

The offers are dataset_transfer's, as v1's (transfers.py), so these routes
are served in a product that has it alone: they are added to the blueprint
as each app registers it (``register``, from __init__.serve_transfers).

- ``GET /transfers`` lists the offers the caller made and received, newest
  first, a page at a time; ``status`` and ``direction`` narrow it.
- ``POST /transfers`` offers a dataset's lineage to another account, by its
  id or its address. The answer is the same whether or not the address has
  an account (DL-17): the offer waits, and lapses.
- ``PATCH /transfers/{id}`` with ``status`` answers it: ``accepted`` or
  ``declined`` by the account it is offered to, ``cancelled`` by the one
  that made it.
"""

from flask import g, jsonify, request
from splent_framework.api import Problem, conditional, page_answer
from splent_framework.managers.csrf_manager import exempt
from splent_framework.services.service_locator import service_proxy
from sqlalchemy import or_

from splent_io.splent_feature_dataset.access import DatasetAccessPolicy
from splent_io.splent_feature_dataset.errors import DatasetOwnershipError
from splent_io.splent_feature_dataset.models import DataSet
from splent_io.splent_feature_dataset_api.schemas import of
from splent_io.splent_feature_dataset_api.scopes import READ, TRANSFER
from splent_io.splent_feature_dataset_api.trail import trailed
from splent_io.splent_feature_dataset_api.v2 import PREFIX
from splent_io.splent_feature_dataset_api.v2 import docs as d
from splent_io.splent_feature_dataset_api.v2.resource import (
    OWNER,
    TRANSFER as OFFER,
    api_v2,
    fields_of,
    keyset_page,
    once,
    payload,
    reaches,
    restricted,
    restricted_ids,
)
from splent_io.splent_feature_dataset_api.v2.schemas import (
    TransferInV2,
    TransferPatchV2,
    TransferV2,
    link,
)

# The offers are dataset_transfer's, an optional feature: __init__ imports
# this module only in a product with it, and the guard tells the contract so.
try:
    from splent_io.splent_feature_dataset_transfer.errors import TooManyOffers
    from splent_io.splent_feature_dataset_transfer.models import (
        DatasetTransferRequest,
        DatasetTransferStatus,
        utcnow,
    )
except ImportError:
    pass

dataset_service = service_proxy("DataSetService")
transfer_service = service_proxy("TransferService")

STATUSES = [status.value for status in DatasetTransferStatus]
DIRECTIONS = ("incoming", "outgoing")

#: What PATCH answers an offer with, by the status asked, as the audit
#: trail names it.
ANSWERS = {
    DatasetTransferStatus.ACCEPTED.value: "transfer_accept",
    DatasetTransferStatus.DECLINED.value: "transfer_decline",
    DatasetTransferStatus.CANCELLED.value: "transfer_cancel",
}

TRANSFERS_TAG = ("Transfers",)


def _dump(transfer) -> dict:
    return TransferV2.dump((transfer, g.api_user.id))


def _lapse_the_overdue(user_id: int) -> None:
    """Close the caller's pending offers past their expiry before they are
    listed (TransferService.get closes one as it reads it)."""
    overdue = DatasetTransferRequest.query.filter(
        or_(
            DatasetTransferRequest.from_user_id == user_id,
            DatasetTransferRequest.to_user_id == user_id,
        ),
        DatasetTransferRequest.status == DatasetTransferStatus.PENDING,
        DatasetTransferRequest.expires_at <= utcnow(),
    ).all()
    for transfer in overdue:
        transfer_service.get(transfer.id)


def _choice(name: str, choices) -> str | None:
    value = (request.args.get(name) or "").strip()
    if value and value not in choices:
        message = "One of: " + ", ".join(choices)
        raise Problem(400, "invalid_parameter", message, errors={name: message})
    return value or None


@api_v2(READ)
def v2_transfers():
    """List the transfers this account made and received."""
    user_id = g.api_user.id
    status = _choice("status", STATUSES)
    direction = _choice("direction", DIRECTIONS)
    _lapse_the_overdue(user_id)
    query = DatasetTransferRequest.query
    if direction == "incoming":
        query = query.filter(DatasetTransferRequest.to_user_id == user_id)
    elif direction == "outgoing":
        query = query.filter(DatasetTransferRequest.from_user_id == user_id)
    else:
        query = query.filter(
            or_(
                DatasetTransferRequest.from_user_id == user_id,
                DatasetTransferRequest.to_user_id == user_id,
            )
        )
    if status:
        query = query.filter(
            DatasetTransferRequest.status == DatasetTransferStatus(status)
        )
    ids = restricted_ids()
    if ids is not None:
        query = query.join(
            DataSet, DataSet.id == DatasetTransferRequest.dataset_id
        ).filter(DataSet.lineage_root_id.in_(sorted(ids)))
    page = keyset_page(query, [(DatasetTransferRequest.id, "desc")])
    data = [_dump(transfer) for transfer in page.items]
    return conditional(page_answer(data, page), private=True)


v2_transfers.openapi = d.operation(
    "List the transfers this account made and received",
    scope=READ,
    tags=TRANSFERS_TAG,
    description="""Newest first. An offer nobody answered in time is
    cancelled.""",
    parameters=[
        d.query("status", "Only those in it: " + ", ".join(STATUSES)),
        d.query("direction", "incoming, offered to it; outgoing, offered by it"),
        *d.PAGE,
    ],
    responses={
        200: ("A page of transfers", d.page_of("TransferPageV2", of(TransferV2))),
        304: "The page has not changed since the ETag in If-None-Match",
        400: d.BAD_PAGE + ", or an unknown status or direction",
        **d.TOKEN_REFUSALS,
    },
)


@trailed("transfer_offer")
@api_v2(TRANSFER)
def v2_offer_transfer():
    """Offer a dataset and its whole lineage to another account."""
    return once(g.api_user, lambda resumed: _offer())


def _offer():
    values = fields_of(TransferInV2)
    user = g.api_user
    dataset = dataset_service.find_by_public_id(values["dataset"] or "")
    if dataset is None or not DatasetAccessPolicy().can_read(dataset, user):
        message = "No dataset of this account has that id."
        raise Problem(422, "invalid_request", message, errors={"dataset": message})
    if dataset.user_id != user.id:
        raise Problem(403, "not_owner", "Only its owner offers a dataset.")
    if not reaches(dataset):
        raise restricted()
    g.api_target_id = dataset.id
    user_id = values["user_id"]
    try:
        transfer = transfer_service.offer(
            dataset,
            user,
            email=values["email"],
            user_id=int(user_id) if user_id not in (None, "") else None,
            message=values["message"],
        )
    except TooManyOffers as exc:
        raise Problem(
            429,
            "transfer_limit",
            str(exc),
            headers={"Retry-After": str(exc.retry_after)},
        ) from None
    except DatasetOwnershipError as exc:
        raise Problem(422, "not_transferable", str(exc)) from None
    response = jsonify(_dump(transfer))
    response.status_code = 201
    response.headers["Location"] = link("v2_transfer", transfer_id=transfer.id)
    return response


v2_offer_transfer.openapi = d.operation(
    "Offer a dataset and its whole lineage to another account",
    scope=TRANSFER,
    tags=TRANSFERS_TAG,
    description="""Nothing changes owner until the account it is offered to
    accepts it. The answer is the same whether or not user_id or email names
    an account that may sign in: an offer that reaches nobody waits, and
    lapses, as any other.""",
    parameters=[d.IDEMPOTENCY_KEY],
    body=TransferInV2.openapi_body(),
    responses={
        201: ("The offer, with Location", of(TransferV2)),
        400: "A field of the wrong type (invalid_request)",
        403: "Not the owner's (not_owner), or the token cannot ("
        + d.TOKEN_REFUSALS[403]
        + ")",
        409: d.IDEMPOTENCY_REFUSALS[409],
        422: "No such dataset of this account (invalid_request), no account to "
        "offer it to, the owner itself, an offer of it pending already, or a "
        "lineage that cannot move (not_transferable), or "
        + d.IDEMPOTENCY_REFUSALS[422],
        429: "As many offers in the last day as the hub takes (transfer_limit), "
        "with Retry-After",
        401: d.TOKEN_REFUSALS[401],
    },
)


@api_v2(READ, OFFER)
def v2_transfer(transfer):
    """Get a transfer."""
    return conditional(jsonify(_dump(transfer)), private=True)


v2_transfer.openapi = d.operation(
    "Get a transfer",
    scope=READ,
    tags=TRANSFERS_TAG,
    parameters=[d.path_id("transfer_id", "The transfer")],
    responses={
        200: ("The transfer", of(TransferV2)),
        304: "It has not changed since the ETag in If-None-Match",
        404: "No such transfer, or one this account is no party to",
        **d.TOKEN_REFUSALS,
    },
)


def _answer_name() -> str:
    return ANSWERS.get(str(payload().get("status") or ""), "transfer_answer")


@trailed(_answer_name, target="transfer")
@api_v2(TRANSFER, OFFER, OWNER)
def v2_answer_transfer(transfer):
    """Accept, decline or withdraw a transfer."""
    status = fields_of(TransferPatchV2)["status"]
    user = g.api_user
    if status not in ANSWERS:
        message = "One of: " + ", ".join(ANSWERS)
        raise Problem(400, "invalid_request", message, errors={"status": message})
    if status == DatasetTransferStatus.CANCELLED.value:
        if transfer.from_user_id != user.id:
            raise Problem(
                403, "not_sender", "Only the account that offered it withdraws it."
            )
    elif transfer.to_user_id != user.id:
        raise Problem(
            403, "not_recipient", "Only the account it is offered to answers it."
        )
    try:
        if status == DatasetTransferStatus.ACCEPTED.value:
            transfer_service.accept(transfer, user)
        elif status == DatasetTransferStatus.DECLINED.value:
            transfer_service.decline(transfer, user)
        else:
            transfer_service.cancel(transfer, user)
    except DatasetOwnershipError as exc:
        raise Problem(409, "invalid_state", str(exc)) from None
    return jsonify(_dump(transfer))


v2_answer_transfer.openapi = d.operation(
    "Accept, decline or withdraw a transfer",
    scope=TRANSFER,
    tags=TRANSFERS_TAG,
    description="""status accepted takes over the whole lineage, and declined
    leaves it where it is: both by the account it is offered to. cancelled
    withdraws it, by the account that offered it.""",
    parameters=[d.path_id("transfer_id", "The pending transfer")],
    body=d.json_body(TransferPatchV2),
    responses={
        200: ("The transfer as it is now", of(TransferV2)),
        400: "A status that is none of the three (invalid_request)",
        403: "Not the account that may answer it that way (not_recipient, "
        "not_sender), or the token cannot (" + d.TOKEN_REFUSALS[403] + ")",
        404: "No such transfer, or one this account is no party to",
        409: "Answered already, lapsed, or a lineage that cannot move (invalid_state)",
        401: d.TOKEN_REFUSALS[401],
    },
)


#: The rules of v2's transfers, with their endpoints, dataset_api.<view>.
ROUTES = (
    (f"{PREFIX}/transfers", v2_transfers, ["GET"]),
    (f"{PREFIX}/transfers", v2_offer_transfer, ["POST"]),
    (f"{PREFIX}/transfers/<int:transfer_id>", v2_transfer, ["GET"]),
    (f"{PREFIX}/transfers/<int:transfer_id>", v2_answer_transfer, ["PATCH"]),
)


def register(state) -> None:
    """Add ROUTES to dataset_api_bp as an app registers it, out of that
    app's CSRF check (as v1's transfers.register)."""
    for rule, view, methods in ROUTES:
        state.add_url_rule(rule, view_func=view, methods=methods)
        exempt(view, app=state.app)
