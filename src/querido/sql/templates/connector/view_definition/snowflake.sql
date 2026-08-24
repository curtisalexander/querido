select view_definition
from {{ database | quote_ident }}.information_schema.views
where table_schema = {{ placeholder }}
  and table_name = {{ placeholder }}
