CREATE TABLE IF NOT EXISTS merchant_release (
    merchant text NOT NULL,
    release_id text NOT NULL,
    edition integer NOT NULL,
    title text NOT NULL,
    parent_id text,
    restored_from text,
    knowledge_release_id text NOT NULL,
    config jsonb NOT NULL,
    operator text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (merchant, release_id),
    UNIQUE (merchant, edition),
    FOREIGN KEY (merchant, knowledge_release_id) REFERENCES knowledge_release
);

CREATE TABLE IF NOT EXISTS merchant_setting_change (
    merchant text NOT NULL, operator text NOT NULL, changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    settings jsonb NOT NULL
);

CREATE TABLE IF NOT EXISTS merchant_draft (
    merchant text NOT NULL,
    id text NOT NULL,
    parent_id text NOT NULL,
    title text NOT NULL,
    config jsonb NOT NULL,
    revisions text[] NOT NULL,
    published_id text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (merchant,id),
    FOREIGN KEY (merchant,parent_id) REFERENCES merchant_release
);

CREATE TABLE IF NOT EXISTS merchant_rsi_run (
    merchant text NOT NULL, id uuid NOT NULL, parent_id text NOT NULL,
    report jsonb NOT NULL, operator text NOT NULL,
    reviews jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    decision text, reason text, decided_by text, decided_at timestamptz, published_id text,
    PRIMARY KEY (merchant,id),
    FOREIGN KEY (merchant,parent_id) REFERENCES merchant_release,
    FOREIGN KEY (merchant,published_id) REFERENCES merchant_release
);
