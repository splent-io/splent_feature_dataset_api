"""One way to page a list of API v1 (AP-3).

Every list that pages takes ``page`` (1 or more, 1 by default) and
``per_page`` (1 to MAX_PER_PAGE, DEFAULT_PER_PAGE by default, the five v1
always answered), in a stable order its route fixes, and answers v1's keys
(``page``, ``per_page``, ``total``, ``pages`` and the items) with ``next``
and ``prev``, the addresses of the pages around it, null at either end.

A page that is not a whole number of 1 or more, or a ``per_page`` out of
range, is refused 400 ``invalid_page``. v1 read either as best it could
(``page=abc`` was page 1, ``page=0`` answered page 1 calling it 0); no
client of 2.12 sends them.
"""

from __future__ import annotations

import math
from typing import NamedTuple

from flask import jsonify, request, url_for

from splent_io.splent_feature_dataset_api.schemas import integer, nullable, string

DEFAULT_PER_PAGE = 5
MAX_PER_PAGE = 100


class PageRequest(NamedTuple):
    page: int
    per_page: int

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.per_page


class InvalidPage(ValueError):
    """``page`` or ``per_page`` out of range, ``field`` saying which."""

    def __init__(self, field: str, message: str):
        self.field = field
        super().__init__(message)

    def answer(self):
        return (
            jsonify(
                {
                    "error": str(self),
                    "code": "invalid_page",
                    "fields": {self.field: str(self)},
                }
            ),
            400,
        )


def _whole(name: str, default: int, low: int, high: int | None) -> int:
    raw = request.args.get(name)
    if raw is None or raw == "":
        return default
    text = raw.strip()
    if not text.isdigit():
        raise InvalidPage(name, _range_message(name, low, high))
    value = int(text)
    if value < low or (high is not None and value > high):
        raise InvalidPage(name, _range_message(name, low, high))
    return value


def _range_message(name: str, low: int, high: int | None) -> str:
    if high is None:
        return f"{name} must be a whole number of {low} or more."
    return f"{name} must be a whole number from {low} to {high}."


def page_request(default_per_page: int = DEFAULT_PER_PAGE) -> PageRequest:
    """The page the request asks for, or InvalidPage."""
    return PageRequest(
        _whole("page", 1, 1, None),
        _whole("per_page", default_per_page, 1, MAX_PER_PAGE),
    )


def _link(page: int) -> str:
    """The address of ``page`` of the list this request reads, with the
    same arguments but the page."""
    arguments = {**request.args.to_dict(flat=True), **(request.view_args or {})}
    arguments["page"] = page
    return url_for(request.endpoint, **arguments, _external=True)


def page_links(wanted: PageRequest, total: int) -> dict:
    """Where the page asked for stands among the ``total`` items: v1's
    page, per_page, total and pages, and the links to the pages around
    it."""
    pages = math.ceil(total / wanted.per_page) if total else 0
    return {
        "page": wanted.page,
        "per_page": wanted.per_page,
        "total": total,
        "pages": pages,
        "next": _link(wanted.page + 1) if wanted.page < pages else None,
        "prev": _link(wanted.page - 1) if wanted.page > 1 else None,
    }


def page_body(wanted: PageRequest, total: int, key: str, items: list) -> dict:
    """v1's page of ``items`` under ``key``, with the links around it."""
    return {**page_links(wanted, total), key: items}


def paged_query(query, wanted: PageRequest) -> tuple[list, int]:
    """The rows of ``query`` on the page asked for, and how many there are
    in all. The query brings its own order."""
    total = query.order_by(None).count()
    rows = query.offset(wanted.offset).limit(wanted.per_page).all()
    return rows, total


def paged_list(items: list, wanted: PageRequest) -> list:
    """The page asked for of a list already in memory."""
    return items[wanted.offset : wanted.offset + wanted.per_page]


# ── What apidocs shows ───────────────────────────────────────────────────────

PAGE_PARAMETERS = [
    {
        "name": "page",
        "in": "query",
        "required": False,
        "description": "The page, from 1",
        "schema": integer(minimum=1, default=1),
    },
    {
        "name": "per_page",
        "in": "query",
        "required": False,
        "description": f"Items a page, at most {MAX_PER_PAGE}",
        "schema": integer(minimum=1, maximum=MAX_PER_PAGE, default=DEFAULT_PER_PAGE),
    },
]


def page_schema(name: str, key: str, items: dict) -> dict:
    return {
        "title": name,
        "type": "object",
        "required": ["page", "per_page", "total", "pages", key],
        "properties": {
            "page": integer(),
            "per_page": integer(),
            "total": integer("Items in every page"),
            "pages": integer(),
            key: {"type": "array", "items": items},
            "next": nullable(string("The next page", format="uri")),
            "prev": nullable(string("The page before", format="uri")),
        },
    }
