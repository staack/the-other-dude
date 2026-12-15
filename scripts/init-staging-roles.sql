-- Executed by psql on first initialization of the staging data directory.
\set ON_ERROR_STOP on
\getenv app_password TOD_STAGING_APP_PASSWORD
\getenv poller_password TOD_STAGING_POLLER_PASSWORD
SELECT format('CREATE ROLE app_user LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L', :'app_password') \gexec
SELECT format('CREATE ROLE poller_user LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE BYPASSRLS PASSWORD %L', :'poller_password') \gexec
GRANT USAGE ON SCHEMA public TO app_user, poller_user;
