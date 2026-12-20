#!/bin/bash
set -e

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
    SELECT 'CREATE DATABASE lisenare_db'
    WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'lisenare_db')\gexec

    SELECT 'CREATE DATABASE lisenare_db_dev'
    WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'lisenare_db_dev')\gexec

    \c lisenare_db
    CREATE EXTENSION IF NOT EXISTS vector;
    CREATE EXTENSION IF NOT EXISTS pgroonga;

    \c lisenare_db_dev
    CREATE EXTENSION IF NOT EXISTS vector;
    CREATE EXTENSION IF NOT EXISTS pgroonga;
EOSQL
