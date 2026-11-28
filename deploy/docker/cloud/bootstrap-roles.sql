-- Creates the two roles and the database the control plane needs. `python -m keelgate_cloud
-- migrate` grants the application role its access but does not create it.
--
-- Run once as the database administrator, with both passwords in the environment (psql 15+):
--   KG_OWNER_PASSWORD=... KG_APP_PASSWORD=... \
--     psql "$ADMIN_DSN" -f bootstrap-roles.sql
-- Safe to run again: it then only resets the two passwords.
--
-- Tenant isolation depends on kg_app staying NOSUPERUSER, NOBYPASSRLS and owning nothing.

\set ON_ERROR_STOP on
\getenv owner_password KG_OWNER_PASSWORD
\getenv app_password KG_APP_PASSWORD

SELECT 'CREATE ROLE kg_owner'
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'kg_owner') \gexec
SELECT 'CREATE ROLE kg_app'
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'kg_app') \gexec

-- NOSUPERUSER and NOBYPASSRLS are the defaults of CREATE ROLE. They are not restated in an ALTER
-- because a managed-database administrator (such as the RDS master user) may not change them. The
-- check at the end fails if either was ever turned on.
ALTER ROLE kg_owner LOGIN NOCREATEDB NOCREATEROLE PASSWORD :'owner_password';
ALTER ROLE kg_app LOGIN NOCREATEDB NOCREATEROLE PASSWORD :'app_password';

-- A non-superuser administrator needs membership to create a database owned by another role.
GRANT kg_owner TO CURRENT_USER;

SELECT 'CREATE DATABASE keelgate_cloud OWNER kg_owner'
 WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'keelgate_cloud') \gexec

REVOKE ALL ON DATABASE keelgate_cloud FROM PUBLIC;
GRANT CONNECT ON DATABASE keelgate_cloud TO kg_app;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_roles
         WHERE rolname IN ('kg_owner', 'kg_app') AND (rolsuper OR rolbypassrls)
    ) THEN
        RAISE EXCEPTION 'kg_owner and kg_app must be neither superuser nor BYPASSRLS';
    END IF;
    IF pg_has_role('kg_app', 'kg_owner', 'MEMBER') THEN
        RAISE EXCEPTION 'kg_app must not be a member of kg_owner';
    END IF;
END
$$;
