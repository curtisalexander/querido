{% for table in tables %}
select {{ placeholder }} as name, count(*) as cnt
from {{ table | quote_ident }}{% if not loop.last %}
union all
{% endif %}
{% endfor %}
