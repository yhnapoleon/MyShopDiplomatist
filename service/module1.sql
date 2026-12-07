-- Additive migration. Original M1 rows provide the import baseline.
CREATE TABLE IF NOT EXISTS dialogue_migration (name text PRIMARY KEY);
ALTER TABLE demo_session ADD COLUMN IF NOT EXISTS expires_at timestamptz NOT NULL DEFAULT (now() + interval '1 day');
ALTER TABLE conversation ADD COLUMN IF NOT EXISTS active_case_id uuid;
ALTER TABLE conversation ADD COLUMN IF NOT EXISTS candidates jsonb NOT NULL DEFAULT '[]';
ALTER TABLE conversation ADD COLUMN IF NOT EXISTS login_request jsonb;
CREATE TABLE IF NOT EXISTS case_view (
    id uuid PRIMARY KEY, conversation_id uuid NOT NULL REFERENCES conversation,
    kind text NOT NULL, version integer NOT NULL, goal text NOT NULL,
    phase text NOT NULL, owner text NOT NULL, pending_question text, release_id text NOT NULL,
    state jsonb NOT NULL, created_seq integer NOT NULL, last_focus_seq integer NOT NULL
);
CREATE INDEX IF NOT EXISTS case_view_conversation ON case_view(conversation_id,last_focus_seq DESC);
ALTER TABLE turn ADD COLUMN IF NOT EXISTS case_id uuid REFERENCES case_view;
ALTER TABLE turn ADD COLUMN IF NOT EXISTS expected_version integer;
ALTER TABLE turn ADD COLUMN IF NOT EXISTS status text NOT NULL DEFAULT 'completed';
ALTER TABLE turn ADD COLUMN IF NOT EXISTS work jsonb;
ALTER TABLE turn ADD COLUMN IF NOT EXISTS context jsonb;
ALTER TABLE turn ADD COLUMN IF NOT EXISTS lease_id uuid;
ALTER TABLE turn ADD COLUMN IF NOT EXISTS lease_until timestamptz;
ALTER TABLE turn ADD COLUMN IF NOT EXISTS accepted_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE turn ADD COLUMN IF NOT EXISTS failure text;
ALTER TABLE turn ADD COLUMN IF NOT EXISTS attempts integer NOT NULL DEFAULT 0;
ALTER TABLE turn ADD COLUMN IF NOT EXISTS available_at timestamptz NOT NULL DEFAULT now();
CREATE UNIQUE INDEX IF NOT EXISTS dialogue_turn_id ON turn(id);
-- Updated on an independent connection while the worker holds the turn lock.
-- The lease and activity IDs distinguish a retry from an already committed call.
CREATE TABLE IF NOT EXISTS turn_tool_activity (
    turn_id uuid PRIMARY KEY, lease_id uuid NOT NULL, activity_id uuid NOT NULL,
    tool text NOT NULL, subject text NOT NULL
);
-- Receipts are written independently of the business transaction, including failed attempts.
CREATE TABLE IF NOT EXISTS turn_model_observation (
    attempt_id uuid PRIMARY KEY, turn_id uuid NOT NULL, model text NOT NULL,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(), first_delta_at timestamptz,
    finished_at timestamptz, request_id text, usage jsonb, outcome text NOT NULL DEFAULT 'waiting'
);
CREATE INDEX IF NOT EXISTS turn_model_by_turn ON turn_model_observation(turn_id,started_at);
-- Earlier events have no reliable emission time. Leave their timestamps unknown.
ALTER TABLE conversation_event ADD COLUMN IF NOT EXISTS recorded_at timestamptz;
ALTER TABLE conversation_event ALTER COLUMN recorded_at SET DEFAULT clock_timestamp();
CREATE TABLE IF NOT EXISTS reply_feedback (
    conversation_id uuid NOT NULL, seq integer NOT NULL,
    choice text NOT NULL CHECK (choice IN ('trust','verify')),
    updated_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(conversation_id,seq),
    FOREIGN KEY(conversation_id,seq) REFERENCES conversation_event(conversation_id,seq)
);
CREATE INDEX IF NOT EXISTS dialogue_unfinished ON turn(status,accepted_at) WHERE status IN ('pending','running');
CREATE TABLE IF NOT EXISTS desk_session (
    token text PRIMARY KEY, merchant text NOT NULL, agent text NOT NULL, expires_at timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS case_command (
    case_id uuid REFERENCES case_view, actor text NOT NULL, request_key uuid NOT NULL,
    body jsonb NOT NULL, receipt jsonb NOT NULL, PRIMARY KEY(case_id,actor,request_key)
);
CREATE TABLE IF NOT EXISTS case_private_note (
    case_id uuid REFERENCES case_view, actor text NOT NULL, version integer NOT NULL, note text NOT NULL,
    PRIMARY KEY(case_id,version)
);

-- Reconstruct only a verified M1 pair: the original synchronous turn had exactly
-- one buyer input immediately followed by its public answer. Keep payloads immutable.
CREATE TABLE IF NOT EXISTS legacy_case_input (
    conversation_id uuid, seq integer, case_id uuid REFERENCES service_case(id),
    PRIMARY KEY(conversation_id,seq),
    FOREIGN KEY(conversation_id,seq) REFERENCES conversation_event
);
INSERT INTO legacy_case_input
SELECT t.conversation_id,t.input_seq,s.id FROM turn t
JOIN conversation_event i ON i.conversation_id=t.conversation_id AND i.seq=t.input_seq
JOIN conversation_event a ON a.conversation_id=i.conversation_id AND a.seq=i.seq+1
JOIN service_case s ON s.conversation_id=a.conversation_id AND s.id::text=a.payload->>'case_id'
WHERE t.case_id IS NULL AND i.payload->>'role'='buyer' AND i.payload->>'case_id' IS NULL AND a.payload->>'role'='agent'
ON CONFLICT DO NOTHING;
