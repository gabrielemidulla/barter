-- `barter` owns the tables and runs migrations. The API and the worker use `barter_api`.
\set owner `cat /run/secrets/database_owner_password`
\set api `cat /run/secrets/database_api_password`
\set copier `cat /run/secrets/database_copier_password`
CREATE ROLE barter LOGIN PASSWORD :'owner';
CREATE ROLE barter_api LOGIN PASSWORD :'api';
CREATE ROLE copier LOGIN REPLICATION PASSWORD :'copier';
CREATE DATABASE barter OWNER barter;
REVOKE ALL ON DATABASE barter FROM PUBLIC;
GRANT CONNECT ON DATABASE barter TO barter_api;
