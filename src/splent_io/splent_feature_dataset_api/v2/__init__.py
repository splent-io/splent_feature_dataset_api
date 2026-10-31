"""API v2 of the datasets, their files, versions, publication and transfers
(uvlhub3_analisis/12-api-v2.md).

v1 (routes.py, transfers.py) stays as it is, frozen. v2 lives beside it, on
the same blueprint, under /api/v2, and answers the way the framework's
splent_framework.api says every API of a product answers:

- **Addresses.** Nouns, no verbs. A dataset is named by its public id (a
  ULID, dataset's public_ids.py); a file and a transfer by their id, as
  text in the JSON. Publishing is ``POST .../publication``, a new version
  ``POST .../versions``, answering an offer ``PATCH /transfers/{id}`` with
  its ``status``.
- **Bodies.** snake_case, dates in UTC with ``Z``, and every object with its
  ``links`` (``self`` and what it relates to). A dataset does not carry its
  files: they are a list of their own. Each body is built from a ``V2``
  schema (schemas.py), the same one the view tells apidocs it answers
  (docs.py).
- **Lists.** Pages by key (the framework's ``paginate``), ``limit`` from 1
  to 100 and 20 by default, an opaque ``cursor`` in ``links.next`` and the
  ``Link`` header, in an order that ends in a unique column. No list loads
  everything.
- **Errors.** problem+json, raised as ``Problem``: a field that does not fit
  is named under ``errors``, and no exception's text reaches a client.
- **Tokens.** ``Authorization: Bearer`` (apikeys' bearer.py): 401 with its
  challenge without a token or with one that is not valid, 403
  ``insufficient_scope`` without the scope. What anyone may read is read
  without one, a number of calls a minute per address.
- **Reads** carry an ETag and answer 304 to a client that holds it; **POSTs
  that create** take an Idempotency-Key (dataset's idempotency.py);
  **publishing** answers 202 with the publication resource, whose state says
  how it goes.

The routes are imported by routes.py, so they are on the blueprint before it
is registered; the transfers' are added as each app registers it, in a
product with dataset_transfer alone, as v1's are.
"""

#: Where API v2 lives.
PREFIX = "/api/v2"
