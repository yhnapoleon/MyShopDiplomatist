CREATE TABLE IF NOT EXISTS refund_reconcile_policy (
    merchant text PRIMARY KEY,
    timeout_seconds integer NOT NULL CHECK (timeout_seconds > 0),
    poll_seconds integer NOT NULL CHECK (poll_seconds > 0)
);
INSERT INTO refund_reconcile_policy VALUES ('apparel',60,5),('electronics',60,5)
ON CONFLICT DO NOTHING;

ALTER TABLE refund_operation ADD COLUMN IF NOT EXISTS reconcile_until timestamptz;
CREATE TABLE IF NOT EXISTS refund_dispatch_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    operation_id uuid NOT NULL REFERENCES refund_operation,
    stage text NOT NULL, evidence jsonb NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS refund_dispatch_history ON refund_dispatch_audit(operation_id,id);

-- The simulator commits through its own connection, independently of the local ledger.
CREATE TABLE IF NOT EXISTS simulated_refund_application (
    operation_id uuid PRIMARY KEY, merchant text NOT NULL, buyer text NOT NULL,
    upstream_ref text NOT NULL UNIQUE, frozen jsonb NOT NULL,
    decision text NOT NULL CHECK (decision IN ('accepted','refused')),
    received_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE IF NOT EXISTS store_return_parcel (
    operation_id uuid PRIMARY KEY REFERENCES refund_operation, parcel text UNIQUE NOT NULL,
    shipped_at timestamptz NOT NULL DEFAULT now(), received_at timestamptz
);

-- Optional operator-selected response for an individual simulation.
CREATE TABLE IF NOT EXISTS simulated_refund_refusal (operation_id uuid PRIMARY KEY REFERENCES refund_operation);
CREATE TABLE IF NOT EXISTS refund_provider_event (
    source text NOT NULL, event_id text NOT NULL, operation_id uuid NOT NULL REFERENCES refund_operation,
    kind text NOT NULL, received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(source,event_id)
);
