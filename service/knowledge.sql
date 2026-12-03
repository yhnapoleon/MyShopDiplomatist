-- Blobs are content-addressed. Every relationship, including releases, carries the tenant.
CREATE TABLE IF NOT EXISTS knowledge_original (
    merchant text NOT NULL, sha256 text NOT NULL, content bytea NOT NULL,
    PRIMARY KEY(merchant, sha256),
    CHECK (sha256 = encode(sha256(content), 'hex'))
);
CREATE TABLE IF NOT EXISTS knowledge_document (
    merchant text NOT NULL, revision text NOT NULL, document_key text NOT NULL,
    filename text NOT NULL, title text NOT NULL, kind text NOT NULL, sha256 text NOT NULL,
    metadata jsonb NOT NULL, issues jsonb NOT NULL, index_version text NOT NULL,
    valid_from timestamptz NOT NULL, valid_until timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (merchant, revision),
    FOREIGN KEY (merchant, sha256) REFERENCES knowledge_original,
    CHECK (valid_until IS NULL OR valid_until > valid_from)
);
CREATE TABLE IF NOT EXISTS knowledge_segment (
    merchant text NOT NULL, segment_id text NOT NULL, revision text NOT NULL,
    position integer NOT NULL, text text NOT NULL, locator text NOT NULL,
    sku text, size text, device text, activity text, region text, event text,
    fields jsonb NOT NULL, parents jsonb NOT NULL, embedding real[] NOT NULL,
    PRIMARY KEY (merchant, segment_id),
    UNIQUE (merchant, revision, position),
    FOREIGN KEY (merchant, revision) REFERENCES knowledge_document
);
CREATE TABLE IF NOT EXISTS knowledge_release (
    merchant text NOT NULL, release_id text NOT NULL, parent_id text,
    approved_by text NOT NULL, action text NOT NULL, restored_from text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (merchant, release_id),
    FOREIGN KEY (merchant, parent_id) REFERENCES knowledge_release,
    FOREIGN KEY (merchant, restored_from) REFERENCES knowledge_release
);
CREATE TABLE IF NOT EXISTS knowledge_member (
    merchant text NOT NULL, release_id text NOT NULL, revision text NOT NULL,
    PRIMARY KEY (merchant, release_id, revision),
    FOREIGN KEY (merchant, release_id) REFERENCES knowledge_release,
    FOREIGN KEY (merchant, revision) REFERENCES knowledge_document
);
CREATE TABLE IF NOT EXISTS knowledge_head (
    merchant text PRIMARY KEY, release_id text,
    FOREIGN KEY (merchant, release_id) REFERENCES knowledge_release
);
CREATE TABLE IF NOT EXISTS knowledge_revocation (
    merchant text NOT NULL, revision text NOT NULL, reason text NOT NULL, actor text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (merchant, revision),
    FOREIGN KEY (merchant, revision) REFERENCES knowledge_document
);
CREATE TABLE IF NOT EXISTS knowledge_bootstrap (name text PRIMARY KEY);
CREATE OR REPLACE FUNCTION knowledge_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'immutable knowledge record in %', TG_TABLE_NAME;
END $$;
DO $$
DECLARE tbl text;
BEGIN
    FOREACH tbl IN ARRAY ARRAY['knowledge_original','knowledge_document','knowledge_segment',
        'knowledge_release','knowledge_member','knowledge_revocation'] LOOP
        EXECUTE format('CREATE OR REPLACE TRIGGER immutable BEFORE UPDATE OR DELETE ON %I
            FOR EACH ROW EXECUTE FUNCTION knowledge_immutable()', tbl);
    END LOOP;
END $$;
