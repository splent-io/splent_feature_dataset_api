"""What each route of API v1 tells apidocs, built from its schemas (AP-2,
AP-6).

A view's ``openapi`` attribute is an OpenAPI 3.1 operation as data, which
apidocs (0.3.0 and later) publishes as it is; a product without apidocs
never reads it. ``operation`` builds one from what the route declares: the
scope its token needs, whether a caller without one reads, its parameters,
its body and its answers, each with the schema of schemas.py it is dumped
with. The security requirement names ``ApiKeyAuth``, which apidocs turns
into every way the product takes a token (Bearer, and the headers of
APIKEYS_HEADER_ALIASES), with the scope beside it.
"""

from splent_io.splent_feature_dataset_api.schemas import ErrorV1

TOKEN_SCHEME = "ApiKeyAuth"
JSON = "application/json"


def operation(
    summary: str,
    *,
    scope: str | None,
    public: bool = False,
    description: str = "",
    parameters: list | None = None,
    body: dict | None = None,
    responses: dict,
    tags=("Datasets",),
    deprecated: bool = False,
    errors: tuple = (JSON, ErrorV1),
) -> dict:
    """An OpenAPI operation. ``responses`` maps each status to its
    description, or to ``(description, schema)`` for one with a JSON body
    (an error's is ``errors``, a media type and its schema, when it gives
    none: v1's ErrorV1 by default, v2's problem+json in v2/docs.py).
    ``scope`` None: no token (the IDE's session, or the upload's sign-in
    answer, say what then)."""
    declared = {"tags": list(tags), "summary": summary}
    if description:
        declared["description"] = " ".join(description.split())
    if scope is not None:
        requirement = {TOKEN_SCHEME: [scope]}
        # An empty requirement is a caller without a token.
        declared["security"] = [{}, requirement] if public else [requirement]
    if parameters:
        declared["parameters"] = list(parameters)
    if body is not None:
        declared["requestBody"] = body
    declared["responses"] = {
        str(status): _response(status, answer, errors)
        for status, answer in responses.items()
    }
    if deprecated:
        declared["deprecated"] = True
    return declared


def _response(status: int, answer, errors: tuple = (JSON, ErrorV1)) -> dict:
    media = JSON
    if isinstance(answer, tuple):
        description, schema = answer
    elif status >= 400:
        description, (media, schema) = answer, errors
    else:
        description, schema = answer, None
    response = {"description": " ".join(description.split())}
    if schema is not None:
        response["content"] = {media: {"schema": schema}}
    return response


def path_parameter(name: str, description: str, kind: str = "integer") -> dict:
    return {
        "name": name,
        "in": "path",
        "required": True,
        "description": description,
        "schema": {"type": kind},
    }


def header(name: str, description: str) -> dict:
    return {
        "name": name,
        "in": "header",
        "required": False,
        "description": " ".join(description.split()),
        "schema": {"type": "string"},
    }


IDEMPOTENCY_KEY = header(
    "Idempotency-Key",
    "Up to 255 characters, unique per call. The same key and the same call get "
    "the first answer back for a day, with Idempotent-Replayed: true, and "
    "nothing runs again.",
)

PREFER = header(
    "Prefer",
    "respond-async to be answered 202 at once and follow status_url; "
    "wait=<seconds> to wait less than the hub does.",
)

#: The answers every call with a token may get.
TOKEN_REFUSALS = {
    401: "No token: send one as Authorization: Bearer, or in a header the hub names",
    403: "A token that is not valid (code invalid_token, token_revoked, "
    "token_expired, account_inactive), lacks the scope (insufficient_scope) or is "
    "limited to other datasets (token_restricted)",
}

#: What a public read may get besides.
PUBLIC_REFUSALS = {
    403: TOKEN_REFUSALS[403],
    429: "Too many calls without a token from one address this minute "
    "(code rate_limited); Retry-After says when to call again",
}
