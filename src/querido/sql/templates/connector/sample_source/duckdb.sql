{% if percent is not none %}
(select *
 from {{ table | quote_ident }}
 using sample {{ "%.4f" | format(percent) }} percent (system)) as _sample
{% else %}
(select *
 from {{ table | quote_ident }}
 using sample {{ sample_size }}) as _sample
{% endif %}
