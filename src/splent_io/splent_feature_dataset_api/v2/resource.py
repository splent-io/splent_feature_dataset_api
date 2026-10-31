"""The resource layer of API v2: v1's (resource.py), answering as v2 does.

A route says what it needs, and the layer does the rest the same way for
every route::

    @dataset_api_bp.route("/api/v2/datasets/<public_id>/publication", methods=["POST"])
    @api_v2(PUBLISH, DATASET, OWNER)
    def v2_publish(dataset):
        ...

1. **The token** (apikeys' bearer.py): problem+json with its challenge for
   one that is missing, not valid or without the scope. With ``public=True``
   a caller without a token is let through as nobody, a number of calls a
   minute per address.
2. **What the route acts on**, loaded from the rule's argument (a dataset by
   its public id or by DOI, a file, a transfer) and handed to the view in
   its place.
3. **Who may**: READ, the caller may read it (dataset's access policy, or
   being a party to a transfer); OWNER, besides, the caller owns it. A
   caller who may not read it is told it does not exist (404), so its id
   gives nothing away; one who reads it and does not own it is answered 403
   ``not_owner``. Then **the token's reach**: a token limited to some
   datasets acts on those alone (403 ``token_restricted``), and reads the
   rest only where anyone may.

The view is out of CSRF, as v1's are: a token admits its caller, never a
browser's cookies. What it acts on is left in ``g.api_target_id`` for the
audit trail (trail.py).
"""

from __future__ import annotations

from functools import wraps
from typing import Callable, NamedTuple

from flask import g, make_response, request
from splent_framework.api import Problem, paginate, problem_response, read_limit
from splent_framework.managers.csrf_manager import exempt
from splent_framework.services.service_locator import service_proxy
from sqlalchemy import and_, or_

from splent_io.splent_feature_apikeys.bearer import authenticate
from splent_io.splent_feature_dataset.access import DatasetAccessPolicy
from splent_io.splent_feature_dataset.idempotency import REPLAYED, answer_once
from splent_io.splent_feature_dataset.models import DataSet
from splent_io.splent_feature_dataset.stacked import optional
from splent_io.splent_feature_dataset_api.resource import (
    TOKEN_RESTRICTED,
    reaches,
    restricted_ids,
)
from splent_io.splent_feature_dataset_api.schemas import FieldErrors

READ = "read"
OWNER = "owner"

dataset_service = service_proxy("DataSetService")
transfer_service = service_proxy("TransferService")


def _may_read(dataset, user) -> bool:
    return DatasetAccessPolicy().can_read(dataset, user)


def _owns(dataset, user) -> bool:
    return dataset is not None and user is not None and dataset.user_id == user.id


class Loader(NamedTuple):
    """How a route's argument becomes what it acts on: ``argument`` is the
    rule's, ``name`` what the view receives, ``find`` loads it (None for one
    there is not, or a Problem raised), ``missing`` says there is none.
    ``dataset`` is the dataset it belongs to; ``readable`` and ``owned``
    whether the caller may read it and whether it is theirs."""

    argument: str
    name: str
    find: Callable
    missing: str
    dataset: Callable = lambda obj: obj
    readable: Callable = lambda obj, user: _may_read(obj, user)
    owned: Callable = lambda obj, user: _owns(obj, user)


def _by_doi(doi: str):
    """The dataset a DOI names. A withdrawn one answers with its
    tombstone: 410, or 451 when the law took it down."""
    dataset = dataset_service.find_by_doi(doi)
    if dataset is not None and dataset.is_withdrawn():
        if dataset.is_legally_withdrawn():
            raise Problem(
                451,
                "withdrawn",
                "This dataset was withdrawn for legal reasons.",
                title="Unavailable for legal reasons",
            )
        raise Problem(410, "withdrawn", "This dataset was withdrawn.")
    return dataset


def _file(file_id):
    """hubfile's file, None in a product without hubfile: it has none."""
    files = optional("HubfileService")
    return files.get_by_id(file_id) if files is not None else None


def _party(transfer, user) -> bool:
    return user is not None and user.id in (transfer.from_user_id, transfer.to_user_id)


DATASET = Loader(
    "public_id",
    "dataset",
    lambda value: dataset_service.find_by_public_id(value),
    "No dataset has that id.",
)
DATASET_BY_DOI = Loader("doi", "dataset", _by_doi, "No dataset has that DOI.")
FILE = Loader(
    "file_id",
    "file",
    _file,
    "No file has that id.",
    dataset=lambda file: file.dataset,
    readable=lambda file, user: _may_read(file.dataset, user),
    owned=lambda file, user: _owns(file.dataset, user),
)
# A transfer its caller is no party to does not exist as far as the token
# is concerned. Who may answer it is the view's to say, by what it asks.
TRANSFER = Loader(
    "transfer_id",
    "transfer",
    lambda value: transfer_service.get(value),
    "No transfer has that id.",
    dataset=lambda transfer: transfer.dataset,
    readable=_party,
    owned=_party,
)


def not_found(detail: str) -> Problem:
    return Problem(404, "not_found", detail)


def restricted() -> Problem:
    return Problem(
        403, TOKEN_RESTRICTED, "This API token is limited to other datasets."
    )


def api_v2(
    scope: str,
    loader: Loader | None = None,
    access: str = READ,
    *,
    public: bool = False,
    creates: bool = False,
    forbidden: str = "Only its owner may do this.",
):
    """Guard a view of API v2 (see the module doc). ``creates`` refuses a
    token limited to some datasets, which a new dataset could not be
    among; ``forbidden`` is the detail of the 403 of a caller who reads
    what it acts on and does not own it."""

    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            authenticate(scope, public=public)
            user = g.get("api_user")
            if creates and restricted_ids() is not None:
                raise Problem(
                    403,
                    TOKEN_RESTRICTED,
                    "A token limited to some datasets cannot make another one.",
                )
            if loader is None:
                return view(*args, **kwargs)
            found = loader.find(kwargs.pop(loader.argument))
            if found is None or not loader.readable(found, user):
                raise not_found(loader.missing)
            dataset = loader.dataset(found)
            if access == READ:
                # What anyone may read stays readable with a limited token.
                if not reaches(dataset) and not DatasetAccessPolicy.is_public(dataset):
                    raise not_found(loader.missing)
            else:
                if not loader.owned(found, user):
                    raise Problem(403, "not_owner", forbidden)
                if not reaches(dataset):
                    raise restricted()
            g.api_target_id = getattr(found, "id", None)
            kwargs[loader.name] = found
            return view(*args, **kwargs)

        return exempt(wrapper)

    return decorator


# ── What the token reads ─────────────────────────────────────────────────────


def readable_clause():
    """A filter on ``datasets`` keeping what the caller may read, narrowed
    for a token limited to some lineages to what anyone may read and
    those."""
    clause = DatasetAccessPolicy().readable_clause(g.get("api_user"))
    ids = restricted_ids()
    if ids is None:
        return clause
    return or_(
        DatasetAccessPolicy.public_clause(),
        and_(clause, DataSet.lineage_root_id.in_(sorted(ids))),
    )


def private() -> bool:
    """Whether the answer depends on who asks: a caller with a token."""
    return g.get("api_user") is not None


def vary(response):
    """Say a cache that the answer may change with the token."""
    response.vary.add("Authorization")
    return response


# ── What a request sends ─────────────────────────────────────────────────────


def fields_of(schema) -> dict:
    """The fields ``schema`` reads from the request, or a 400 naming the
    ones that do not fit."""
    try:
        return schema.read(request)
    except FieldErrors as exc:
        raise Problem(400, "invalid_request", str(exc), errors=exc.errors) from None


def payload() -> dict:
    """The request's JSON object, or {} for a form."""
    body = request.get_json(silent=True) if request.is_json else None
    return body if isinstance(body, dict) else {}


# ── Pages ────────────────────────────────────────────────────────────────────


def sort_of(allowed: dict, default: str, unique) -> list:
    """The order the request's ``sort`` asks for (``-published_at,title``:
    each key of ``allowed``, a minus for the other way), or ``default``,
    ended by the ``unique`` column, so the order is total. A key it does
    not know is a 400."""
    raw = (request.args.get("sort") or "").strip() or default
    order, seen = [], set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        key = part.lstrip("+-")
        if key not in allowed:
            message = (
                "Keys among "
                + ", ".join(sorted(allowed))
                + ", comma separated, each with a minus in front for the other way."
            )
            raise Problem(400, "invalid_parameter", message, errors={"sort": message})
        if key in seen:
            continue
        seen.add(key)
        order.append((allowed[key], "desc" if part.startswith("-") else "asc"))
    order.append((unique, "asc"))
    return order


def keyset_page(query, order: list, *, total: bool = True):
    """The page of ``query`` the request asks for (``limit``, ``cursor``),
    in ``order``. The order's columns are read off each row for the
    cursor, so they are added to the rows, and a column of a joined table
    (a dataset's title) orders it as one of its own would."""
    page = paginate(
        query.add_columns(*[column for column, _ in order]),
        order,
        read_limit(),
        request.args.get("cursor"),
        total=total,
    )
    page.items = [row[0] for row in page.items]
    return page


# ── Idempotency-Key ──────────────────────────────────────────────────────────

#: What dataset's answer_once refuses with, by its code.
IDEMPOTENCY_REFUSALS = (
    "idempotency_key_invalid",
    "idempotency_key_reused",
    "idempotency_key_in_progress",
)


def once(user, call):
    """``call(resumed)``'s answer under the request's Idempotency-Key
    (dataset's answer_once), its refusals as problem+json. A refusal the
    call raises keeps nothing under the key, and the same key runs the call
    again; but one that does not settle it (a 423 of a publication sent to
    review, a 5xx) is answered through answer_once, which keeps the key
    pending, so the same key finds where the call got to (``resumed``). An
    answer kept is given back with its Location."""

    def attempt(resumed):
        try:
            return call(resumed)
        except Problem as problem:
            if problem.status == 423 or problem.status >= 500:
                return problem_response(problem)
            raise

    response = make_response(answer_once(user, attempt))
    if response.headers.get(REPLAYED) == "true":
        body = response.get_json(silent=True) or {}
        location = (body.get("links") or {}).get("self")
        if response.status_code == 201 and location:
            response.headers["Location"] = location
        return response
    if (
        response.status_code in (400, 409, 422)
        and response.mimetype == "application/json"
    ):
        body = response.get_json(silent=True) or {}
        if body.get("code") in IDEMPOTENCY_REFUSALS:
            headers = {}
            if response.headers.get("Retry-After"):
                headers["Retry-After"] = response.headers["Retry-After"]
            raise Problem(
                response.status_code,
                body["code"],
                str(body.get("error") or ""),
                headers=headers,
            )
    return response
