# splent_feature_dataset_api

The REST API of the datasets and their files, `/api/v1/datasets*`,
`/api/v1/me/datasets` and `/api/v1/files*`, out of
[splent_feature_dataset](https://git.splent.io/splent-io/splent_feature_dataset)
(milestone H7 of uvlhub 3.0). The routes are the ones dataset served up to
0.10.0, at the same addresses, with the same methods and the same answers:
a client of uvlhub 2.12, the marketplace's first, notices nothing. What is
new comes beside them:

- **Scopes per kind of call** (AP-4): `datasets:read`, `datasets:write`
  (upload), `datasets:publish` (publish and new-version), `datasets:transfer`
  and `datasets:delete`. uvlhub 2.12's `read_dataset` and `write_dataset` are
  aliases that stand for them: a key carried over with `write_dataset` keeps
  publishing.
- **Public reads.** What is published is read without a token, a number of
  calls a minute per address (apikeys' `APIKEYS_PUBLIC_READS_PER_MINUTE`).
- **Tokens limited to some datasets.** The token form and
  `POST /api/v1/auth/tokens` (`"resources": {"dataset": [4]}`) limit a token
  to some of its owner's lineages; it acts on those alone.
- **A resource layer** (AP-1, `resource.py`): each route names the scope,
  what it loads and who may act on it, and every refusal is v1's own.
- **Versioned schemas** (AP-2, `schemas.py`): every body is built from one,
  and the same schema is what the route tells apidocs it answers.
- **One way to page** (AP-3, `pagination.py`): `page`, `per_page` (1 to 100),
  and `next` and `prev`.
- **A trail of every write** (AP-10, `trail.py`), with the token that made
  it, through the framework's `record_event` (kept by splent_feature_audit).
- **A written versioning policy** (AP-7): [docs/versioning.md](docs/versioning.md).

## Use it in a product

```bash
splent feature:add splent_feature_dataset_api
```

It requires apikeys 0.10.0 and dataset 0.11.0, the release that stops
serving the API itself when this feature is installed. Without this feature
dataset 0.11.0 still serves v1, deprecated, in a product with apikeys; 0.12.0
no longer will.

The line's model gets the node and its constraints from
[docs/openhubs_spl.uvl.patch](docs/openhubs_spl.uvl.patch): `dataset_api =>
apikeys`, `auth` and `dataset`, and dataset no longer requires apikeys.

### Settings

None of its own. apikeys' decide what a token is offered and how many calls a
caller without one makes:

| Setting | Of | |
|---|---|---|
| `APIKEYS_SCOPES` | apikeys | An alias names what it stands for: `["read_dataset", "write_dataset"]` offers the five `datasets:*` |
| `APIKEYS_DEFAULT_SCOPES` | apikeys | `["read_dataset"]` grants `datasets:read` |
| `APIKEYS_PUBLIC_READS_PER_MINUTE` | apikeys | 60 by default; 0 asks every caller for a token |
| `APIKEYS_HEADER_ALIASES` | apikeys | `["X-API-Key"]` for the marketplace's client |
| `DATASET_PUBLISH_WAIT` | dataset | How long publish and new-version wait for the identifier |

### What moved, for a product's contract

Each rule keeps its methods; its endpoint goes from `dataset.<view>` to
`dataset_api.<view>`, the view's name unchanged (`dataset.api_publish_dataset`
is `dataset_api.api_publish_dataset`). uvl's CORS on
`/api/v1/datasets/upload` for flamapyIDE is by path, so it follows.

## Develop

```bash
splent feature:test dataset_api --with dataset --with apikeys
splent feature:contract dataset_api
```

## Release

```bash
splent feature:release splent_feature_dataset_api --dry-run --bump minor
splent feature:release splent_feature_dataset_api
```

Release apikeys and dataset first: this feature's neutral app takes their
newest releases.
