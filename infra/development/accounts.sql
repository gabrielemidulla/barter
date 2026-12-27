-- The API logs in as this account. The migration decides what it can do.
CREATE ROLE transactor_api LOGIN PASSWORD 'dev';
