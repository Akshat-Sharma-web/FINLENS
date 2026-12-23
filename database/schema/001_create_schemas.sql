
-- FINLENS: Corporate Financial Vulnerability
-- and Early Warning Analytics
--
-- Migration: 001_create_schemas
-- Purpose: Initialize logical database schemas.
-- Prerequisite: Connect to the finlens database
-- as its owner, finlens_user.

BEGIN;

CREATE SCHEMA IF NOT EXISTS reference
    AUTHORIZATION finlens_user;

CREATE SCHEMA IF NOT EXISTS raw
    AUTHORIZATION finlens_user;

CREATE SCHEMA IF NOT EXISTS standardized
    AUTHORIZATION finlens_user;

CREATE SCHEMA IF NOT EXISTS analytics
    AUTHORIZATION finlens_user;

CREATE SCHEMA IF NOT EXISTS audit
    AUTHORIZATION finlens_user;

COMMIT;
