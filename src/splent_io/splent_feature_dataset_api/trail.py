"""Every write of API v1 in the audit trail, with the token that made it
(AP-10).

Each call that changes something (an upload, a publication, a new version,
a transfer and its answers, a deletion) is recorded through the framework's
``record_event`` once it is answered, whatever the answer:

- the action, ``api.<operation>`` (``api.publish``), so the trail's screen
  narrows to them with ``api.``;
- who: the token's owner, or the account of the IDE's session;
- what on: the dataset, or the transfer, and the dataset it is about;
- how it ended: ``success`` below 400, ``denied`` for a refusal of who may
  (401, 403, 423, 429), ``failure`` otherwise, with the status and v1's
  ``code`` when the answer has one;
- the token: ``api_token_id`` and its ``token_prefix``, never the token,
  and whether the answer was the one an Idempotency-Key kept.

API v2's writes are recorded the same way, with ``api_version`` 2 in the
data: a refusal it raises (a Problem) is recorded as it is answered, and
what it acts on is the one its resource layer loaded (``g.api_target_id``),
since its addresses name a dataset by its public id.

The framework adds the request id (nginx's X-Request-ID), the endpoint, the
method, the address and the user agent. A call nobody is behind (no token,
no session, or a token that is not valid) is not recorded: a scanner would
fill the trail, and there is no account to name. Without the audit feature
nothing is kept, and nothing changes for the call.
"""

from functools import wraps

from flask import g, make_response, request
from flask_login import current_user
from splent_framework.api import Problem, problem_response
from splent_framework.audit import record_event

#: The prefix of API v2, whose records say so.
V2_PREFIX = "/api/v2/"

DENIED = {401, 403, 423, 429}


def _outcome(status: int) -> str:
    if status < 400:
        return "success"
    return "denied" if status in DENIED else "failure"


def _body(response) -> dict:
    if not response.is_json:
        return {}
    body = response.get_json(silent=True)
    return body if isinstance(body, dict) else {}


def trailed(operation, target: str = "dataset"):
    """Record each call of the view as ``api.<operation>`` on ``target``,
    the rule argument ``<target>_id`` or, for a call that makes it (the
    upload), the ``dataset_id`` its answer names. ``operation`` may be a
    function of no argument that names it for the request (v2's PATCH of a
    transfer, which accepts, declines or cancels it)."""

    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            arguments = dict(request.view_args or {})
            try:
                response = make_response(view(*args, **kwargs))
            except Problem as problem:
                response = problem_response(problem)
            name = operation() if callable(operation) else operation
            _record(f"api.{name}", target, arguments, response)
            return response

        return wrapper

    return decorator


def _record(action: str, target: str, arguments: dict, response) -> None:
    api_token = g.get("api_token")
    actor = g.get("api_user")
    if api_token is None:
        actor = current_user if current_user.is_authenticated else None
    if actor is None:
        return
    body = _body(response)
    target_id = (
        arguments.get(f"{target}_id")
        or body.get(f"{target}_id")
        or g.get("api_target_id")
    )
    data = {
        "status": response.status_code,
        "via": "token" if api_token is not None else "session",
    }
    if request.path.startswith(V2_PREFIX):
        data["api_version"] = 2
    if body.get("code"):
        data["code"] = body["code"]
    if target != "dataset" and body.get("dataset_id"):
        data["dataset_id"] = body["dataset_id"]
    if api_token is not None:
        data["api_token_id"] = api_token.id
        data["token_prefix"] = api_token.prefix
    if response.headers.get("Idempotent-Replayed") == "true":
        data["replayed"] = True
    record_event(
        action,
        target_type=target,
        target_id=target_id,
        actor=actor,
        outcome=_outcome(response.status_code),
        data=data,
    )
