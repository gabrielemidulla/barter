-- `transactor` owns the tables and runs migrations. The API and the worker use `transactor_api`.
\set owner `cat /run/secrets/database_owner_password`
\set api `cat /run/secrets/database_api_password`
\set copier `cat /run/secrets/database_copier_password`
CREATE ROLE transactor LOGIN PASSWORD :'owner';
CREATE ROLE transactor_api LOGIN PASSWORD :'api';
CREATE ROLE copier LOGIN REPLICATION PASSWORD :'copier';
CREATE DATABASE transactor OWNER transactor;
REVOKE ALL ON DATABASE transactor FROM PUBLIC;
GRANT CONNECT ON DATABASE transactor TO transactor_api;
