"""How API v1 changes, and how it says a route is going (AP-7).

The policy is docs/versioning.md: v1 only grows. A key, a route, a header
or a status code a client of v1 reads keeps its meaning; what is new comes
beside it. What has to break goes to v2, which lives beside v1 under
/api/v2 for as long as the deprecation of v1 runs, and every route of v1
that v2 replaces says so on each answer:

- ``Deprecation``, the moment it was deprecated (RFC 9745);
- ``Sunset``, the moment it stops answering, once that is decided (RFC 8594);
- ``Link`` to where it is explained, ``rel="deprecation"``.

``deprecated(response, since, ...)`` adds them; apidocs marks the route
``deprecated: true`` from its ``openapi`` attribute.
"""

from datetime import datetime, timezone
from email.utils import format_datetime

#: The version of the API this feature serves, and the prefix of its routes.
API_VERSION = "1"
PREFIX = "/api/v1"


def deprecated(response, since: datetime, sunset: datetime | None = None, link=None):
    """``response`` saying its route is deprecated since ``since``, and goes
    at ``sunset`` when that is decided."""
    response.headers["Deprecation"] = f"@{int(since.timestamp())}"
    if sunset is not None:
        response.headers["Sunset"] = format_datetime(
            sunset.astimezone(timezone.utc), usegmt=True
        )
    if link:
        response.headers["Link"] = f'<{link}>; rel="deprecation"'
    return response
