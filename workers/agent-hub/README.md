# GAIA Agent Hub — R2 distribution Worker

A Cloudflare Worker fronting an R2 bucket. It is the cloud distribution layer for
the [Agent Hub](https://amd-gaia.ai/docs/spec/agent-hub-restructure): publishers
upload an agent's `gaia-agent.yaml` + artifact (wheel or native binary), the
Worker validates and stores them immutably, generates a server-side checksum, and
rebuilds a lightweight catalog that the `gaia agent` CLI and the Hub UI read.

Implements [#1095](https://github.com/amd/gaia/issues/1095) (Phase 3A–3C of the
Agent Hub plan). This directory is **isolated infra** — it does not import or
depend on any `src/gaia` code.

## What it does

| Route | Auth | Purpose |
|-------|------|---------|
| `POST /publish` | Bearer | Publish a new agent version (validate → scope-check → immutability-check → checksum → store → rebuild index). Form parts: `manifest` (gaia-agent.yaml text), `artifact` (wheel/binary/zip file), optional `readme` + `changelog` + `spec` + `skill` + `evaluation` + `capability_matrix` + `eval_scorecard` (markdown, rendered as the Hub page's doc tabs), optional `package_files` (JSON `{files:[{name,size_bytes}]}` listing the contents of a whole-package `.zip` artifact — surfaced as the catalog's `package`), and optional `channel` (`stable`, the default, or `next` — see *Release channels*) |
| `POST /publish/skill` | Bearer | Publish a new **skill** version (#2467). Form parts: `skill` (the full `SKILL.md` — front matter + body), `artifact` (the packaged skill directory), optional `changelog`, optional `audit` (the security-audit report JSON, #2468) |
| `POST /usage` | none (rate-limited) | Add one to the anonymous usage counts. Off until set up; see [Usage counts](#usage-counts) |
| `GET /index.json` | none | Catalog of every published package (latest version only), including the latest README + CHANGELOG + SPEC + SKILL + EVALUATION + CAPABILITY_MATRIX + scorecard markdown |
| `GET /agents/<id>/manifest.json` | none | Per-agent aggregate manifest (all versions, both channels) |
| `GET /agents/<id>/<version>/<file>` | none | Download an artifact, the raw `gaia-agent.yaml`, `README.md`, `CHANGELOG.md`, `SPEC.md`, `SKILL.md`, `EVALUATION.md`, `CAPABILITY_MATRIX.md`, or `SCORECARD.md` |
| `GET /skills/<name>/manifest.json` | none | Per-skill aggregate manifest (all versions) |
| `GET /skills/<name>/<version>/<file>` | none | Download a skill bundle, its raw `SKILL.md`, `CHANGELOG.md`, or `audit.json` |
| `POST /reindex` | Bearer (`REINDEX_TOKEN`) | Maintainer-only rebuild of `index.json` from the immutable R2 objects — the recovery path if the catalog is lost or a schema change needs backfilling (#3538). Idempotent and non-destructive; does not touch the stored artifacts or manifests. |
| `GET /health` | none | Liveness probe |

### Catalog lanes

`index.json` carries **one array** — `agents` — holding every lane, discriminated
by each entry's `type`: `agent` (default) · `app` · `component` (#1716) · `skill`
(#2467). The key keeps its historical name so every published consumer parses the
catalog unchanged; segmenting a lane is a filter, not a second document. **A
reader that renders every entry as an installable agent must filter on `type`** —
skills install through `gaia skill install`, not the agent install path.

Ids are one namespace across lanes: a skill may not shadow an agent id, and vice
versa (`409 id_conflict`).

### Release channels

Every agent-lane package has two channels. `stable` is what every client already
installs; `next` adds release candidates for testers.

- **`latest_version` is the stable channel and never names a pre-release.** Older
  clients read only `latest_version` and `versions`, so both hold stable versions
  only. RC versions live in the manifest's separate `next_versions` map.
- **`channels: { stable, next }`** is on every agent-lane catalog entry and
  per-agent manifest. `stable` always equals `latest_version`; `next` is the newest
  version on either channel, so a final newer than every RC moves both.
- **Publish to a channel** with the `channel` form part. Omitting it means
  `stable`, which is how every publish behaved before channels existed. A
  pre-release (`0.26.0-rc.1`) sent to `stable` is refused with
  `400 prerelease_on_stable`, and an unknown channel with `400 invalid_channel`.
- **A version's channel is fixed by its first publish.** Adding an artifact to it
  under the other channel is refused with `409 channel_mismatch`.
- **A package with only `next` versions is left out of `index.json`** until its
  first stable publish, because every client needs a `latest_version`. Its
  manifest is still served, with `latest_version: ""`.

### The `tui` alias

`tui` is the terminal UI's neutral id; `terminal-hub` is its old one. For one
release cycle the two are a single package:

- A read under either `agents/tui/` or `agents/terminal-hub/` serves the requested
  object, or the same path under the other id when it does not exist, so URLs
  pinned to `agents/terminal-hub/<version>/` keep working after the publisher
  moves to `tui`.
- `manifest.json` under either id is the two manifests merged. Its `id` and display
  fields come from whichever id holds the stable latest.
- `index.json` lists the pair once, under the id that holds the stable latest.
- The owner of one id owns the other, and a version may exist under only one of
  them (`409 version_exists`).

The pair is `ID_ALIASES` in [`src/storage.ts`](./src/storage.ts); remove it after
the cycle.

### Publish guarantees

- **Per-publisher auth.** Bearer token resolved against the `PUBLISH_TOKENS`
  secret's own keys only, so a token named like a built-in property
  (`constructor`) is unknown. Unknown/missing token → `401`. Missing secret →
  `500` (fails loudly; it never falls back to allow-all). `POST /reindex`
  compares its token in constant time.
- **Publisher scope.** A token may only publish under the `author` values it is
  granted (`"*"` grants any). Once an agent id exists, only a publish whose
  `author` matches the recorded owner can add versions — you cannot hijack
  someone else's agent id.
- **Version immutability (per filename).** A published artifact is never
  overwritten: re-uploading the same `agents/<id>/<version>/<filename>` is
  rejected with `409`. The record of "published" is the per-agent manifest, not
  the R2 object, so a `409` means the catalog lists that artifact. A version's
  artifact set is **append-only per distinct filename** — see *Multi-platform
  releases* below. A `409` on an artifact that already matches is the idempotent
  re-run signal a release job treats as "already published".
- **All-or-nothing publish.** The per-agent (or per-skill) manifest write is the
  commit point; every object is stored before it. A publish that fails earlier
  leaves objects no manifest lists, the catalog never shows them, and a retry
  overwrites them and commits. A retry that hits `409` re-derives `index.json`,
  so a publish that failed after its manifest committed still reaches the index.
- **Race-safe catalog writes.** Manifests and `index.json` are written with an
  R2 etag precondition (`onlyIf`). A writer that loses a race re-reads and
  re-applies its change, up to 5 attempts, then fails with
  `503 catalog_conflict`. This covers `POST /reindex` too, so running it during
  a release can't drop the release's entry.
- **Racing uploads of one filename fail loudly.** Two publishes of the same
  filename write the same R2 key, so the loser's bytes can replace the winner's
  after the winner committed. When the loser's checksum differs from the one
  the catalog lists, it gets `409 concurrent_publish_conflict` instead of
  `version_exists`, so a release job can't report it as already published.
  A re-run stays red too: when the filename is already listed, the stored
  object's R2 sha256 is compared with the listed one before `version_exists`,
  and the release publisher checks the downloaded bytes against the catalog.
- **Multi-platform releases.** A single `<id>@<version>` may hold more than one
  artifact — one per platform for a native binary (e.g. the frozen email agent
  ships four binaries under `email@0.1.0`). The first publish of a version
  creates it (and stores the immutable `gaia-agent.yaml`); each later publish
  under the same version with a *new* filename appends another artifact —
  **only if it carries the same manifest** (byte-equal, or equal once parsed, so
  line endings, comments, and key order don't matter). A different manifest is
  rejected with `409 manifest_mismatch` and the catalog is left as it was, so a
  later post cannot change a published version's `security_tier`, permissions,
  or platforms. The
  per-agent manifest's `versions[v]` records every artifact in `artifacts[]`,
  with `artifact` kept as the primary (first-published) entry for single-artifact
  (wheel) agents and catalog display.
- **Skill versions are single-shot.** A skill version is one bundle plus the
  `SKILL.md` and audit report that vouch for it, so any second
  `POST /publish/skill` to an existing version is rejected with
  `409 version_exists`, whatever its filename.
- **One skill publish per version at a time.** A skill version's files sit at
  fixed keys, so `POST /publish/skill` holds a lease (`locks/skills/<name>/<version>`,
  created with an `onlyIf` precondition) while it writes, and each file write is
  conditional on the object it saw. A second publish of the same version gets
  `409 publish_in_progress` before it writes anything; a lease older than five
  minutes belongs to a publish that died and is taken over. A publish that
  stalled past its lease gets `409 concurrent_publish_conflict` and is not
  recorded, so the catalog's hash always matches the stored files.
- **Downloads can't render as pages.** The response type comes from the file
  extension, never from the `Content-Type` the publisher sent: `.json`, `.md`,
  and `.yaml` are served inline as JSON, markdown, and YAML; everything else is
  `application/octet-stream` with `Content-Disposition: attachment`. Every
  response carries `X-Content-Type-Options: nosniff`, and objects add a
  sandboxing `Content-Security-Policy`.
- **Server-side SHA-256.** The checksum is computed by the Worker from the bytes
  it received — never trusted from the request. It is also handed to R2's `put`
  integrity check.
- **Automatic index rebuild.** After every successful publish, `index.json` is
  regenerated from all per-agent and per-skill manifests.
- **Security-audit gate (skills only).** `POST /publish/skill` refuses a skill
  claiming `community` or `verified` unless a cleared audit report rides along in
  the `audit` part; `BLOCK` is rejected (`403`), `REVIEW` is held (`409`), and an
  `experimental` skill published without a report is recorded honestly as
  `unaudited` rather than stamped `ALLOW`. Enforcement lives in
  [`src/audit.ts`](./src/audit.ts); the scanning engine that *produces* the
  verdict is `gaia skill audit`
  ([#2468](https://github.com/amd/gaia/issues/2468), `src/gaia/skills/audit/`)
  and runs publisher-side or in CI.
- **The report is bound to what it audited.** The claimed `security_tier` must
  appear in the report's `cleared_tiers`, and its `skill`, `version`, and
  `manifest_digest` must match the publish — otherwise an ALLOW earned as
  `experimental` for v1.0.0 could publish v1.1.0 as `verified`. Failures are
  `audit_tier_not_cleared` (403), `audit_skill_mismatch` (400), `audit_stale`
  (428), and `audit_digest_mismatch` (400). For a gated tier a *missing* binding
  field is refused too, or omitting it would be the bypass.
  <br />**These close replay and accident, not forgery.** The report is
  publisher-supplied and unsigned, so a hostile publisher can fabricate one whose
  every field agrees. The stored record therefore says
  `attestation: "publisher-asserted"` — read it as "self-consistent", never as
  "AMD vouches for this". An unforgeable verdict needs signing
  ([#1710](https://github.com/amd/gaia/issues/1710)) or the Worker running the
  audit itself. `content_digest` (the whole tree) is recorded but not recomputed
  here, because the tree arrives as an archive this Worker does not unpack.

## R2 bucket layout

```
index.json                                     # lightweight catalog (all lanes)
agents/<id>/manifest.json                       # per-agent aggregate (all versions, both channels)
agents/<id>/<version>/gaia-agent.yaml           # exact manifest uploaded for this version
agents/<id>/<version>/README.md                 # README markdown for this version (if published)
agents/<id>/<version>/CHANGELOG.md              # CHANGELOG markdown for this version (if published)
agents/<id>/<version>/SPEC.md                   # SPEC markdown for this version (if published)
agents/<id>/<version>/SKILL.md                  # SKILL markdown for this version (if published)
agents/<id>/<version>/EVALUATION.md             # EVALUATION markdown for this version (if published)
agents/<id>/<version>/CAPABILITY_MATRIX.md      # capability matrix markdown for this version (if published)
agents/<id>/<version>/SCORECARD.md              # eval scorecard markdown for this version (if published)
agents/<id>/<version>/<filename>                # the artifact (wheel or binary)

skills/<name>/manifest.json                     # per-skill aggregate (all versions)
skills/<name>/<version>/SKILL.md                # exact SKILL.md uploaded for this version
skills/<name>/<version>/CHANGELOG.md            # CHANGELOG markdown for this version (if published)
skills/<name>/<version>/audit.json              # security-audit report (#2468) (if supplied)
skills/<name>/<version>/<filename>              # the skill bundle artifact

locks/skills/<name>/<version>                   # publish lease, present only while a publish runs (never served)
```

An artifact shares its version directory with that version's docs, so the
artifact `<filename>` may not be one of the doc names listed above (nor
`package-files.json` for agents). Such a publish is rejected with `400
invalid_artifact`, since the doc write would otherwise replace the artifact
after its SHA-256 was recorded.

Example:

```
index.json
agents/gaia/manifest.json
agents/gaia/0.1.0/gaia-agent.yaml
agents/gaia/0.1.0/gaia_agent-0.1.0-py3-none-any.whl
agents/gaia/0.2.0/gaia-agent.yaml
agents/gaia/0.2.0/gaia_agent-0.2.0-py3-none-any.whl
agents/email/manifest.json
agents/email/0.1.0/gaia-agent.yaml
agents/email/0.1.0/email-agent-win32-x64.exe        # multi-platform: 4 binaries,
agents/email/0.1.0/email-agent-darwin-arm64         # one version
agents/email/0.1.0/email-agent-darwin-x64
agents/email/0.1.0/email-agent-linux-x64
skills/web-research/manifest.json
skills/web-research/0.1.0/SKILL.md
skills/web-research/0.1.0/audit.json
skills/web-research/0.1.0/web-research-0.1.0.zip
```

## JSON shapes

Field names mirror `gaia-agent.yaml` (parsed by `src/gaia/hub/manifest.py`) so the
catalog is consumable by the same code that reads source manifests. Formal
schemas live in [`schemas/`](./schemas):

- [`schemas/index.schema.json`](./schemas/index.schema.json) — `GET /index.json`.
  Each entry: `id`, `name`, `description`, `category`, `latest_version` (the
  stable channel), `channels` (`{ stable, next }`; agent entries only), `icon`,
  `language`, `author`, `security_tier`, `download_size_bytes`, `tags`,
  `tools_count`, `models`, `min_gaia_version`, `min_gaia_versions` (every
  published version mapped to the oldest core it runs on, `""` when never
  recorded; agent entries only), `permissions`, `deprecated`,
  `deprecation_message` (only when set), full `requirements` (`min_memory_gb`,
  `min_disk_gb`, `min_context_size`, `platforms`, `npu` as
  `"required"`/`"optional"`, `gpu_vram_gb`), `readme` (latest version's README
  markdown, `""` if none was published), `changelog` (latest version's CHANGELOG
  markdown, `""` if none was published), `spec` + `skill` + `evaluation` +
  `capability_matrix` (latest version's SPEC.md / SKILL.md / EVALUATION.md /
  CAPABILITY_MATRIX.md markdown, `""` if none was published), `scorecard` (latest
  version's SCORECARD.md body with the YAML front matter stripped, `""` if none
  was published), the optional `eval_scorecard_url` + `eval_score` +
  `eval_score_version` (the raw scorecard's public URL, its parsed 0–100
  aggregate, and the agent version it was measured at, all absent when no
  scorecard was published; a scorecard whose aggregate falls outside 0–100 is
  refused at publish with `400 invalid_eval_score`), the optional `npm_package` /
  `playground_url` (present only when the manifest declares them — they drive the
  hub page's npm install method and playground launcher), and the optional
  `package` (`{ filename, size_bytes, files: [{name, size_bytes}] }` — the
  whole-package `.zip` download + its file listing, present only when a
  `package_files` manifest was published). This shape is the build-time contract
  for the website Hub pages (`website/src/data/catalog.ts`). It also carries
  `type` (the lane discriminator) and, on `type: "skill"` entries only,
  `skill_metadata` (`tools`, `tools_required`, the skill-shaped `requirements`,
  and the `audit` record). A skill entry populates every agent-lane key with a
  stable empty value (`requirements` zeroed, `tags`/`models` empty), so a
  consumer that reads them unconditionally never hits `undefined`; its `readme`
  carries the **SKILL.md body** (front matter stripped), which is a skill's
  primary doc.
- [`schemas/manifest.schema.json`](./schemas/manifest.schema.json) —
  `GET /agents/<id>/manifest.json`. Full display metadata, `channels`, a
  `versions` map of stable versions, and a `next_versions` map of versions
  published to `next` only (absent until the first one). Each version carries `published_at`, `publisher`, `deprecated`,
  `min_gaia_version` (the oldest GAIA core that version runs on; a GAIA client
  installs the newest version its core satisfies; absent on versions published
  before it was recorded), an `artifact`
  block (the primary — `filename`, `path`, `size_bytes`, `sha256`,
  `content_type`), and an `artifacts[]` array of every per-platform artifact in
  that version. `GET /skills/<name>/manifest.json` uses the same `versions` shape
  with skill-lane display metadata (`security_tier`, `permissions`, `tools`,
  `tools_required`, `requirements`, `audit`) — install-time artifact verification
  reads `versions[v].artifact.sha256` from here, exactly as the agent lane does.

## Local development & testing

No real Cloudflare account or R2 bucket is needed for development.

```bash
npm install
npm test            # vitest — runs the full handlers against an in-memory R2 fake
npm run typecheck   # tsc --noEmit
npm run dev         # wrangler dev — Miniflare's simulated R2, no real bucket
npm run deploy:dry-run   # validate wrangler.toml + bundle without deploying
```

`npm test` exercises the request handlers end-to-end (auth rejection, scope
enforcement, version immutability, checksum generation, index rebuild, download
routes) using `test/fake-r2.ts`, an in-memory R2 that implements the subset of
the `R2Bucket` API the Worker uses. The handlers rely only on Web-standard
globals (`Request`, `Response`, `FormData`, `crypto.subtle`), so the suite runs
in plain Node without Miniflare.

### Try a publish against `wrangler dev`

```bash
# Terminal 1
PUBLISH_TOKENS='{"dev-token":{"publisher":"AMD","authors":["AMD"]}}' npm run dev

# Terminal 2
curl -X POST http://localhost:8787/publish \
  -H "Authorization: Bearer dev-token" \
  -F "manifest=@hub/agents/<id>/python/gaia-agent.yaml" \
  -F "artifact=@dist/gaia_agent_<id>-0.1.0-py3-none-any.whl" \
  -F "readme=@hub/agents/<id>/python/README.md;type=text/markdown" \
  -F "changelog=@hub/agents/<id>/python/CHANGELOG.md;type=text/markdown"

curl http://localhost:8787/index.json
```

## Deploying (maintainer)

Deploy requires Cloudflare resources the maintainer provisions — they are **not**
checked into the repo:

1. **Create the R2 bucket** named to match `bucket_name` in
   [`wrangler.toml`](./wrangler.toml) (default `gaia-agent-hub`):

   ```bash
   npx wrangler r2 bucket create gaia-agent-hub
   ```

2. **Set the publisher token map** as a secret (JSON of token → publisher):

   ```bash
   npx wrangler secret put PUBLISH_TOKENS
   # paste, e.g.:
   # {
   #   "<amd-token>":   { "publisher": "AMD",        "authors": ["AMD"] },
   #   "<indie-token>": { "publisher": "Jane Dev",   "authors": ["Jane Dev"] },
   #   "<admin-token>": { "publisher": "Hub Admin",  "authors": ["*"] }
   # }
   ```

   Tokens are tied to the AMD Developer Program. The `authors` list bounds which
   `author` values a token may publish under; `"*"` is reserved for hub admins.

3. **Set the reindex token** as a secret, separate from `PUBLISH_TOKENS`:

   ```bash
   npx wrangler secret put REINDEX_TOKEN
   ```

   Guards `POST /reindex` (see the route table above). Unset, the route fails
   loudly with `500 config_error` rather than falling back to allow-all.

4. **Deploy:**

   ```bash
   npx wrangler deploy
   ```

   CI does this for you on a real publish. `release_components.yml`'s
   `deploy-worker` job deploys this Worker before it uploads anything, because
   the Worker *validates* the manifests being uploaded — a Worker older than the
   manifests rejects a valid release. That is not hypothetical: `go` and
   `typescript` were added to `VALID_LANGUAGES` and the Worker was not
   redeployed, so every publish failed with `language "go" is not supported`
   while the source said otherwise.

   The job needs two secrets on the **`worker-deploy`** environment — a second
   environment with no required reviewers (so a release still prompts once)
   but the same deployment ref allowlist as `agent-publish`:

   | Secret | How to get it |
   |---|---|
   | `CLOUDFLARE_API_TOKEN` | Cloudflare dashboard → My Profile → API Tokens → Create Token → **Edit Cloudflare Workers** template. Must also cover R2 for the bucket binding. |
   | `CLOUDFLARE_ACCOUNT_ID` | Cloudflare dashboard → Workers & Pages → Account ID |

   Without them the job fails loudly rather than publishing to a stale Worker.

   **Creating the environment** (Settings → Environments → New environment,
   named `worker-deploy`). Both settings below are load-bearing, and the second
   one is easy to miss:

   | Setting | Value | Why |
   |---|---|---|
   | Required reviewers | *leave empty* | The publish jobs are already gated on `agent-publish`. A reviewer here would add a second approval prompt to every release, which is the thing this environment exists to avoid. |
   | Deployment branches and tags | `main`, `v*`, `agent-pkg-*` — the same allowlist as `agent-publish` | This is the *only* remaining restriction on the job. Without it, anyone with write access can dispatch the workflow from an arbitrary branch with `dry_run` unchecked and push that branch's Worker to production — and the Worker is the manifest validator that holds the R2 binding. |

   The deploy stamps the commit into `WORKER_BUILD`, which `GET /health`
   returns, so the workflow can assert *which* build went live instead of
   assuming. Check it by hand any time:

   ```bash
   curl -s https://hub.amd-gaia.ai/health
   # {"status":"ok","build":"<commit>"}   — "unknown" means a hand-run deploy
   ```

5. **(Optional) Bind the route** by uncommenting the `routes` line in
   `wrangler.toml` to serve the API under `hub.amd-gaia.ai/*`.

`MAX_ARTIFACT_BYTES` (a plain var, default 250 MiB) caps the size of an artifact
sent through the Worker, and `MAX_REFERENCED_ARTIFACT_BYTES` (default 5 GiB, R2's
single-part upload limit) caps one published by reference (see below). Both can
be overridden per environment without a secret.

### Usage counts

`POST /usage` adds one to daily, weekly and monthly totals when an install whose
user said yes reports its first count of that period. It stores totals only: no
ID, address, header or raw body. The design and what was rejected are in
[`docs/plans/usage-counts.md`](../../docs/plans/usage-counts.md).

**Until you do the steps below, the route answers `503` and nothing is counted.**
The bindings are commented out in `wrangler.toml` on purpose: every release
deploys this Worker, a deploy with the placeholder `database_id` fails, and that
would stop the release. **Do the steps in this order:**

1. **Create the database.** It must be its own database, never `gaia-admin`: this
   Worker is public and must not be able to write to the dashboard's data.

   ```bash
   cd workers/agent-hub && npm ci
   npx wrangler d1 create gaia-usage
   ```

2. **Give the deploy token access.** `CLOUDFLARE_API_TOKEN` on the
   `worker-deploy` environment needs **Account → D1 → Edit**; Cloudflare's **Edit
   Cloudflare Workers** template is reported not to include it.
3. **Uncomment the usage block in `wrangler.toml`** on a branch and paste the
   printed `database_id` over the zeros. `namespace_id` must be a number no other
   rate limit on the account uses.
4. **Create the table** before anything deploys. Nothing in CI applies migrations:

   ```bash
   npx wrangler d1 migrations apply gaia-usage --remote
   ```

5. **Check the config:** `npm test && npm run deploy:dry-run`.
6. **Merge, then deploy:** run **Agent Hub Worker CI** from `main` with `deploy`
   checked, so a problem shows here rather than in the next release.
7. **Check it is live.** An empty object is refused without counting anything:

   ```bash
   curl -i -X POST https://hub.amd-gaia.ai/usage -H 'Content-Type: application/json' -d '{}'
   # 400 invalid_usage_count = working; 503 = not bound
   ```

Do this before shipping the GAIA release that asks the question. An install that
gets a `503` tries again the next day, so a late server loses counts, not data.

**Keep request logging off for this Worker** (Workers Logs, Logpush, Tail
Workers): those can record the caller's address, and GAIA's privacy page says
nobody stores it.

| Answer | When |
|---|---|
| `204`, no body | Counted |
| `400 invalid_usage_count` | Not JSON, a missing or unknown key, or a value outside the contract |
| `405` / `413` / `415` | Not a `POST` / over 512 bytes / not `application/json` |
| `429 rate_limited` | More than 60 a minute from one address, per Cloudflare location |
| `503 usage_counts_not_configured` | The bindings are missing |

### Publishing origins (one Worker, two doors)

There is exactly **one Agent Hub Worker and one R2 bucket** — `hub.amd-gaia.ai`
and the `workers.dev` URL are two front doors onto the same Worker
(`workers/agent-hub/wrangler.toml`): the custom domain is the user-facing
download door, and the `workers.dev` origin is the CI upload door. The managed
WAF fronting the custom domain **403s large uploads** (the `POST /publish`
path), so CI publishes through the `workers.dev` origin, which has no such
ruleset and hits the same Worker + bucket. A publish through the wrong door
fails loudly at the WAF — it does not land somewhere else.

CI uses two repository variables (set at **repository** level, not environment
level — the version jobs have no `environment:` and an environment-scoped
variable would resolve empty and silently fall back to the hardcode):

| Variable | Value | Purpose |
|---|---|---|
| `GAIA_HUB_BASE_URL` | `https://hub.amd-gaia.ai` | Downloads + the lock `baseUrl` (GETs aren't WAF-blocked) |
| `GAIA_HUB_PUBLISH_URL` | `<worker>.workers.dev` | The origin CI POSTs uploads to. **Required** — the release fails loudly if unset (no silent fallback to a hardcoded URL) |

The publish jobs (`release_agent_*.yml`, `release_components.yml`) now assert
`GAIA_HUB_PUBLISH_URL` is set before publishing, mirroring the existing
`GAIA_HUB_TOKEN` asserts. A missing variable is a startup-time `::error::`
naming what is missing and where to set it, not a 403 halfway through a
release.

## Publishing artifacts larger than 100 MB

A Worker request body is capped by the Cloudflare **account plan** — 100 MB on
Free and Pro, 200 MB Business, 500 MB Enterprise. `POST /publish` therefore
cannot carry the flagship agent's sidecar builds (150-215 MiB); they are rejected with a
`413` by Cloudflare's edge before the Worker executes, so `MAX_ARTIFACT_BYTES`
is not involved and raising it changes nothing.

Artifacts at or above 90 MiB are instead PUT straight into the bucket over R2's
S3 API and published **by reference**: the POST carries
`artifact_ref_{filename,sha256,size,content_type}` in place of the file part.

Integrity is not relaxed. Before recording anything the Worker heads the object
and checks its size and SHA-256 against what R2 stored at PUT time. R2 keeps a
whole-object SHA-256 only for **single-part** uploads, so an object without one
is refused (`artifact_unverifiable`) rather than accepted on the publisher's
word — the uploader must use `put_object` with `ChecksumSHA256`, never
`upload_file`, which switches to multipart and drops the checksum.

The publisher needs three extra secrets for this path:

| Secret | How to get it |
|---|---|
| `R2_ACCESS_KEY_ID` | Cloudflare dashboard → R2 → **Manage API Tokens** → create a token with **Object Read & Write** on the hub bucket |
| `R2_SECRET_ACCESS_KEY` | Shown once alongside the access key id |
| `CLOUDFLARE_ACCOUNT_ID` | Same value the Worker deploy uses |

These are R2 S3 credentials and are **not** the same as `CLOUDFLARE_API_TOKEN`,
which deploys the Worker. Missing any of them is a loud failure naming all
three; the publisher never silently falls back to the Worker path, because that
path 413s and would waste the release.

## Deploying on Railway (demo)

For demo/staging only: [`Dockerfile`](./Dockerfile) runs `wrangler dev`
(Miniflare) with simulated R2 persisted to a Railway volume — no Cloudflare
account needed. Railway service settings:

| Setting | Value |
|---------|-------|
| Root directory | `workers/agent-hub` |
| Env var | `PUBLISH_TOKENS` — JSON token map (same shape as the production secret above). The container fails at startup if unset. |
| Volume | mount at `/data` (simulated R2 state lives in `/data/wrangler-state`) |
| Healthcheck | `/health` (set via [`railway.json`](./railway.json)) |

Railway injects `PORT` automatically; the container listens on `0.0.0.0:$PORT`.

## Layout

```
workers/agent-hub/
├── src/
│   ├── index.ts           # entry point + router
│   ├── publish.ts         # POST /publish handler (agents/apps/components)
│   ├── skill-publish.ts   # POST /publish/skill handler (skills lane, #2467)
│   ├── auth.ts            # bearer auth + publisher scope
│   ├── multipart.ts       # form-part + artifact helpers shared by both lanes
│   ├── manifest.ts        # gaia-agent.yaml validation + semver
│   ├── skill-manifest.ts  # SKILL.md front-matter validation (skill-format grammar)
│   ├── audit.ts           # security-audit gate + report binding for skill publishes (#2468)
│   ├── catalog.ts         # per-agent/per-skill manifest, channels, index.json rebuild
│   ├── storage.ts         # R2 key layout, the tui alias, read/write helpers
│   ├── http.ts            # HttpError + JSON response helpers
│   └── types.ts           # shared types (mirror gaia-agent.yaml / SKILL.md)
├── schemas/          # index.schema.json, manifest.schema.json
├── test/             # vitest suite + in-memory R2 fake
├── wrangler.toml
├── package.json
└── tsconfig.json
```
