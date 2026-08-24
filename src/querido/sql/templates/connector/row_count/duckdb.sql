select estimated_size
from duckdb_tables()
where schema_name = 'main'
  and lower(table_name) = lower({{ placeholder }})
