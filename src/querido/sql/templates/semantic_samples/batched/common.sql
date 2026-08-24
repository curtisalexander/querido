{% for column in columns %}
select * from (
    select
        {{ placeholder }} as col_name,
        cast("{{ column }}" as varchar) as val
    from {{ table | quote_ident }}
    where "{{ column }}" is not null
    group by "{{ column }}"
    limit {{ limit }}
){% if not loop.last %}
union all
{% endif %}
{% endfor %}
