-- Extension schema: approved garment profiles, their revision history and a
-- catalog view over the native items. Identical in both modes:
--   * attached mode  -> apply to the Wardrowbe PostgreSQL database (idempotent);
--   * standalone mode -> applied right after 0001_standalone_core.sql on PGlite.
-- The migration runner wraps this file in one transaction.
CREATE SCHEMA IF NOT EXISTS wardrobe_intel;
CREATE TABLE IF NOT EXISTS wardrobe_intel.profiles (
    item_id uuid PRIMARY KEY REFERENCES public.clothing_items(id) ON DELETE CASCADE,
    owner_id uuid NOT NULL,
    source_key text NOT NULL CHECK (source_key ~ '^[0-9a-f]{64}$'),
    profile_hash text NOT NULL CHECK (profile_hash ~ '^[0-9a-f]{64}$'),
    schema_version text NOT NULL,
    document jsonb NOT NULL CHECK (jsonb_typeof(document) = 'object'),
    approved_at timestamptz NOT NULL DEFAULT now(),
    revision integer NOT NULL DEFAULT 1 CHECK (revision >= 1),
    UNIQUE(owner_id,source_key)
);
CREATE TABLE IF NOT EXISTS wardrobe_intel.profile_revisions (
    item_id uuid NOT NULL REFERENCES wardrobe_intel.profiles(item_id) ON DELETE CASCADE,
    revision integer NOT NULL CHECK (revision >= 1),
    profile_hash text NOT NULL,
    document jsonb NOT NULL,
    approved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(item_id,revision)
);
CREATE INDEX IF NOT EXISTS wi_owner_idx ON wardrobe_intel.profiles(owner_id);
CREATE INDEX IF NOT EXISTS wi_document_idx ON wardrobe_intel.profiles USING gin(document);
CREATE OR REPLACE VIEW wardrobe_intel.catalog AS
SELECT c.id AS item_id,c.user_id AS owner_id,c.name,c.type,
       c.is_archived,c.needs_wash,p.schema_version,p.approved_at,p.revision,
       (p.document #>> '{profile,analysis,aesthetics,maturity,value}')::int AS maturity,
       (p.document #>> '{profile,analysis,aesthetics,visual_hardness,value}')::int AS visual_hardness,
       (p.document #>> '{profile,analysis,aesthetics,premium_look,value}')::int AS premium_look,
       (p.document #>> '{derived,temperature,min_c}')::numeric AS temp_min_c,
       (p.document #>> '{derived,temperature,max_c}')::numeric AS temp_max_c,
       p.document
FROM wardrobe_intel.profiles p JOIN public.clothing_items c
  ON c.id=p.item_id AND c.user_id=p.owner_id;
