select row_count
from {{ database | quote_ident }}.information_schema.tables
where table_schema = {{ placeholder }}
  and table_name = {{ placeholder }}
