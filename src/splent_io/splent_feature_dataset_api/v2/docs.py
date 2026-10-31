"""What each route of API v2 tells apidocs (its ``openapi`` attribute).

docs.operation builds it, as for v1, with v2's errors: every answer from 400
on is problem+json (ProblemV2), whose ``code`` names what went wrong.
"""

from splent_framework.api import DEFAULT_LIMIT, MAX_LIMIT, PROBLEM

from splent_io.splent_feature_dataset_api import docs
from splent_io.splent_feature_dataset_api.schemas import (
    array,
    integer,
    string,
)

JSON = docs.JSON

ProblemV2 = {
    "title": "ProblemV2",
    "type": "object",
    "description": "An error, as RFC 9457 writes it",
    "required": ["type", "title", "status", "code"],
    "properties": {
        "type": string("about:blank"),
        "title": string("What kind of error it is, for a person"),
        "status": integer("The HTTP status"),
        "code": string("What went wrong, for a program"),
        "detail": string("What went wrong this time, for a person"),
        "instance": string("The path that answered it"),
        "errors": {
            "type": "object",
            "additionalProperties": string(),
            "description": "What is wrong with each field or parameter",
        },
    },
}


def operation(summary: str, *, tags=("Datasets",), **declared) -> dict:
    """docs.operation, with v2's errors."""
    return docs.operation(summary, tags=tags, errors=(PROBLEM, ProblemV2), **declared)


def query(name: str, description: str, schema: dict | None = None, **more) -> dict:
    return {
        "name": name,
        "in": "query",
        "required": False,
        "description": " ".join(description.split()),
        "schema": schema or {"type": "string"},
        **more,
    }


PUBLIC_ID = docs.path_parameter(
    "public_id", "The dataset's public id, a ULID such as 01JBX3...", "string"
)


def path_id(name: str, description: str) -> dict:
    return docs.path_parameter(name, description, "integer")


#: The parameters of every list.
PAGE = [
    query(
        "limit",
        f"How many items a page holds, from 1 to {MAX_LIMIT}",
        integer(minimum=1, maximum=MAX_LIMIT, default=DEFAULT_LIMIT),
    ),
    query(
        "cursor", "Where the page starts: the cursor in links.next of the one before"
    ),
]

IDEMPOTENCY_KEY = docs.IDEMPOTENCY_KEY


def json_body(schema) -> dict:
    """The requestBody of a call that takes a JSON object alone."""
    return {"content": {JSON: schema.openapi_body()["content"][JSON]}}


def page_of(name: str, item: dict, **extra) -> dict:
    """The JSON Schema of a page of ``item``s."""
    return {
        "title": name,
        "type": "object",
        "required": ["data", "page", "links"],
        "properties": {
            "data": array(item),
            "page": {
                "type": "object",
                "properties": {
                    "limit": integer(),
                    "total": integer("Items in every page"),
                },
            },
            "links": {
                "type": "object",
                "properties": {
                    "self": string(format="uri"),
                    "first": string("The first page", format="uri"),
                    "next": string("The page after; none on the last", format="uri"),
                },
            },
            **extra,
        },
    }


#: What every call with a token may be refused.
TOKEN_REFUSALS = {
    401: "No token, or one that is unknown, revoked or expired (invalid_token, "
    "token_revoked, token_expired), with WWW-Authenticate",
    403: "The token lacks the scope (insufficient_scope, with WWW-Authenticate), its "
    "account is not active (account_inactive), or it is limited to other "
    "datasets (token_restricted)",
}

#: What a read anyone may make may be refused besides.
PUBLIC_REFUSALS = {
    401: "A token that is unknown, revoked or expired (a read without one is answered)",
    403: TOKEN_REFUSALS[403],
    429: "Too many calls without a token from one address this minute "
    "(rate_limited); Retry-After says when to call again",
}

#: What a list refuses.
BAD_PAGE = "A limit out of range (invalid_parameter) or a cursor this list did not give (invalid_cursor)"

#: What a POST that takes an Idempotency-Key may answer besides.
IDEMPOTENCY_REFUSALS = {
    409: "A call with the same Idempotency-Key is still being answered "
    "(idempotency_key_in_progress)",
    422: "The Idempotency-Key came with another call (idempotency_key_reused)",
}
