# How the REST API changes (AP-7)

The policy of the API this feature serves, and of every feature of the
catalogue that serves part of `/api`. A client written against a version
keeps working for as long as that version is served.

## v1 only grows

`/api/v1` is frozen in what its clients read: uvlhub 2.12's marketplace
client, flamapyIDE, the scripts of its users. Within v1 a change is one of
these, and nothing else:

- **A new route**, or a new method on a route (`POST /api/v1/datasets`).
- **A new key in a body**, beside the ones there. Bodies are JSON objects
  written with their keys sorted, so a new key changes no byte of the others.
- **A new optional parameter or header** (`per_page`, `Idempotency-Key`,
  `Prefer`). Without it, the call answers as it did.
- **A new status for what v1 refused or could not answer before**, with a
  `code`: a refusal only a new feature can meet (`token_restricted`, a token
  limited to some datasets), or one that only a caller that sends the new
  parameter can meet (`invalid_page`).
- **Public reads.** A call v1 refused 401 for lack of a token may be
  answered to a caller without one, never the other way round.

A key keeps its name, its type and its meaning, a value its format, and a
status its meaning for the same call. What v1 got wrong in a way a client
can read (a `created_at` without its zone, a `download` that names uvlhub
2.12's address, the `url` of a draft that ends in `/doi/None`) stays wrong
in v1, documented in its schema (schemas.py), and is fixed in v2.

The schemas are versioned by name (`DatasetV1`), and each route tells
apidocs which one it answers with, so `/apispec_1.json` is the contract.

## Breaking changes go to v2

A change that is none of the above (a key renamed or removed, a value in
another format, a route gone, a 400 that becomes a 422) is v2's.

1. **v2 lives beside v1**, under `/api/v2`, with schemas of its own
   (`DatasetV2`). Both are served for as long as v1's deprecation runs.
2. **Each route of v1 that v2 replaces says so** on every answer:
   `Deprecation` (when it was deprecated, RFC 9745), `Sunset` (when it stops
   answering, RFC 8594, once that is decided) and `Link` to where it is
   explained, `rel="deprecation"`. apidocs marks it `deprecated`.
3. **The date of the sunset is the contract owner's**, announced in the
   changelog and to the known clients (the marketplace, flamapyIDE) before
   it is set, and at least six months after it.
4. **A route frozen by a product's contract** (uvlhub_splent's
   `frozen_urls.toml`, CO-1) is removed only once its owner takes it out of
   the manifest.

## Deprecated in v1 today

| Route | Since | Why | Sunset |
|---|---|---|---|
| `GET /api/v1/files/<id>/metadata` | dataset_api 0.1.0 | No feature keeps a feature model's metadata since uvl merged the UVL layer: every file answers 404 (AP-8) | Frozen by uvlhub's manifest; the contract owner decides |

## The address space

`/api` is laid out by feature, each owning its part: `datasets`, `me` and
`files` are this feature's; `search` is explore's; `auth` (the tokens and the
IDE's status) apikeys' and uvl's; `profile` profile's. A feature that serves
a new part of `/api` follows this policy and documents its routes with an
`openapi` attribute, as this feature does.

## Changelog

- **dataset_api 0.1.0.** v1 moves from dataset, at the same addresses and
  with the same answers. Added: `POST /api/v1/datasets` (the upload with a
  token alone), the scopes `datasets:read`, `datasets:write`,
  `datasets:publish`, `datasets:transfer` and `datasets:delete`
  (`read_dataset` and `write_dataset` stand for them), public reads of what
  is published, tokens limited to some datasets (`token_restricted`),
  `per_page`, `next` and `prev` on every list, paging of the transfers on
  request, `code` and `fields` on a body that does not fit, `Deprecation` on
  `/api/v1/files/<id>/metadata`. A `DELETE` of a dataset that does not exist
  answers v1's JSON 404 instead of the HTML error page.
- **dataset_api 0.3.0 (D21).** Added: the upload's `description_markdown`, a
  description in Markdown, which wins over `description`; the answers'
  `description_markdown` and `description_format`. `description` is still
  HTML: the description rendered and cleaned, whichever its format. A
  `description` a client sends is HTML, as 2.12 took it, kept as inherited
  HTML.
- **dataset_api 0.4.0 (DL-17).** The transfers ask dataset_transfer, and are
  served only in a product that has it; `datasets:transfer` is registered
  with it alone. Changed, as DL-17 asks and CO-1 lets (methods, statuses of
  what succeeds and keys stay): an offer to an `email` or a `user_id` with no
  account that may sign in answers 202, as any offer, where it answered 404
  or 400; `to_user_id` is null for the sender of an offer to an `email` until
  the account answers. Added: 429 `transfer_limit`, with `Retry-After`, past
  an account's offers of the day; a 400 for answering an offer that lapsed.
