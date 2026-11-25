"""API v1's transfers: /api/v1/datasets/<id>/transfer and
/api/v1/datasets/transfers*.

The offers are splent_feature_dataset_transfer's since dataset 0.14.0
(DL-17), and these routes ask its TransferService, so they are served only
in a product that has it (serves_transfers in __init__.py): they are added
to dataset_api_bp as each app registers it (register, at the bottom), with
the endpoints they always had, ``dataset_api.api_*``. A product without it
has no transfers, and no route of them.

They answer as version 2.12's did (CO-1), with what DL-17 changes:

- An offer is a 202 whether or not ``email`` or ``user_id`` names an
  account that may sign in, where 2.12 answered 404 "Target account not
  found" and 400 "The target account is not active.": the offer is kept,
  reaches nobody and lapses. So nothing says which addresses have an
  account (A08-10).
- So, too, the ``to_user_id`` of an offer to an ``email`` is null for its
  sender until the account answers; to its recipient, and in an offer to a
  ``user_id``, it is the id, as it was.
- An account makes DATASET_TRANSFER_MAX_OFFERS_PER_DAY offers a day: one
  more is a 429 ``transfer_limit``, with Retry-After, and nothing is kept.
- An offer lapses, unanswered, DATASET_TRANSFER_EXPIRY_DAYS after it was
  made: ``cancelled`` from then on, and answering it is a 400.
"""

import importlib
import logging

from flask import g, jsonify, request
from splent_framework.managers.csrf_manager import exempt
from splent_framework.services.service_locator import service_proxy

from splent_io.splent_feature_dataset.errors import DatasetOwnershipError
from splent_io.splent_feature_dataset_api.docs import (
    TOKEN_REFUSALS,
    operation,
    path_parameter,
)
from splent_io.splent_feature_dataset_api.pagination import (
    PAGE_PARAMETERS,
    InvalidPage,
    page_links,
    page_request,
    paged_list,
)
from splent_io.splent_feature_dataset_api.resource import (
    DATASET,
    OFFER_OF_MINE,
    OFFER_TO_ME,
    OWNER,
    READ_OWNER,
    api_resource,
    error,
    reaches,
    restricted_ids,
)
from splent_io.splent_feature_dataset_api.routes import _invalid
from splent_io.splent_feature_dataset_api.schemas import (
    FieldErrors,
    LineageV1,
    TransferInV1,
    TransferListV1,
    TransferV1,
    lineage,
    of,
)
from splent_io.splent_feature_dataset_api.scopes import READ, TRANSFER
from splent_io.splent_feature_dataset_api.trail import trailed

logger = logging.getLogger(__name__)

# dataset_transfer's refusal of an account past its offers of the day. It is
# imported by name, here only: this module is imported only in a product
# that has dataset_transfer (serves_transfers), and this feature starts
# without it.
try:
    TooManyOffers = importlib.import_module(
        "splent_io.splent_feature_dataset_transfer.errors"
    ).TooManyOffers
except ImportError:  # pragma: no cover - see above
    TooManyOffers = ()

lineage_service = service_proxy("LineageService")
transfer_service = service_proxy("TransferService")

#: The code of the 429 of an account past its offers of the day.
TRANSFER_LIMIT = "transfer_limit"


@trailed("transfer_offer")
@api_resource(TRANSFER, DATASET, OWNER)
def api_transfer_dataset_ownership(dataset):
    """Offer a dataset and its whole version lineage to another account."""
    try:
        values = TransferInV1.read(request)
    except FieldErrors as exc:
        return _invalid(exc)

    try:
        transfer = transfer_service.offer(
            dataset,
            g.api_user,
            email=values["email"],
            user_id=values["user_id"],
            message=values["message"],
        )
    except TooManyOffers as exc:
        response, status = error(str(exc), 429, TRANSFER_LIMIT)
        response.headers["Retry-After"] = str(exc.retry_after)
        return response, status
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
    it can decline, and the offering account can take the offer back. The
    answer is the same whether or not email or user_id names an account that
    may sign in: an offer that reaches nobody waits, and lapses, as any
    other. The account is mailed a link to the offer.""",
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
        404: "No such dataset",
        429: "As many offers in the last day as the hub takes (transfer_limit), "
        "with Retry-After",
    },
)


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
    prev). An offer that lapsed unanswered is cancelled.""",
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
            400: "Resolved already, lapsed, or the lineage cannot be moved",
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


#: The rules of API v1's transfers, with the endpoints they always had,
#: dataset_api.<view>.
ROUTES = (
    (
        "/api/v1/datasets/<int:dataset_id>/transfer",
        api_transfer_dataset_ownership,
        ["POST"],
    ),
    ("/api/v1/datasets/transfers", api_list_dataset_transfers, ["GET"]),
    (
        "/api/v1/datasets/transfers/<int:transfer_id>/accept",
        api_accept_dataset_transfer,
        ["POST"],
    ),
    (
        "/api/v1/datasets/transfers/<int:transfer_id>/decline",
        api_decline_dataset_transfer,
        ["POST"],
    ),
    (
        "/api/v1/datasets/transfers/<int:transfer_id>/cancel",
        api_cancel_dataset_transfer,
        ["POST"],
    ),
)


def register(state) -> None:
    """Add ROUTES to dataset_api_bp as an app registers it (``state`` is
    Flask's BlueprintSetupState): __init__.serve_transfers. Each view is
    taken out of that app's CSRF check, as api_resource takes a view
    imported with no app: this module is imported once, by the first app
    that serves them."""
    for rule, view, methods in ROUTES:
        state.add_url_rule(rule, view_func=view, methods=methods)
        exempt(view, app=state.app)
