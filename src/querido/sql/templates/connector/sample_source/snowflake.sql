{% if percent is not none %}
(select *
 from {{ table | quote_ident }}
 sample bernoulli ({{ "%.4f" | format(percent) }})) as _sample
{% else %}
(select *
 from {{ table | quote_ident }}
 sample ({{ sample_size }} rows)) as _sample
{% endif %}
