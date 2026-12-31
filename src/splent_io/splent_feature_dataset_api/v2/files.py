"""API v2's files: /api/v2/datasets/{public_id}/files, /api/v2/files/{id}
and its content.

A file is read by whoever may read its dataset (dataset's access policy),
and is not there for anyone else. Its content is hubfile's storage's, sent
with send_file's conditional answer: an ETag (the SHA-256 of the content
when the hub knows it), 304 to a client that holds it, and ranges (206). A
product without hubfile has no file.
"""

from flask import jsonify, make_response, request
from splent_framework.api import Page, Problem, conditional, page_answer, read_limit

from splent_io.splent_feature_dataset.access import DatasetAccessPolicy
from splent_io.splent_feature_dataset.stacked import optional
from splent_io.splent_feature_dataset_api import dataset_api_bp
from splent_io.splent_feature_dataset_api.repositories import hubfile_model
from splent_io.splent_feature_dataset_api.schemas import of
from splent_io.splent_feature_dataset_api.scopes import READ
from splent_io.splent_feature_dataset_api.services import DatasetApiService
from splent_io.splent_feature_dataset_api.v2 import PREFIX
from splent_io.splent_feature_dataset_api.v2 import docs as d
from splent_io.splent_feature_dataset_api.v2.resource import (
    DATASET,
    FILE,
    api_v2,
    keyset_page,
    vary,
)
from splent_io.splent_feature_dataset_api.v2.schemas import FileV2

FILES_TAG = ("Files",)


@dataset_api_bp.route(f"{PREFIX}/datasets/<public_id>/files", methods=["GET"])
@api_v2(READ, DATASET, public=True)
def v2_dataset_files(dataset):
    """List the files of a dataset."""
    query = DatasetApiService().files_of(dataset)
    if query is None:
        # A product without hubfile: no dataset has a file.
        page = Page(items=[], limit=read_limit(), total=0)
    else:
        page = keyset_page(query, [(hubfile_model().id, "asc")])
    public = DatasetAccessPolicy.is_public(dataset)
    return vary(
        conditional(page_answer(FileV2.many(page.items), page), private=not public)
    )


v2_dataset_files.openapi = d.operation(
    "List the files of a dataset",
    scope=READ,
    public=True,
    tags=FILES_TAG,
    description="In the order they were added.",
    parameters=[d.PUBLIC_ID, *d.PAGE],
    responses={
        200: ("A page of its files", d.page_of("FilePageV2", of(FileV2))),
        304: "The page has not changed since the ETag in If-None-Match",
        400: d.BAD_PAGE,
        404: "No such dataset, or one the caller may not read",
        **d.PUBLIC_REFUSALS,
    },
)


@dataset_api_bp.route(f"{PREFIX}/files/<int:file_id>", methods=["GET"])
@api_v2(READ, FILE, public=True)
def v2_file(file):
    """Get a file."""
    public = DatasetAccessPolicy.is_public(file.dataset)
    return vary(conditional(jsonify(FileV2.dump(file)), private=not public))


v2_file.openapi = d.operation(
    "Get a file",
    scope=READ,
    public=True,
    tags=FILES_TAG,
    parameters=[d.path_id("file_id", "The file")],
    responses={
        200: ("The file", of(FileV2)),
        304: "It has not changed since the ETag in If-None-Match",
        404: "No such file, or one of a dataset the caller may not read",
        **d.PUBLIC_REFUSALS,
    },
)


@dataset_api_bp.route(f"{PREFIX}/files/<int:file_id>/content", methods=["GET"])
@api_v2(READ, FILE, public=True)
def v2_file_content(file):
    """Download the content of a file."""
    storage = optional("StorageService")
    if storage is None or not storage.exists(file):
        raise Problem(404, "content_missing", "The content of this file is missing.")
    download = (request.args.get("download") or "").lower() in ("1", "true", "yes")
    response = make_response(
        storage.send(
            file,
            as_attachment=download,
            conditional=True,
            etag=file.content_sha256 or True,
        )
    )
    public = DatasetAccessPolicy.is_public(file.dataset)
    response.headers["Cache-Control"] = (
        "public, max-age=60" if public else "private, no-cache"
    )
    return vary(response)


v2_file_content.openapi = d.operation(
    "Download the content of a file",
    scope=READ,
    public=True,
    tags=FILES_TAG,
    description="""Its bytes as they were uploaded, with an ETag (the SHA-256
    of the content when the hub knows it) and Last-Modified: If-None-Match
    is answered 304, and a Range 206 with that part.""",
    parameters=[
        d.path_id("file_id", "The file"),
        d.query("download", "true to have it as an attachment"),
    ],
    responses={
        200: "The content",
        206: "The part a Range asked for",
        304: "It has not changed since the ETag in If-None-Match",
        404: "No such file, one of a dataset the caller may not read, or its "
        "content missing in the storage (content_missing)",
        416: "A Range outside the file",
        **d.PUBLIC_REFUSALS,
    },
)
