select
    count(*) as _total_rows
{% for col in columns %}
    , count(*) - count("{{ col.name }}") as "{{ col.name }}_nulls"
{% if approx %}
    , approx_count_distinct("{{ col.name }}") as "{{ col.name }}_distinct"
{% else %}
    , count(distinct "{{ col.name }}") as "{{ col.name }}_distinct"
{% endif %}
    , min("{{ col.name }}") as "{{ col.name }}_min"
    , max("{{ col.name }}") as "{{ col.name }}_max"
{% endfor %}
from {{ source }}
