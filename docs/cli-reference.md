---
layout: default
title: CLI Reference
---

# qdo CLI Reference

`qdo` is an agent-first data exploration CLI for SQLite, DuckDB, Snowflake, and Parquet files.

## Installation

The package is `querido`; the command it installs is `qdo`. Requires Python
3.12 or newer. Version 0.2.0 is prepared but not yet published to PyPI; until
then, use the source-checkout command below.

```bash
# core (SQLite)
uv tool install .

# optional extras from the same checkout
uv tool install '.[duckdb]'          # DuckDB + Parquet
uv tool install '.[snowflake]'       # Snowflake
uv tool install '.[tui]'             # interactive TUI

# after the PyPI release
uv tool install querido                  # SQLite
uv tool install 'querido[duckdb]'        # DuckDB + Parquet
uv tool install 'querido[snowflake]'     # Snowflake
uv tool install 'querido[tui]'           # interactive TUI
```

See the [README install section](https://github.com/curtisalexander/querido#install) for `uvx` one-off runs, pip, and installing from source.

## Connection Setup

```bash
# Start directly from a SQLite file with no setup
qdo catalog -c ./my.db
qdo context -c ./my.db -t users

# DuckDB and Parquet require the duckdb extra, but no named connection
qdo catalog -c ./data.duckdb
qdo catalog -c ./file.parquet

# Optionally save a connection under a short name
qdo config add --name mydb --type duckdb --path ./analytics.duckdb
qdo catalog -c mydb
```

Connections are stored in `~/.config/qdo/connections.toml` (Linux), `~/Library/Application Support/qdo/connections.toml` (macOS), or `%LOCALAPPDATA%\qdo\connections.toml` (Windows). Override with `QDO_CONFIG` env var. A configured name takes precedence over direct-file inference, so existing names such as `warehouse.db` remain valid.

## Promoted Workflow

qdo is optimized around this path:

`catalog -> context -> capture metadata -> query/assert -> report/bundle`

The smallest useful capture step is
`qdo values -c CONN -t TABLE -C COLUMN --write-metadata` for a complete small
string enum. Use broader metadata commands—or drill-down commands like
`inspect`, `preview`, `profile`, `dist`, `joins`, and `diff`—when that default
path leaves a specific gap.

## Commands

### Start Here

| Command | Purpose |
|---------|---------|
| `qdo catalog -c CONN [--pattern P] [--tables-only] [--live] [--enrich] [--schema S]` | Discover tables, columns, and row counts |
| `qdo context -c CONN -t TABLE` | Schema + stats + sample values in one call |
| `qdo values -c CONN -t TABLE -C COL --write-metadata` | Capture a complete 1–19 value string enum for future context and quality checks |
| `qdo metadata init -c CONN -t TABLE` | Create metadata YAML for shared table knowledge |
| `qdo metadata show -c CONN -t TABLE` | Read stored metadata back into the workflow |
| `qdo query -c CONN --sql "SQL" [--limit N]` | Execute ad-hoc SQL query |
| `qdo query -c CONN --from SESSION:STEP` | Reuse SQL from a recorded query step |
| `qdo assert -c CONN --sql "SQL" --expect N` | Assert query result (exit 0=pass, 1=assertion failure, 2=SQL error) |
| `qdo quality -c CONN -t TABLE` | Check stored constraints and describe null/cardinality signals |
| `qdo report table -c CONN -t TABLE -o report.html` | Generate a shareable HTML hand-off report |
| `qdo bundle export -c CONN -t TABLE -o bundle.zip` | Export portable team knowledge |

### Investigate Deeper

| Command | Purpose |
|---------|---------|
| `qdo inspect -c CONN -t TABLE` | Column metadata and row count |
| `qdo preview -c CONN -t TABLE [-r ROWS]` | Preview rows (default 20) |
| `qdo profile -c CONN -t TABLE [--top N]` | Statistical profile (min/max/mean/nulls/distinct) |
| `qdo profile -c CONN -t TABLE --quick` | Quick mode: nulls + distinct only (auto at 50+ cols) |
| `qdo profile -c CONN -t TABLE --classify` | Classify columns by category (implies --quick) |
| `qdo profile -c CONN -t TABLE --column-set NAME` | Profile using a saved column set |
| `qdo dist -c CONN -t TABLE -C COLUMN` | Column value distribution / histogram |
| `qdo values -c CONN -t TABLE -C COL` | Distinct values for a column |
| `qdo freshness -c CONN -t TABLE [--stale-after DAYS]` | Temporal column detection + recency summary |
| `qdo diff -c CONN -t A --target B` | Compare schemas between two tables |
| `qdo joins -c CONN -t TABLE [--target T]` | Discover join keys between tables |
| `qdo catalog functions -c CONN` | List SQL functions exposed by the backend (DuckDB/Snowflake) |

### Query And Validate

| Command | Purpose |
|---------|---------|
| `qdo explain -c CONN --sql "SQL" [--analyze]` | Show query execution plan |
| `qdo export -c CONN -t TABLE -o file.csv` | Export to file (csv/tsv/json/jsonl) |
| `qdo export -c CONN --from SESSION:STEP -o file.csv` | Export using SQL from a recorded query step |

### Bundles

| Command | Purpose |
|---------|---------|
| `qdo bundle export -c CONN -t TABLE -o bundle.zip` | Package metadata (and optional column sets, never sessions or workflows) into a directory or ZIP archive; the `.zip` suffix selects ZIP output |
| `qdo bundle import BUNDLE --into CONN [--apply]` | Import a bundle (dry-run by default; `--apply` writes) |
| `qdo bundle inspect BUNDLE` | Summarize a bundle's contents |
| `qdo bundle diff BUNDLE_A BUNDLE_B` | Compare two bundles and report differences |

### Generate

| Command | Purpose |
|---------|---------|
| `qdo sql select -c CONN -t TABLE` | Generate SELECT statement |
| `qdo sql insert -c CONN -t TABLE` | Generate INSERT statement with named placeholders |
| `qdo sql ddl -c CONN -t TABLE` | Generate CREATE TABLE DDL |
| `qdo sql udf -c CONN -t TABLE` | Generate a UDF template using table columns as parameters |
| `qdo sql scratch -c CONN -t TABLE` | Temp table + sample INSERTs |
| `qdo template -c CONN -t TABLE` | Generate documentation template |
| `qdo view-def -c CONN --view VIEW` | View SQL definition |

### Experimental: Sessions And Workflows

The `session` and `workflow` groups are absent from the default CLI, and the
`report session` route is unavailable. Set `QDO_EXPERIMENTAL=1` to enable them.
Their command APIs, file schemas, and recovery behavior have no compatibility
promise before 1.0. Ambient `QDO_SESSION` recording is also inert without this
opt-in.

```bash
export QDO_EXPERIMENTAL=1
qdo session list
qdo workflow list
```

| Command | Purpose |
|---------|---------|
| `qdo workflow list` | List bundled, project, and user workflows |
| `qdo workflow spec [--examples]` | Print the workflow JSON Schema, or bundled example YAML with `--examples` |
| `qdo workflow show NAME` | Print the resolved workflow's YAML source |
| `qdo workflow run NAME key=value` | Execute a declarative workflow |
| `qdo workflow lint NAME` | Lint a workflow before running it |
| `qdo workflow from-session SESSION` | Draft a workflow from a recorded session |
| `qdo session start [NAME] [--yes]` | Create a session directory and print experimental activation hints |
| `qdo session list` | List recorded sessions |
| `qdo session note "TEXT" [-s SESSION]` | Attach a note to the most recent step in the current session |
| `qdo session show NAME` | Review recorded steps in a session |
| `qdo session replay NAME [--into NEW]` | Re-execute successful recorded steps into a replay session |
| `qdo report session NAME -o report.html` | Generate a shareable HTML session narrative |

### Setup

| Command | Purpose |
|---------|---------|
| `qdo config add` | Add a named connection |
| `qdo config clone -s SRC -n NAME` | Clone a connection with overrides |
| `qdo config list` | List configured connections |
| `qdo config test NAME` | Test a configured connection |
| `qdo config remove --name NAME` | Remove a named connection |
| `qdo config column-set save` | Save a named column set |
| `qdo config column-set list` | List saved column sets |
| `qdo config column-set show` | Show columns in a set |
| `qdo config column-set delete` | Delete a column set |
| `qdo cache sync -c CONN` | Cache metadata locally |
| `qdo cache status [-c CONN]` | Show cache age and coverage |
| `qdo cache clear [-c CONN]` | Clear cached metadata |
| `qdo metadata init -c CONN -t TABLE` | Generate metadata YAML template |
| `qdo metadata show -c CONN -t TABLE` | Show stored metadata |
| `qdo metadata edit -c CONN -t TABLE` | Open the metadata YAML in `$EDITOR` |
| `qdo metadata list -c CONN` | List metadata files |
| `qdo metadata search -c CONN QUERY [--limit N]` | Lexical search across stored table + column descriptions |
| `qdo metadata score -c CONN` | Rank metadata completeness |
| `qdo metadata suggest -c CONN -t TABLE [--apply]` | Propose deterministic metadata additions |
| `qdo metadata refresh -c CONN -t TABLE` | Refresh machine fields, keep human fields |
| `qdo metadata undo -c CONN -t TABLE [--dry-run]` | Restore the last qdo-managed metadata snapshot |
| `qdo agent list` | List packaged coding-agent integration docs |
| `qdo agent show skill\|continue` | Print a packaged integration doc without writing files |
| `qdo agent install skill [--path DIR]` | Install the provider-neutral qdo skill bundle; defaults to `skills/querido` |
| `qdo agent install continue` | Install the optional Continue.dev adapter into `.continue/rules/` |
| `qdo completion show SHELL` | Generate shell completion scripts |
| `qdo overview` | Print this CLI reference (the source for `docs/cli-reference.md`) |

### Snowflake

| Command | Purpose |
|---------|---------|
| `qdo snowflake semantic -c CONN -t TABLE` | `create semantic view` DDL |
| `qdo snowflake lineage -c CONN --object NAME` | Snowflake GET_LINEAGE graph |
| `qdo sql task -c CONN -t TABLE` | Task template |
| `qdo sql procedure -c CONN -t TABLE` | Stored procedure template |

### Interactive

| Command | Purpose |
|---------|---------|
| `qdo explore -c CONN -t TABLE` | Interactive TUI with selected-column context and wide-table triage |

### Learn

| Command | Purpose |
|---------|---------|
| `qdo tutorial explore` | 10-lesson compounding-loop walkthrough |
| `qdo tutorial agent` | 13-lesson metadata + AI-assisted SQL tutorial |

## Output Formats

```bash
qdo inspect -c mydb -t users -f json    # JSON to stdout
qdo inspect -c mydb -t users -f csv     # CSV to stdout
qdo inspect -c mydb -t users -f markdown # Markdown table
qdo inspect -c mydb -t users -f html    # Opens in browser
```

Default format is `rich` (pretty terminal tables). The shared structured envelope is available in `json` format for the main scan/query commands and an expanding set of management/reference commands. File-producing commands such as `report table` and `export` keep their artifact-oriented behavior.

## Piping & Scripting

Data goes to **stdout**; spinners and status messages go to **stderr**. This means you can safely pipe output:

```bash
qdo preview -c mydb -t users -f csv | head -5
qdo inspect -c mydb -t users -f json | jq '.data.columns[].name'
qdo profile -c mydb -t orders -f csv > profile.csv
```

When JSON mode is selected explicitly or with `QDO_FORMAT=json`, qdo-owned
runtime and command-line parser failures use the structured
`{error, code, message, hint, try_next}` error object. Invalid options or
arguments use the stable `USAGE_ERROR` code and a nonzero exit status.

## Session Step Reuse

When both `QDO_EXPERIMENTAL=1` and `QDO_SESSION` are set, `query` steps are
recorded and can be referenced later by `query` and `export`. Record the source
step with `-f json` so `--from` has the canonical SQL to replay (rich-format
steps are rejected):

```bash
QDO_EXPERIMENTAL=1 QDO_SESSION=scratch qdo -f json query -c mydb --sql "select * from orders where status = 'pending'"
qdo query  -c mydb --from scratch:1
qdo export -c mydb --from scratch:last -o pending-orders.csv
```

Use `<session>:<step>` or `<session>:last`. `--from` is mutually exclusive with direct SQL input (`--sql` / `--file`) and with table-based export input (`--table`).

## Session Replay

Replay reruns the successful recorded commands from a prior session in order and records the rerun into a new session:

```bash
qdo session replay scratch
qdo session replay scratch --into rerun-scratch
qdo session replay scratch --last 3
```

By default replay stops on the first failed rerun. Use `--continue-on-error` to keep going, and `qdo session show <replay-session>` to inspect the replayed run afterward.

## Metadata Undo

Metadata undo restores the previous on-disk YAML snapshot for one table, but only for qdo-managed writes such as `metadata init`, `metadata refresh`, `metadata suggest --apply`, and `--write-metadata` flows:

```bash
qdo metadata undo -c mydb -t orders
qdo metadata undo -c mydb -t orders --dry-run
qdo metadata undo -c mydb -t orders --steps 2
```

Undo is table-scoped and guarded: if the current file has drifted since the last qdo-managed write, qdo refuses to restore unless you pass `--force`.

## Global Options

| Flag | Description |
|------|-------------|
| `--format`, `-f` | Output format: `rich`, `json`, `csv`, `markdown`, `html`, `yaml` |
| `--show-sql` | Print rendered SQL to stderr before executing |
| `--debug` | Enable debug logging to stderr |
| `--version`, `-V` | Show version |

## Agent Mode

Set `QDO_FORMAT` to make structured output the default for commands that support it, without passing `--format` on every call. Artifact-producing and interactive commands retain their own behavior:

```bash
export QDO_FORMAT=json
qdo catalog -c mydb              # full schema as JSON
qdo query -c mydb --sql "..."    # query results as JSON
qdo values -c mydb -t t -C col   # distinct values as JSON
```

Priority: explicit `--format` flag > `QDO_FORMAT` env var > `rich` (default). Invalid `QDO_FORMAT` values are silently ignored (falls back to `rich`).

## Experimental Environment Switches

`QDO_EXPERIMENTAL=1` enables unstable behavior with no compatibility promise:

- registers the `session` and `workflow` command groups;
- enables the `report session` subcommand;
- allows `QDO_SESSION=<name>` to record ambient CLI activity;
- allows `QDO_AUTO_CAPTURE=1` to make `context`, `profile`, `values`, and
  `quality` behave as if `--write-metadata` was passed.

Prefer explicit `--write-metadata` for normal use. `QDO_SESSION` and
`QDO_AUTO_CAPTURE` are inert unless experimental mode is also enabled.

## Query Interruption

Press **Ctrl-C** to cancel a running query. The CLI will:
1. Send a cancel signal to the database (works with SQLite, DuckDB, and Snowflake)
2. Print how long the query ran before cancellation
3. Exit with code 130

## Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Success |
| 1 | General CLI or validation error; also `qdo assert` assertion failure |
| 2 | `qdo assert` database-reported SQL execution error |
| 130 | Query cancelled (Ctrl-C) |

## Working with Multiple Snowflake Databases

In Snowflake, each database often requires a specific role and warehouse. qdo handles this with **one named connection per database context** — each connection captures the account, credentials, database, role, and warehouse together.

Use `config clone` to quickly create per-database connections from a base:

```bash
# Set up a base Snowflake connection
qdo config add --name sf-base --type snowflake \
  --account xy123.us-east-1 --user analyst \
  --warehouse COMPUTE_WH --database ANALYTICS --schema PUBLIC \
  --role ANALYST --auth externalbrowser

# Clone for other databases, changing only what differs
qdo config clone --source sf-base --name sf-finance \
  --database FINANCE_DB --role FINANCE_ROLE --warehouse FINANCE_WH

qdo config clone --source sf-base --name sf-marketing \
  --database MARKETING_DB --role MARKETING_ROLE

# See all connections at a glance (shows database/role/warehouse columns)
qdo config list

# Switch databases by switching the -c flag
qdo preview -c sf-finance -t transactions
qdo profile -c sf-marketing -t campaigns
```

This design is intentional: each connection is self-contained and correct, so you never need to remember which role or warehouse goes with which database.

## Examples

```bash
# Quick look at a table
qdo preview -c analytics.duckdb -t events -r 10

# Profile with top-N frequent values
qdo profile -c prod -t orders --top 5

# Wide table: classify columns, then profile a subset
qdo profile -c prod -t wide_table --classify
qdo profile -c prod -t wide_table --columns "col1,col2,col3"
qdo config column-set save -c prod -t wide_table -n default --columns "col1,col2,col3"
qdo profile -c prod -t wide_table --column-set default

# Search for tables or columns containing "email"
qdo catalog -c prod --pattern email

# Get JSON metadata for scripting
qdo inspect -c mydb -t users -f json

# Get full database catalog as JSON (for agents or scripting)
qdo catalog -c mydb -f json

# List just table names
qdo catalog -c mydb --tables-only

# Run an ad-hoc query
qdo query -c mydb --sql "select count(*) from users where age > 30" -f json

# Run SQL from a file
qdo query -c mydb --file report.sql

# Pipe SQL via stdin
echo "select * from events limit 10" | qdo query -c analytics.duckdb

# Generate DDL for a table
qdo sql ddl -c mydb -t users

# Generate a shareable single-file HTML report for a table
qdo report table -c analytics.duckdb -t orders -o orders.html
```
