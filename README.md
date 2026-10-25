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
- **The upload of any file** (H11): on a hub without the UVL layer,
  `/api/v1/datasets/upload` takes a file of any kind the hub takes, which
  hubfile's ingest takes or refuses (below).
- **Descriptions in Markdown** (D21): the upload takes `description_markdown`
  besides 2.12's `description`, and the answers add `description_markdown`
  and `description_format` (below).

## The upload

On a hub with the UVL layer (uvl's `FlamapyService`, `uploads.takes_uvl`),
the upload takes a UVL model, byte for byte as uvlhub's did: `uvl_file` or
`file`, or its text as `uvl_content` (or `content`), UTF-8, `.uvl` added to
a name without it, at most 1 MB and checked by uvl when a token sends it,
and the answer reads `feature_models_created`.

On a hub without it, it takes one file of any kind: `file` or `uvl_file`,
or its text as `content` named by `filename` (dataset's
`creation.file_draft`). Its bytes and name are kept as they came, and
hubfile's ingest decides, as for every file that comes in: its type by its
name (`HUBFILE_FILE_EXTENSIONS`; `["*"]` takes any), its size (a 413 past
what its type takes) and the type's check. `uvl_content` there is a 400:
such a hub takes no UVL model. Both answer `files_created` besides.

## The description

A dataset's description is Markdown, or the HTML uvlhub 2.12 stored, kept
as it is until its owner edits it (dataset's `descriptions.py`, D21). The
upload takes either:

| Key | What it is | Stored as |
|-----|------------|-----------|
| `description_markdown` | Markdown, the new key | `markdown`, as written |
| `description` | HTML, as a client of 2.12 sends it | `html_legacy`, cleaned by dataset's sanitiser |

With both, `description_markdown` wins, so a client that sends both is read
alike by a hub of 2.12, which knows only `description`, and by this one.
Each is at most 16,000 characters.

The answers (DatasetV1, OwnDatasetV1) keep `description` as v1 always
answered it, HTML: the description rendered and cleaned by dataset's
sanitiser, whichever its format, which a 2.12 client draws as it did. After
the keys v1 had they add `description_markdown`, the Markdown its author
wrote (null for inherited HTML), and `description_format`, `markdown` or
`html_legacy`. A client that shows the Markdown renders and cleans it as the
hub does.

## Use it in a product

```bash
splent feature:add splent_feature_dataset_api
```

It requires apikeys 0.10.0 and dataset 0.13.0: 0.11.0 stopped serving the
API itself when this feature is installed, 0.12.0 makes the upload of
any file (`creation.file_draft`) and the neutral names this feature reads
(`landing_url()`, `deposition_id()`), and 0.13.0 the description's formats
(`description_markdown`, `description_html`). Without this feature dataset still
serves v1, deprecated, in a product with apikeys.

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
