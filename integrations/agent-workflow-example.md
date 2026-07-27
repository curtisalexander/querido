# Agent Workflow Example: Writing a Sales Report Query

This document shows a concrete example of how a coding agent uses `qdo` to
explore a database, understand its schema, enrich it with business context,
and write evidence-based SQL -- step by step. Each step shows the command, a
trimmed sample of the JSON output, and the agent's reasoning. The first result
shows every top-level `{command, data, next_steps, meta}` field, while trimming
nested catalog details. To keep the later examples readable, their JSON blocks
show only the corresponding `envelope.data` value; production agents should
still parse the full envelope and use its deterministic `next_steps` and
provenance-bearing `meta` fields.

The example uses a DuckDB database with e-commerce data. The user has asked:

> "Write a query that shows monthly revenue by product category for 2024,
> excluding cancelled orders."

---

## Setup

The agent sets JSON output mode once:

```bash
export QDO_FORMAT=json
```

---

## Step 1: Discover tables

```bash
qdo catalog -c ./ecommerce.duckdb
```

```json
{
  "command": "catalog",
  "data": {
    "table_count": 4,
    "tables": [
      {"name": "orders", "type": "table", "row_count": 125000, "columns": []},
      {"name": "order_items", "type": "table", "row_count": 340000, "columns": []},
      {"name": "products", "type": "table", "row_count": 500, "columns": []},
      {"name": "customers", "type": "table", "row_count": 20000, "columns": []}
    ]
  },
  "next_steps": [
    {
      "cmd": "qdo context -c ./ecommerce.duckdb -t order_items",
      "why": "Deep-dive on 'order_items' (largest table by row count)."
    },
    {
      "cmd": "qdo joins -c ./ecommerce.duckdb -t order_items",
      "why": "Discover likely join keys from a representative table."
    },
    {
      "cmd": "qdo catalog -c ./ecommerce.duckdb --enrich",
      "why": "Merge stored metadata (descriptions, owners) into the catalog."
    }
  ],
  "meta": {
    "connection": "./ecommerce.duckdb",
    "generated_at": "2026-07-25T12:00:00+00:00",
    "qdo_version": "0.2.0"
  }
}
```

**Agent reasoning:** The query needs `orders` (for dates and status),
`order_items` (for revenue), and `products` (for category). I'll get context
for each.

---

## Step 2: Get full context for relevant tables

```bash
qdo context -c ./ecommerce.duckdb -t orders
```

```json
{
  "table": "orders",
  "row_count": 125000,
  "columns": [
    {"name": "order_id", "type": "INTEGER", "null_pct": 0, "distinct_count": 125000},
    {"name": "customer_id", "type": "INTEGER", "null_pct": 0, "distinct_count": 19800},
    {"name": "order_date", "type": "DATE", "null_pct": 0, "min": "2022-01-01", "max": "2024-12-31"},
    {"name": "status", "type": "VARCHAR", "null_pct": 0, "distinct_count": 4,
     "sample_values": ["completed", "pending", "shipped", "cancelled"]}
  ]
}
```

```bash
qdo context -c ./ecommerce.duckdb -t order_items
```

```json
{
  "table": "order_items",
  "row_count": 340000,
  "columns": [
    {"name": "order_id", "type": "INTEGER", "null_pct": 0, "distinct_count": 125000},
    {"name": "product_id", "type": "INTEGER", "null_pct": 0, "distinct_count": 500},
    {"name": "quantity", "type": "INTEGER", "null_pct": 0, "min": 1, "max": 20},
    {"name": "unit_price", "type": "DOUBLE", "null_pct": 0, "min": 4.99, "max": 999.99}
  ]
}
```

```bash
qdo context -c ./ecommerce.duckdb -t products
```

```json
{
  "table": "products",
  "row_count": 500,
  "columns": [
    {"name": "product_id", "type": "INTEGER", "null_pct": 0, "distinct_count": 500},
    {"name": "name", "type": "VARCHAR", "null_pct": 0, "distinct_count": 500},
    {"name": "category", "type": "VARCHAR", "null_pct": 0, "distinct_count": 12,
     "sample_values": ["Electronics", "Clothing", "Home & Garden", "Books", "Sports"]}
  ]
}
```

**Agent reasoning:** `context` gave me schema, stats, and sample values in one
call per table. I now know the join path, column types, and exact enum strings.
But I don't yet have business context -- what does `status = 'pending'` really
mean? Are there values I should treat specially? Let me check for metadata.

---

## Step 3: Capture one verified fact

The four sampled statuses are not evidence that only four statuses exist. The
agent enumerates the complete column and lets qdo persist the deterministic
result:

```bash
qdo values -c ./ecommerce.duckdb -t orders -C status --write-metadata
```

```json
{
  "table": "orders",
  "column": "status",
  "distinct_count": 5,
  "total_rows": 125000,
  "null_count": 0,
  "truncated": false,
  "values": [
    {"value": "cancelled", "count": 3420},
    {"value": "completed", "count": 97533},
    {"value": "pending", "count": 5800},
    {"value": "shipped", "count": 18200},
    {"value": "test", "count": 47}
  ],
  "stored_metadata": null,
  "metadata_write": {
    "written": [
      {
        "column": "status",
        "field": "valid_values",
        "value": ["cancelled", "completed", "pending", "shipped", "test"],
        "confidence": 0.8
      }
    ],
    "skipped": [],
    "path": ".qdo/metadata/ecommerce/orders.yaml",
    "applied": true
  }
}
```

The exact counts are illustrative, but the important behavior is mechanical:
the complete five-value string set is written with provenance and becomes
available to later `context` and `quality` calls.

---

## Step 4: Add and check business context

The initial write created the YAML scaffold and captured `valid_values`. A
human analyst reviews that file and adds descriptions and caveats that scans
cannot derive:

```bash
qdo metadata edit -c ./ecommerce.duckdb -t orders
```

The resulting metadata combines human-authored context with the captured fact:

```bash
qdo metadata show -c ./ecommerce.duckdb -t orders
```

```json
{
  "table": "orders",
  "connection": "./ecommerce.duckdb",
  "table_description": "Customer orders placed through the website and mobile app.",
  "data_owner": "order-processing-team",
  "update_frequency": "hourly",
  "notes": "Backdated corrections appear as status='completed' with order_date in the past. Exclude status='test' rows in production reports.",
  "row_count": 125000,
  "columns": [
    {
      "name": "order_id", "type": "INTEGER",
      "description": "Primary key, auto-incrementing."
    },
    {
      "name": "customer_id", "type": "INTEGER",
      "description": "FK to customers.customer_id. Nullable for guest checkouts."
    },
    {
      "name": "order_date", "type": "DATE",
      "description": "Date the order was placed (UTC)."
    },
    {
      "name": "status", "type": "VARCHAR",
      "description": "Fulfillment lifecycle status.",
      "valid_values": ["pending", "shipped", "completed", "cancelled", "test"]
    }
  ]
}
```

```bash
qdo metadata show -c ./ecommerce.duckdb -t order_items
```

```json
{
  "table": "order_items",
  "table_description": "Line items for each order. One row per product per order.",
  "columns": [
    {
      "name": "unit_price", "type": "DOUBLE",
      "description": "Price at time of purchase (not current catalog price). Use this for revenue calculations."
    },
    {
      "name": "quantity", "type": "INTEGER",
      "description": "Units ordered. Always >= 1."
    }
  ]
}
```

**Agent reasoning:** The metadata revealed critical information that schema
alone could not:

- There's a `status = 'test'` value that `sample_values` missed (only 4 shown).
  The `valid_values` list is authoritative -- I need to exclude `'test'` rows too.
- `unit_price` is the price *at time of purchase*, confirming it's correct for
  revenue (not a current catalog price that would overcount).
- The `notes` field warns about backdated corrections -- good to know, though
  not relevant for this query.
- `customer_id` is nullable for guest checkouts -- I'm not joining on it, but
  if I were, I'd need a LEFT JOIN.

**If metadata doesn't exist yet,** the agent can bootstrap it:

```bash
qdo metadata init -c ./ecommerce.duckdb -t orders
qdo metadata init -c ./ecommerce.duckdb -t order_items
qdo metadata init -c ./ecommerce.duckdb -t products
```

This creates YAML files at `.qdo/metadata/` with machine-populated stats. The
human analyst fills in descriptions, valid values, and PII flags over time.
Every subsequent agent session benefits from that accumulated context.

---

## Step 5: Write the query

Armed with verified schema, complete status values, and business context, the
agent writes SQL consistent with those recorded facts:

```bash
qdo query -c ./ecommerce.duckdb --sql "
  select
    extract(month from o.order_date) as month,
    p.category,
    sum(oi.quantity * oi.unit_price) as revenue
  from orders o
  join order_items oi on oi.order_id = o.order_id
  join products p on p.product_id = oi.product_id
  where extract(year from o.order_date) = 2024
    and o.status not in ('cancelled', 'test')
  group by 1, 2
  order by 1, 2
"
```

```json
{
  "columns": ["month", "category", "revenue"],
  "row_count": 132,
  "rows": [
    {"month": 1, "category": "Books", "revenue": 15234.50},
    {"month": 1, "category": "Clothing", "revenue": 42891.00},
    "..."
  ]
}
```

The stored facts make the treatment of both `cancelled` and `test` explicit and
reviewable. This example demonstrates the mechanism; the planned benchmark in
`PLAN.md` will test comparative agent outcomes against bare CLI and prose-note
workflows.

---

## Step 6: Validate assumptions with assertions

```bash
qdo assert -c ./ecommerce.duckdb \
  --sql "select count(*) from orders where status = 'cancelled' and extract(year from order_date) = 2024" \
  --expect-gt 0 \
  --name "cancelled orders exist in 2024"
```

```json
{
  "passed": true,
  "actual": 3420,
  "expected": 0,
  "operator": "gt",
  "name": "cancelled orders exist in 2024"
}
```

```bash
qdo assert -c ./ecommerce.duckdb \
  --sql "select count(*) from orders where status = 'test' and extract(year from order_date) = 2024" \
  --expect-gt 0 \
  --name "test orders exist in 2024"
```

```json
{
  "passed": true,
  "actual": 47,
  "expected": 0,
  "operator": "gt",
  "name": "test orders exist in 2024"
}
```

**Agent reasoning:** Both cancelled and test orders exist in 2024. The
assertions confirm that excluding each status materially changes the rows
eligible for the report.

---

## Step 7: Hand off the accumulated context

```bash
qdo report table -c ./ecommerce.duckdb -t orders -o orders-report.html
qdo bundle export -c ./ecommerce.duckdb -t orders -o orders-knowledge.zip
qdo bundle inspect orders-knowledge.zip
```

The report gives a person a single-file table summary. The bundle carries the
metadata to another project; inspecting it confirms what will be handed off.

---

## What Metadata Adds

The workflow above separates facts available from a schema/sample from facts
available in the project metadata. This is a description of the recorded
inputs, not a claim about unmeasured comparative agent performance.

| Schema or sample provides | Stored metadata adds |
|---------------------------|----------------------|
| 4 sampled values for `status` | Complete 5-value set including `test` |
| Numeric type for `unit_price` | Purchase-time price definition |
| Nullable `customer_id` | Guest-checkout explanation |
| No operational caveat | Note about backdated rows |

### Building metadata incrementally

Metadata doesn't have to be complete to be useful. Even partial metadata helps:

```bash
# Start: auto-populate machine fields (stats, types, sample values)
qdo metadata init -c ./ecommerce.duckdb -t orders

# Human fills in what they know (descriptions, valid_values, pii flags)
qdo metadata edit -c ./ecommerce.duckdb -t orders

# Check progress across all tables
qdo metadata list -c ./ecommerce.duckdb

# After data changes: refresh stats without losing human descriptions
qdo metadata refresh -c ./ecommerce.duckdb -t orders
```

`context` automatically merges stored metadata when it exists. The agent
doesn't need to call `metadata show` separately -- descriptions, valid values,
and PII flags appear directly in `context` output. The separate
`metadata show` call is useful when the agent needs the full metadata
(including notes, data owner, update frequency) that `context` doesn't include.

---

## Wide Table Workflow

When working with tables that have many columns (50+), use tiered profiling to avoid slow full-table scans:

```bash
# Step 1: Classify columns (fast — null counts + distinct counts only)
qdo profile -c ./ecommerce.duckdb -t event_log --classify
```

```json
{
  "table": "event_log",
  "row_count": 5000000,
  "categories": {
    "constant": ["_partition_date"],
    "sparse": ["legacy_field_1", "legacy_field_2", "debug_payload"],
    "high_cardinality": ["event_id", "session_id", "request_id"],
    "time": ["created_at", "processed_at"],
    "measure": ["duration_ms", "response_code"],
    "low_cardinality": ["event_type", "platform", "country"],
    "other": ["user_agent", "referrer_url"]
  },
  "column_category": {"event_id": "high_cardinality", "event_type": "low_cardinality", "...": "..."}
}
```

**Agent reasoning:** The classification tells me which columns are useful vs noise.
I only need `event_type`, `platform`, `country`, `duration_ms`, `created_at` for
this analysis. I'll profile just those.

```bash
# Step 2: Full profile on selected columns
qdo profile -c ./ecommerce.duckdb -t event_log --columns "event_type,platform,country,duration_ms,created_at" --top 5

# Step 3: Save this selection for reuse
qdo config column-set save -c ./ecommerce.duckdb -t event_log -n analysis --columns "event_type,platform,country,duration_ms,created_at"

# Step 4: Reuse in future commands
qdo profile -c ./ecommerce.duckdb -t event_log --column-set analysis --top 10
```

---

## Key Patterns

1. **Start with `catalog`** to see all tables and their sizes.
2. **Use `context`** to get schema, stats, and sample values in one call.
   If metadata exists, it's merged in automatically.
3. **Capture verified enum-like values** with `values --write-metadata` when
   the column is a small string set. Future `context` and `quality` calls then
   consume that fact automatically.
4. **Check `metadata show`** for business context that goes beyond schema:
   table-level notes, data owner, update frequency, and the full
   `valid_values` list (which may include values too rare for `sample_values`).
5. **Read `sample_values`** to get exact enum strings for WHERE clauses --
   don't guess. But prefer `valid_values` from metadata when available.
6. **Read `null_pct`** to decide if you need NULL handling (LEFT JOIN guards,
   COALESCE, IS NOT NULL filters).
7. **Read `min`/`max`** on date columns to confirm the data range covers
   your filter.
8. **Use `assert`** to validate assumptions about the data before delivering
   the final query.
9. **Bootstrap metadata with `metadata init`** if none exists yet -- even
   without human descriptions, the machine-populated fields help future
   sessions.

---

## Quick Reference

| Goal | Command |
|------|---------|
| See all tables | `qdo catalog -c <conn>` |
| Understand one table | `qdo context -c <conn> -t <table>` |
| Business context for a table | `qdo metadata show -c <conn> -t <table>` |
| Bootstrap metadata | `qdo metadata init -c <conn> -t <table>` |
| See sample rows | `qdo preview -c <conn> -t <table> -r 10` |
| Check a column's values | `qdo values -c <conn> -t <table> -C <col>` |
| Capture a small string enum | `qdo values -c <conn> -t <table> -C <col> --write-metadata` |
| Run a query | `qdo query -c <conn> --sql "..."` |
| Validate a result | `qdo assert -c <conn> --sql "..." --expect N` |
| Check data quality | `qdo quality -c <conn> -t <table>` |
| Aggregate values | `qdo query -c <conn> --sql "select ..., sum(...) from ... group by ..."` |
| Metadata completeness | `qdo metadata list -c <conn>` |
| Classify wide table columns | `qdo profile -c <conn> -t <table> --classify` |
| Save column selection | `qdo config column-set save -c <conn> -t <table> -n <name> --columns "..."` |
| Reuse column selection | `qdo profile -c <conn> -t <table> --column-set <name>` |
