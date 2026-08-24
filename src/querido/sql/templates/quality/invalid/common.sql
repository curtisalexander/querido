select count(*) as invalid
from {{ source }}
where "{{ column }}" is not null
  and "{{ column }}" not in (
    {%- for value in values %}{{ placeholder }}{% if not loop.last %}, {% endif %}{% endfor -%}
  )
