select distinct "{{ column }}" as val
from {{ table | quote_ident }}
where "{{ column }}" is not null
limit {{ limit }}
