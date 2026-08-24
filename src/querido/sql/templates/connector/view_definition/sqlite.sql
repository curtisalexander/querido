select sql
from sqlite_master
where type = 'view'
  and name = {{ placeholder }}
