with grouped as (
    select "{{ column }}" as value, count(*) as count
    from {{ table | quote_ident }}
    group by "{{ column }}"
)
select
    value,
    count,
    (select sum(count) from grouped) as total_rows,
    coalesce((select count from grouped where value is null), 0) as null_count,
    count(*) over() as distinct_count
from grouped
where value is not null
order by count desc, value asc
limit {{ limit }}
