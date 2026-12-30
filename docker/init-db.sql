-- Automatically runs on first Postgres initialization.
-- Primary DB (umbrella) is created via POSTGRES_DB; create PriceBuddy DB alongside it.
SELECT 'CREATE DATABASE pricebuddy'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'pricebuddy')\gexec
