select sql
from duckdb_views()
where schema_name = 'main'
  and lower(view_name) = lower({{ placeholder }})
