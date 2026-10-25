"""What a token may do with API v1, scope by scope (AP-4).

- ``datasets:read``: read datasets, their versions, files and transfers. A
  token is not needed for what is published.
- ``datasets:write``: upload a dataset, as a draft.
- ``datasets:publish``: publish a draft or a new version of a dataset, which
  mints an identifier that cannot be taken back.
- ``datasets:transfer``: offer a dataset to another account, and answer or
  take back an offer; registered only in a product with dataset_transfer,
  whose offers they are (DL-17).
- ``datasets:delete``: delete a draft.

The keys of uvlhub 2.12, and the marketplace's, carry ``read_dataset`` and
``write_dataset``. Both stay, as aliases (apikeys' scopes.py): a key with
``write_dataset`` keeps uploading, publishing, transferring and deleting, a
client that asks for it is granted the four scopes it stands for, and a
product whose APIKEYS_SCOPES names them offers the finer ones. A product
without this feature keeps them as dataset's own scopes, while dataset
serves v1 itself.

Only ``datasets:read`` is a default: every other one lets a token change
things, so a caller only gets it by asking, and only an account whose
address is confirmed is granted it.
"""

from flask_babel import lazy_gettext as _l

from splent_io.splent_feature_apikeys.scopes import register_api_scope

READ = "datasets:read"
WRITE = "datasets:write"
PUBLISH = "datasets:publish"
TRANSFER = "datasets:transfer"
DELETE = "datasets:delete"

#: The scopes of uvlhub 2.12's keys, and what each stands for now.
LEGACY = {
    "read_dataset": (READ,),
    "write_dataset": (WRITE, PUBLISH, TRANSFER, DELETE),
}

#: The order the token form lists them in: after the command line's, before
#: what other features register.
ORDER = 50


def register_scopes(transfers: bool = True) -> None:
    """The scopes, and their aliases. ``datasets:transfer`` only with
    ``transfers``, a product that serves them (dataset_transfer): without
    it no token is offered a scope nothing asks for. ``write_dataset``
    stands for it either way, so a key of 2.12 transfers wherever a hub
    does."""
    register_api_scope(READ, _l("Read datasets, their versions and files"), ORDER)
    register_api_scope(WRITE, _l("Upload datasets as drafts"), ORDER + 1, default=False)
    register_api_scope(
        PUBLISH,
        _l("Publish datasets and their new versions, minting their identifiers"),
        ORDER + 2,
        default=False,
    )
    if transfers:
        register_api_scope(
            TRANSFER,
            _l("Offer datasets to other accounts, and answer offers"),
            ORDER + 3,
            default=False,
        )
    register_api_scope(DELETE, _l("Delete draft datasets"), ORDER + 4, default=False)
    # The labels dataset gave them while it served v1.
    register_api_scope(
        "read_dataset",
        _l("Read datasets and their files"),
        ORDER + 5,
        alias_of=LEGACY["read_dataset"],
    )
    register_api_scope(
        "write_dataset",
        _l("Upload, publish and version datasets"),
        ORDER + 6,
        alias_of=LEGACY["write_dataset"],
    )
