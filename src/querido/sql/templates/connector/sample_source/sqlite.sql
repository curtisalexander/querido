{% if modulus is not none %}
(select *
 from {{ table | quote_ident }}
 where abs(random()) % {{ modulus }} = 0
 limit {{ sample_size }}) as _sample
{% else %}
(select *
 from {{ table | quote_ident }}
 where abs(random()) % max(
     (select count(*) from {{ table | quote_ident }}) / {{ sample_size }},
     1
 ) = 0
 limit {{ sample_size }}) as _sample
{% endif %}
