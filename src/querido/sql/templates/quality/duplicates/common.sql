select coalesce(sum(dup_count - 1), 0) as duplicates
from (
    select
    {% for col in columns %}
        "{{ col.name }}"{% if not loop.last %},{% endif %}
    {% endfor %}
        , count(*) as dup_count
    from {{ table | quote_ident }}
    group by
    {% for col in columns %}
        "{{ col.name }}"{% if not loop.last %},{% endif %}
    {% endfor %}
    having count(*) > 1
) as _d
