-- Standalone mode only. Reduced stand-ins for the two Wardrowbe core tables this
-- project references, keeping the upstream column names (checked against
-- Anyesh/wardrowbe backend/app/models on 2026-12-18; lengths and the many
-- upstream columns this project never touches are omitted on purpose).
--
-- The same extension schema (0002) therefore runs unchanged on a real Wardrowbe
-- database and on the PGlite development database.
--
-- Never apply to a real Wardrowbe database: if public.clothing_items already
-- exists and was not created here, the guard below aborts the migration.
-- (to_regclass / obj_description return NULL for a missing table instead of
-- raising, so the check also works on an empty database.)
DO $$
BEGIN
    IF to_regclass('public.clothing_items') IS NOT NULL
       AND obj_description(to_regclass('public.clothing_items'), 'pg_class')
           IS DISTINCT FROM 'wardrobe-intelligence standalone stand-in; not a Wardrowbe table'
    THEN
        RAISE EXCEPTION 'public.clothing_items exists and was not created by wardrobe-intelligence standalone mode';
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS public.users (
    id            uuid PRIMARY KEY,
    email         varchar(255) NOT NULL UNIQUE,
    display_name  varchar(100) NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE public.users IS 'wardrobe-intelligence standalone stand-in; not a Wardrowbe table';

CREATE TABLE IF NOT EXISTS public.clothing_items (
    id             uuid PRIMARY KEY,
    user_id        uuid NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    -- Wardrowbe's idempotency token; here it is the staged main-photo SHA-256.
    upload_key     varchar(255),
    type           varchar(50) NOT NULL DEFAULT 'unknown',
    subtype        varchar(50),
    name           varchar(255) NOT NULL DEFAULT '',
    brand          varchar(100),
    tags           jsonb NOT NULL DEFAULT '{}'::jsonb,
    colors         text[] NOT NULL DEFAULT '{}',
    primary_color  varchar(50),
    status         varchar(20) NOT NULL DEFAULT 'ready',
    needs_wash     boolean NOT NULL DEFAULT false,
    is_archived    boolean NOT NULL DEFAULT false,
    favorite       boolean NOT NULL DEFAULT false,
    notes          text,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT clothing_items_upload_key UNIQUE (user_id, upload_key)
);
COMMENT ON TABLE public.clothing_items IS 'wardrobe-intelligence standalone stand-in; not a Wardrowbe table';
