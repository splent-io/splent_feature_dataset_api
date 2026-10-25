"""The resource layer of API v1 (AP-1).

A route says what it needs, and the layer does the rest the same way for
every route::

    @dataset_api_bp.route("/api/v1/datasets/<int:dataset_id>/publish", methods=["POST"])
    @api_resource(PUBLISH, DATASET, OWNER)
    def api_publish_dataset(dataset):
        ...

1. **The token** (apikeys' resolve_token): 401 without one, 403 for one
   that is not valid or lacks the scope. With ``public=True`` a caller
   without a token is let through as nobody, a number of calls a minute
   per address (AP-4), and reads what a visitor reads.
2. **What the route acts on**, loaded from the rule's argument by a Loader
   (a dataset by id or by DOI, a file, a transfer) and handed to the view
   in its place: the view never sees an id it has not checked.
3. **Who may**: READ, the caller may read it (dataset's access policy, or
   being a party to a transfer); OWNER, the caller owns it; READ_OWNER,
   both, a caller who may not read it being told it does not exist, as for
   one that does not. Then **the token's reach** (apikeys' resources.py): a
   token limited to some datasets acts on those alone, and reads the rest
   only where anyone may.

A refusal is v1's, word for word, since clients read it (CO-1): 404
``{"error": "Dataset not found"}``, 403 ``{"error": "Forbidden: you do not
own this dataset"}``. A token limited to other datasets is answered 403
``token_restricted``, a refusal only such a token, new with this feature,
can meet.

Every view the layer guards is out of CSRF: it is reached with a token, and
a browser's cookies admit nobody to it (``csrf_exempt`` below, per view).
"""

from __future__ import annotations

from functools import wraps
from typing import Callable, NamedTuple

from flask import g, jsonify
from splent_framework.managers.csrf_manager import exempt
from splent_framework.services.service_locator import service_proxy

from splent_io.splent_feature_apikeys.decorators import resolve_token
from splent_io.splent_feature_apikeys.resources import token_allows, token_restriction
from splent_io.splent_feature_dataset.access import DatasetAccessPolicy
from splent_io.splent_feature_dataset.stacked import optional

#: The kind of resource a token can be limited to (registered in __init__).
DATASET_KIND = "dataset"

READ = "read"
OWNER = "owner"
READ_OWNER = "read_owner"

NOT_OWNER = "Forbidden: you do not own this dataset"
TOKEN_RESTRICTED = "token_restricted"

dataset_service = service_proxy("DataSetService")
transfer_service = service_proxy("TransferService")


class Refused(Exception):
    """A loader's refusal, answered as it is: the tombstone of a withdrawn
    DOI, say."""

    def __init__(self, response):
        self.response = response
        super().__init__("refused")


def error(message: str, status: int, code: str | None = None, **more):
    """v1's refusal: ``error`` for a person, ``code`` for a program when
    there is one, and whatever else the refusal names."""
    body = {"error": message}
    if code:
        body["code"] = code
    body.update(more)
    return jsonify(body), status


def _may_read(dataset, user) -> bool:
    return DatasetAccessPolicy().can_read(dataset, user)


def _owns(dataset, user) -> bool:
    return dataset is not None and user is not None and dataset.user_id == user.id


class Loader(NamedTuple):
    """How a route's argument becomes what it acts on.

    ``argument`` is the rule's (``dataset_id``) and ``name`` what the view
    receives in its place (``dataset``). ``find`` loads it, None for one
    there is not, and may raise Refused. ``missing`` is v1's error for one
    there is not. ``dataset`` is the dataset it belongs to, for the token's
    reach; ``readable`` and ``owned`` say whether the caller may read it and
    whether it is theirs.
    """

    argument: str
    name: str
    find: Callable
    missing: str
    dataset: Callable = lambda obj: obj
    readable: Callable = lambda obj, user: _may_read(obj, user)
    owned: Callable = lambda obj, user: _owns(obj, user)


def _withdrawn_or_dataset(doi: str):
    """The dataset a DOI names. A withdrawn one is the DOI's tombstone in
    the API's own shape (DL-2): 410, or 451 when the law took it down."""
    dataset = dataset_service.find_by_doi(doi)
    if dataset is not None and dataset.is_withdrawn():
        status = 451 if dataset.is_legally_withdrawn() else 410
        raise Refused(error("Dataset withdrawn", status, doi=doi))
    return dataset


def _file(file_id):
    """hubfile's file, None for a product without hubfile: it has none."""
    files = optional("HubfileService")
    return files.get_by_id(file_id) if files is not None else None


def _party(transfer, user) -> bool:
    return user is not None and user.id in (transfer.from_user_id, transfer.to_user_id)


DATASET = Loader(
    "dataset_id",
    "dataset",
    lambda value: dataset_service.get_by_id(value),
    "Dataset not found",
)
DATASET_BY_DOI = Loader("doi", "dataset", _withdrawn_or_dataset, "Dataset not found")
FILE = Loader(
    "file_id",
    "file",
    _file,
    "File not found",
    dataset=lambda file: file.dataset,
    readable=lambda file, user: _may_read(file.dataset, user),
    owned=lambda file, user: _owns(file.dataset, user),
)
# A transfer a caller is no party to does not exist as far as its token is
# concerned. The two answer it as its recipient and as its sender.
OFFER_TO_ME = Loader(
    "transfer_id",
    "transfer",
    lambda value: transfer_service.get(value),
    "Transfer not found",
    dataset=lambda transfer: transfer.dataset,
    readable=_party,
    owned=lambda transfer, user: transfer.to_user_id == user.id,
)
OFFER_OF_MINE = OFFER_TO_ME._replace(
    owned=lambda transfer, user: transfer.from_user_id == user.id
)


def reaches(dataset) -> bool:
    """Whether the request's token may act on ``dataset``: it is limited to
    no dataset, or to this one's lineage (any of its versions counts, as
    the token form offers a lineage by its first version)."""
    if dataset is None:
        return True
    return token_allows(
        g.get("api_token"), DATASET_KIND, dataset.id, dataset.lineage_root_id
    )


def restricted_ids() -> frozenset[int] | None:
    """The lineages the request's token is limited to, or None."""
    return token_restriction(g.get("api_token"), DATASET_KIND)


def restricted():
    """The 403 of a token limited to other datasets."""
    return error("This API token is limited to other datasets.", 403, TOKEN_RESTRICTED)


def no_new_dataset():
    """The 403 of a token limited to some datasets asked to make one."""
    return error(
        "A token limited to some datasets cannot make another one.",
        403,
        TOKEN_RESTRICTED,
    )


def api_resource(
    scope: str,
    loader: Loader | None = None,
    access: str = READ,
    *,
    public: bool = False,
    forbidden: str = NOT_OWNER,
    creates: bool = False,
):
    """Guard a view of API v1 (see the module doc).

    ``scope`` is what the token must carry; ``loader`` what the view acts
    on, if anything; ``access`` READ, OWNER or READ_OWNER; ``public`` lets
    a caller without a token read; ``forbidden`` is v1's 403 of a caller
    who reads but does not own it; ``creates`` refuses a token limited to
    some datasets, which a new dataset could not be among.
    """

    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            _token, refusal = resolve_token(scope, public=public)
            if refusal:
                return refusal
            user = g.get("api_user")
            if creates and restricted_ids() is not None:
                return no_new_dataset()
            if loader is None:
                return view(*args, **kwargs)
            try:
                found = loader.find(kwargs.pop(loader.argument))
            except Refused as refused:
                return refused.response
            if found is None:
                return error(loader.missing, 404)
            if access in (READ, READ_OWNER) and not loader.readable(found, user):
                return error(loader.missing, 404)
            dataset = loader.dataset(found)
            if access == READ:
                # What anyone may read stays readable with a limited token.
                if not reaches(dataset) and not DatasetAccessPolicy.is_public(dataset):
                    return error(loader.missing, 404)
            else:
                if not loader.owned(found, user):
                    return error(forbidden, 403)
                if not reaches(dataset):
                    return restricted()
            kwargs[loader.name] = found
            return view(*args, **kwargs)

        return exempt(wrapper)

    return decorator
