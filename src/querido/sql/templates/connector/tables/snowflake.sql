select table_name, table_type
from {{ database | quote_ident }}.information_schema.tables
where table_schema = {{ placeholder }}
order by table_name
