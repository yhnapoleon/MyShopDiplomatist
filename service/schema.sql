CREATE TABLE IF NOT EXISTS demo_session (
    token text PRIMARY KEY, merchant text NOT NULL, buyer text NOT NULL
);
CREATE TABLE IF NOT EXISTS knowledge_operator_session (
    token text PRIMARY KEY, merchant text NOT NULL, operator text NOT NULL,
    expires_at timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS conversation (
    id uuid PRIMARY KEY, merchant text NOT NULL, buyer text NOT NULL, request_key uuid NOT NULL,
    focus text, seq integer NOT NULL DEFAULT 0, UNIQUE (merchant,buyer,request_key)
);
CREATE SEQUENCE IF NOT EXISTS demo_order_number START 70001;
CREATE TABLE IF NOT EXISTS demo_journey (
    conversation_id uuid PRIMARY KEY REFERENCES conversation, scenario text NOT NULL, order_ref text
);
CREATE UNIQUE INDEX IF NOT EXISTS demo_journey_order ON demo_journey(order_ref) WHERE order_ref IS NOT NULL;
CREATE TABLE IF NOT EXISTS store_visit (
    conversation_id uuid PRIMARY KEY REFERENCES conversation,
    product text NOT NULL, option text NOT NULL, quantity integer NOT NULL CHECK (quantity BETWEEN 1 AND 5),
    order_ref text UNIQUE, created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE store_visit ADD COLUMN IF NOT EXISTS canceled_before_ship integer NOT NULL DEFAULT 0;
ALTER TABLE store_visit ADD COLUMN IF NOT EXISTS scenario text;
ALTER TABLE store_visit ADD COLUMN IF NOT EXISTS simulation_error text;
CREATE TABLE IF NOT EXISTS store_observation (
    conversation_id uuid REFERENCES store_visit(conversation_id),
    stage text NOT NULL, subject text NOT NULL, seq integer NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    viewed_at timestamptz, feedback_at timestamptz,
    choice text CHECK (choice IN ('trust','verify')),
    PRIMARY KEY(conversation_id,stage,subject)
);
CREATE TABLE IF NOT EXISTS service_case (
    conversation_id uuid REFERENCES conversation, kind text NOT NULL, id uuid NOT NULL UNIQUE,
    version integer NOT NULL, state jsonb NOT NULL, PRIMARY KEY(conversation_id,kind)
);
CREATE TABLE IF NOT EXISTS conversation_event (
    conversation_id uuid REFERENCES conversation, seq integer NOT NULL,
    payload jsonb NOT NULL, PRIMARY KEY(conversation_id,seq)
);
CREATE TABLE IF NOT EXISTS turn (
    conversation_id uuid REFERENCES conversation, request_key uuid NOT NULL, id uuid NOT NULL,
    input jsonb NOT NULL, input_seq integer NOT NULL, PRIMARY KEY(conversation_id,request_key)
);
CREATE TABLE IF NOT EXISTS tool_call (
    conversation_id uuid REFERENCES conversation, case_id uuid NOT NULL,
    input_seq integer NOT NULL, tool text NOT NULL, args jsonb NOT NULL, evidence jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS size_row (
    merchant text, style text, size text, sleeve_cm integer NOT NULL, source text NOT NULL,
    PRIMARY KEY(merchant,style,size)
);
CREATE TABLE IF NOT EXISTS parcel (
    merchant text, package text, status text NOT NULL, scanned_at text NOT NULL,
    PRIMARY KEY(merchant,package)
);
CREATE TABLE IF NOT EXISTS order_line (
    merchant text, buyer text, order_ref text, line text, label text NOT NULL, color text NOT NULL,
    placed_at timestamp NOT NULL, variant text NOT NULL, package text NOT NULL,
    PRIMARY KEY(merchant,buyer,order_ref,line), FOREIGN KEY(merchant,package) REFERENCES parcel
);
ALTER TABLE order_line ADD COLUMN IF NOT EXISTS purchased_attributes jsonb NOT NULL DEFAULT '{}';
CREATE TABLE IF NOT EXISTS customer_replay (
    id uuid PRIMARY KEY, merchant text NOT NULL, result jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS demo_ticket (
    merchant text, buyer text, id text PRIMARY KEY, request text NOT NULL, status text NOT NULL
);
CREATE TABLE IF NOT EXISTS buyer_preferences (
    merchant text NOT NULL, buyer text NOT NULL, layout text NOT NULL, service_mode text NOT NULL,
    PRIMARY KEY (merchant, buyer)
);
