# Plan

Current commitments for qdo. This file answers only two questions: **what is
true now?** and **what should happen next?** Completed execution history lives
in [the archived plan](./archive/PLAN-2026-07-13.md); uncommitted ideas and
rejected directions live in [IDEAS.md](./IDEAS.md).

## Status — 2026-08-24

- **Release state:** `0.2.0` is prepared but not published to PyPI. The PyPI
  JSON endpoint returns 404, and [RELEASING.md](./RELEASING.md) records the
  one-time trusted-publisher setup as incomplete.
- **Supported core:** `catalog`, `context`, `metadata`, `query`, `assert`,
  `quality`, `report`, and `bundle`.
- **Experimental:** workflows and sessions remain in the package but their CLI
  routes and ambient recording require `QDO_EXPERIMENTAL=1`. Their schemas,
  APIs, and recovery behavior have no compatibility promise before 1.0.
- **Verification baseline:** the 2026-08-24 local gate passed format, lint,
  types, and **1,291 tests** with 25 optional/live-backend skips. Fresh wheel
  and sdist builds passed `twine check`, artifact-content checks, and isolated
  install/help/agent-doc smoke tests. The Codex skill-following matrix remains
  **45/45 (100%)** across `gpt-5.4-mini`, `gpt-5.4`, and `gpt-5.6-sol` from
  2026-07-23. That matrix checks command selection and broad response content,
  not exact answer correctness or hallucination rates. CI is authoritative.
- **Dependency posture:** the full locked graph and a clean resolution of the
  built wheel with all extras each audit with zero known vulnerabilities after
  the quarantine-respecting refresh. Snowflake 4.7.2 resolves the fixed
  pyOpenSSL/cryptography stack; live-account behavior remains unverified.

## Do next

### Release gate — maintainer-owned

- [ ] Use qdo on a real project for at least one week. Record bugs, friction,
  and desires separately; fix release-blocking correctness issues before
  adding surface area.
- [ ] When ready to publish, complete the PyPI trusted-publisher and GitHub
  environment setup, then explicitly enable `PUBLISH_PYPI`, as documented in
  [RELEASING.md](./RELEASING.md).
- [x] Run the full CI-equivalent gate and build/install both wheel and sdist in
  clean environments (passed 2026-08-24).
- [ ] Before describing Snowflake as fully verified, run the live Snowflake
  test suite against a real account.
- [ ] Tag and publish `0.2.0`, then run the documented clean-room verification
  against the live PyPI package.

### Evidence for the product claim

- [ ] Build the hallucination benchmark described below. Do not make a
  comparative “qdo beats notes” claim until the benchmark supports it.

### SQL template migration — ordered cleanup

Move qdo-owned SQL out of Python string literals without changing command
behavior. Each batch should land and verify independently; do not combine this
with query-policy, output-shape, or connector refactors.

**Boundary:** templates own SQL that qdo constructs and executes against a
user's database. User-authored SQL wrappers, generated SQL artifacts, local
cache/tutorial bootstrap SQL, and non-SQL driver APIs are separate concerns.
SQL-backed mechanisms such as pragmas, catalog functions, `information_schema`,
and `GET_LINEAGE` still require a template or a narrow documented exception.

1. [x] **`values`** — move the grouped/window distinct-values query to a
   `values/common.sql` template. Preserve identifier validation, parameters,
   sorting, null handling, and SQLite/DuckDB/Snowflake behavior.
2. [x] **`quality`** — extract column summaries, invalid-value counts, and
   duplicate-row checks. Use common templates where SQL is genuinely shared
   and dialect templates for approximate-distinct behavior. Preserve sampling,
   exact mode, and aliases; replace metadata-value literalization with
   driver-bound values for each backend's parameter style.
3. [x] **Semantic sample reads** — extract batched and per-column sample-value
   queries while preserving Snowflake behavior and the batched-to-per-column
   fallback. Identify and preserve the existing focused coverage before adding
   a test only for a missing failure mode.
4. [x] **SQL composition boundaries** — review query/export limiting, explain,
   and filtered TUI preview builders (the former pivot command is removed). Keep
   wrappers around user-authored SQL in Python when a template would only hide
   composition; document that distinction explicitly.
5. [x] **Remaining core and CLI-owned SQL** — audit lineage, connection tests,
   and any deterministic SQL left outside the composition boundary. Template
   qdo-owned clauses and keep runtime values driver-bound.
6. [x] **Connector SQL** — review sampling-source builders, SQLite connection
   and catalog pragmas, DuckDB Parquet registration and catalog functions,
   Snowflake session context, table discovery, view definitions, and row-count
   fallbacks one backend at a time. Migrate ordinary queries; keep only
   mechanisms whose connector-local form is materially clearer, and record
   every retained exception in `AGENTS.md` and `ARCHITECTURE.md`.
7. [x] **Close the invariant** — search `src/querido/` for executed SQL literals,
   fragments, and source expressions returned for later composition; classify
   every survivor, update the contributor rule to match the deliberate boundary,
   and run the full formatting, lint, type, and test gate.

For every batch: validate identifiers before rendering, keep data values as
driver parameters, preserve `common.sql` fallback semantics, identify existing
focused regression coverage first, and add a test only for an uncovered failure
mode. For dialect paths unavailable to local integration tests, assert rendered
SQL and bound parameters directly.

## Hallucination benchmark

**Question:** does a coding agent using warm qdo metadata hallucinate fewer
identifiers and invalid filter values, answer more questions correctly, and
recover more cheaply than the same agent using a bare database CLI or
self-written instruction notes?

### Minimum design

1. Generate a database with deterministic traps: coded enums, lookalike date
   columns, plausible-but-absent identifiers, misleading join cardinality, and
   one wide table.
2. Write 15–25 natural-language tasks with exact answers.
3. Compare four arms: bare database CLI, prior-session prose notes, qdo cold,
   and qdo with metadata populated by a prior exploration.
4. Deterministically grade invalid identifiers, invalid enum literals, final
   answers, attempts to recovery, and token usage.
5. Publish methodology and negative results. If prose notes perform as well as
   qdo metadata, treat that as a product gap rather than hiding the result.

The existing `scripts/eval_skill_files_claude.py` and
`scripts/eval_skill_files_codex.py` provide provider-specific subprocess and
evaluation plumbing over the same task catalog. Extend them only after dogfood
confirms that this remains the right evidence to collect.

The committed outcome harness is `scripts/eval_hallucination.py`. Inspect it
without provider spend using `uv run python scripts/eval_hallucination.py
prepare`, `list`, and `dry-run --arm all`. Comparative execution is opt-in:
`run --provider codex --model <model> --confirm-run` or, after unsetting
`ANTHROPIC_API_KEY`, `run --provider claude --model <model> --confirm-run
--max-total-budget-usd <usd>`. Codex refuses `OPENAI_API_KEY` by default; explicitly
pass `--allow-api-key-billing` only when API-key billing is intended.
The commitment remains unchecked until an actual four-arm comparative run is
recorded and reviewed.

## After release

No feature is committed beyond the benchmark. Candidates stay in
[IDEAS.md](./IDEAS.md) until dogfood creates concrete pull. The leading
questions are schema change over time, Snowflake result reuse, and whether a
small MCP wrapper is needed for clients without shell access. Apply the filter
in [DIFFERENTIATION.md](./DIFFERENTIATION.md#filter-for-future-changes) before
promoting any of them.

## Durable engineering references

- The contributor rules and test rubric are in [AGENTS.md](../AGENTS.md).
- Extend `_ENVELOPE_CASES` in `tests/test_next_steps.py` for a new scanning
  command.
- Extend `_READBACK_CASES` in `tests/test_readback_loop.py` when a scan begins
  reading stored metadata.
- Preserve dialect-specific tests where generated SQL genuinely differs.
- Re-run either supported agent eval after changing command surface or installed
  agent instructions; use Claude for the historical multi-model baseline or
  `eval_skill_files_codex.py --models all` for the strict subscription-backed
  Codex 45/45 gate.
