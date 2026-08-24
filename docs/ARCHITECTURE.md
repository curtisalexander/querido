# qdo architecture

This document describes the current implementation and its boundaries.
[DIFFERENTIATION.md](./DIFFERENTIATION.md) owns product intent;
[AGENTS.md](../AGENTS.md) owns contributor rules; [PLAN.md](./PLAN.md) owns
current commitments.

qdo is a deterministic persistent-memory layer for data exploration. The CLI
is the public interface, plain files are the durable state, and database engines
own query execution.

## Boundary map

```diagram
┌──────────────────────────────────────────────────────────────┐
│ Public interface                                             │
│ qdo CLI · JSON envelope · metadata/bundle file specs         │
└──────────────────────────────┬───────────────────────────────┘
                               │
┌──────────────────────────────▼───────────────────────────────┐
│ cli/                                                         │
│ Parse options · resolve user input · connector scope         │
│ progress/errors · call core · select output                  │
└──────────────┬───────────────────────────────┬───────────────┘
               │                               │
┌──────────────▼───────────────┐  ┌────────────▼──────────────┐
│ core/                        │  │ output/                    │
│ Deterministic domain logic  │  │ Rich/JSON/CSV/YAML/HTML   │
│ metadata · safety · policy  │  │ serialization only         │
└──────────────┬───────────────┘  └───────────────────────────┘
               │
┌──────────────▼───────────────┐  ┌───────────────────────────┐
│ connectors/                  │  │ sql/                      │
│ Backend protocol + adapters │◀─│ renderer + templates      │
└──────────────────────────────┘  └───────────────────────────┘
               ▲
┌──────────────┴───────────────┐
│ persistence infrastructure  │
│ config.py · cache.py · lock  │
└──────────────────────────────┘
```

The intended dependency direction is downward:

- `core/` does not import `cli/` or `output/`.
- `connectors/` does not import `cli/`, `core/`, or `output/`.
- `output/` may use small canonical core read models, but must not execute
  queries or make product decisions.
- `cli/` is the composition boundary and may import every lower layer.
- `config.py`, `cache.py`, and `_lock.py` own durable application persistence.
  They may depend on the connector protocol, but never on `cli/`, `core/`, or
  `output/`.
- `tui/` is a secondary front end over core/connectors; `tutorial/` drives the
  public CLI learning path.

## Repository map

```text
src/querido/
├── cli/          Typer commands and application orchestration
├── core/         backend-neutral deterministic operations and policies
│   ├── next_steps/  deterministic agent suggestion graph
│   └── workflow/    experimental workflow spec, lint, loader, and runner
├── connectors/   Connector protocol and SQLite/DuckDB/Snowflake adapters
├── sql/          Jinja renderer and dialect-specific .sql templates
├── output/       human and machine renderers
├── tui/          optional Textual interface
├── tutorial/     built-in guided datasets and lessons
├── agent_docs/   package location populated from integrations/ at build time
├── config.py     versioned, lock-serialized connection and column-set persistence
├── _lock.py      cross-platform advisory file-lock infrastructure
└── cache.py      versioned local SQLite cache infrastructure

integrations/     canonical agent instructions packaged into the wheel
docs/
├── cli-reference.md  complete end-user lookup surface
├── examples/          curated output artifacts
├── research/          dated, uncommitted research with status banners
└── archive/           historical plans and completed reviews
tests/            behavior tests and extensible contract matrices
```

This map stays at directory and responsibility level deliberately. The
filesystem is the source of truth for individual modules; duplicating every
filename here made the old architecture document long and stale.

## Public and internal APIs

### Supported external API

qdo is **CLI-first**. Compatibility treatment applies to:

1. The stable core command names and documented options.
2. JSON envelopes: `{command, data, next_steps, meta}` for scanning commands.
3. Structured error codes and `try_next` records where documented or covered by
   contract tests.
4. Versioned metadata, bundle, and config formats.
5. `querido.__version__`.

Session records and workflow YAML are intentionally outside this compatibility
boundary while their CLI routes remain experimental.

The package includes `py.typed` so internal annotations remain useful to
contributors, but importable `querido.core`, `querido.connectors`, and
`querido.output` modules are **not a supported embedding API**. Their names and
signatures may change between minor releases. If real embedding demand appears,
add a small explicit `querido.api` façade rather than treating all internals as
public by accident.

### CLI/application boundary

Command modules should:

1. Parse Typer options and resolve SQL/file/session input.
2. Enter `table_command()` or `database_command()` so connectors always close.
3. Call one or more core operations.
4. Attach a named deterministic next-step rule.
5. Emit through `cli/_pipeline.py`.

They should not implement SQL classification, metadata merge rules, quality
semantics, or backend behavior. For example, `core.query.prepare_query()` is
the single source for destructive classification and effective SQL shared by
query plan, estimate, and execution paths.

### Core boundary

Core operations accept connectors and plain typed values, return dict-like
results, and do not know about Typer, Rich, process exit, connector factories,
or connector-config resolution. Core may read domain files and cache snapshots
through persistence infrastructure; metadata storage may consult the versioned
connection store only to distinguish a configured identity from a direct path.
The CLI still owns connector lifecycles and configuration writes. Safety checks
are defense-in-depth: the CLI validates for good errors, while any core
operation that interpolates identifiers or executes arbitrary SQL validates
again so it is safe when called internally.

`core/next_steps/` owns deterministic exploration suggestions. CLI modules may
supply runtime values such as connection and table names; product policy about
what should follow belongs in the next-step package.

### Connector boundary

`connectors/base.py` defines the `Connector` protocol, identifier validation,
quoting helpers, and typed connector errors. Every connector:

- supports context-manager use;
- exposes the full protocol even when a feature is unsupported;
- declares its driver `parameter_placeholder` (`?` or `%s`);
- documents case normalization and deterministic cache keys;
- translates driver exceptions at its boundary;
- imports optional drivers lazily.

SQLite is always available. DuckDB/Parquet and Snowflake are optional extras.
DuckDB and Snowflake can use the Arrow fast path; SQLite returns dictionaries.
Snowflake supports concurrent profile queries, while SQLite and DuckDB remain
serial.

Cancellation follows the same ownership boundary: CLI `query_status()` handles
interrupt presentation and invokes `Connector.cancel()` on the connector used
in the calling thread. There is no generic threaded query runner; moving SQLite
work onto such a runner would violate its default thread-affinity contract.

### SQL boundary

SQL that qdo constructs and executes against a user's database lives under
`sql/templates/`. The renderer tries `<operation>/<dialect>.sql` first and then
falls back to `<operation>/common.sql`. Identifiers are validated before
rendering and quoted per segment by `quote_ident`; only validated identifiers,
qdo-generated SQL structure, and bounded structural values are interpolated.
Runtime data uses driver parameters, with each connector exposing
`parameter_placeholder` for templates that emit a variable placeholder list.

Python composition remains deliberate at these seams:

- `query`, `export`, `explain`, and `assert` compose or execute user-authored
  SQL rather than qdo-owned queries;
- the TUI adds validated read-only filters to a preview query;
- SQL scaffolds, semantic-view DDL, and `next_steps` SQL are output artifacts or
  suggestions that qdo does not execute;
- `cache.py` owns its app-local SQLite schema and CRUD, and `tutorial/data.py`
  owns deterministic tutorial-database bootstrap SQL.

Backend-specific bootstrap/discovery remains connector-local where templating
would obscure the driver mechanism: SQLite connection pragmas plus
`get_columns()` (`pragma table_info` / `pragma_table_list`), DuckDB Parquet view
registration plus `get_columns()` (`duckdb_columns()`), and Snowflake session
context lookup plus `get_columns()` (`information_schema.columns`). Ordinary
table discovery, comments, view definitions, row counts, sample sources,
function catalogs, connection probes, quality scans, semantic sample reads, and
Snowflake lineage all use templates.

### Output boundary

Core results contain data, not presentation. `cli/_pipeline.py:emit()` is the
single output fork:

- `json` → `output/envelope.py`, with core-owned `next_steps`;
- `rich` → `output/console.py`;
- `html` → `output/html.py`;
- `markdown`, `csv`, and `yaml` → `output/formats.py`.

Progress and diagnostics go to stderr. Results go to stdout. Reports are
single-file artifacts rendered by `output/report_html.py`.

### Persistence boundary

Metadata, connection, and column-set writes are atomic and serialize their full
read-modify-write transactions through `_lock.py`. Validation happens before
storage paths are constructed. Named connection keys use path-safe storage
encoding and take precedence over direct-path heuristics; direct SQLite,
DuckDB, and Parquet filenames are normalized to canonical file identities so
the same database cannot acquire multiple metadata roots through equivalent
spellings.

## Primary flows

### Scan and emit

```text
argv
  → cli option/input validation
  → resolve named connection or direct file path
  → create connector in a context manager
  → core operation
  → optional metadata merge/write
  → emit
      → JSON envelope + next_steps
      → or human/text renderer
```

### Persistent-memory loop

```text
context/profile/values/quality
  → derive deterministic facts
  → metadata_write applies provenance and confidence rules
  → .qdo/metadata/<connection>/<table>.yaml
  → later context/quality/catalog reads and merges those facts
  → report or bundle carries the accumulated understanding forward
```

Human-authored fields have `confidence: 1.0` and are never automatically
overwritten. Managed writes create snapshots so `metadata undo` can recover.

### Sessions and workflows

With both `QDO_EXPERIMENTAL=1` and `QDO_SESSION=<name>`, the root CLI callback
records each invocation to `.qdo/sessions/<name>/steps.jsonl` and stores stdout
beside it. There is no daemon. Session SQL can be reused by `query --from` and
`export --from` when the source step was recorded as structured JSON.

Workflows are YAML files executed as qdo subprocesses. Their boundary is
intentionally separate from core operations: they orchestrate the public CLI,
which keeps workflows honest about what users and agents can invoke. The schema
and recovery behavior remain experimental. Both top-level CLI groups and the
`report session` leaf are absent unless `QDO_EXPERIMENTAL=1`; no compatibility
promise applies before 1.0.

## Pay for what you use

Packaging and imports enforce the same segmentation:

| Capability | Extra | Imported when |
|---|---|---|
| SQLite and core CLI | base install | command requires it |
| DuckDB and Parquet | `duckdb` | connector is created |
| Snowflake and Arrow | `snowflake` | connector is created |
| Textual TUI | `tui` | `qdo explore` runs |

Heavy imports belong inside functions. Root help must render without optional
extras installed. `TYPE_CHECKING` imports are allowed at module scope.

## Contracts and verification

- `_ENVELOPE_CASES` in `tests/test_next_steps.py` covers scanning-command JSON
  envelopes.
- `_READBACK_CASES` in `tests/test_readback_loop.py` covers metadata write/read
  compounding.
- `tests/test_errors.py` covers stable structured error codes.
- Connector tests cover shared protocol behavior; dialect-specific tests stay
  separate where SQL or types differ.
- `tests/test_cli.py` protects qdo-owned root-help grouping and first routes,
  not Typer's generic rendering behavior.

The standard gate is:

```bash
uv run ruff format src/ tests/
uv run ruff check src/ tests/
uv run ty check
uv run pytest
```
