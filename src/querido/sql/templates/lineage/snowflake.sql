select *
from table(
    snowflake.core.get_lineage(
        {{ placeholder }},
        {{ placeholder }},
        {{ placeholder }},
        {{ placeholder }}
    )
)
