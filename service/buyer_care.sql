CREATE TABLE IF NOT EXISTS display_solution_plan (
    conversation_id uuid PRIMARY KEY REFERENCES conversation,
    revision integer NOT NULL, answers jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS care_commitment (
    case_id uuid PRIMARY KEY REFERENCES case_view(id), conversation_id uuid NOT NULL REFERENCES conversation,
    merchant text NOT NULL, buyer text NOT NULL, order_ref text NOT NULL, parcel text NOT NULL,
    followup_id bigint NOT NULL REFERENCES service_followup, stage text NOT NULL,
    baseline text NOT NULL, due_at timestamptz, checked_at timestamptz, result text NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS care_due ON care_commitment(due_at) WHERE stage='跟进中';
CREATE UNIQUE INDEX IF NOT EXISTS care_active_package ON care_commitment(merchant,buyer,order_ref,parcel)
    WHERE stage IN ('待确认','跟进中','待反馈');
CREATE TABLE IF NOT EXISTS care_home_preference (
    merchant text, buyer text, standard boolean NOT NULL DEFAULT false, pinned text, PRIMARY KEY(merchant,buyer)
);
CREATE TABLE IF NOT EXISTS care_fast_policy (
    merchant text PRIMARY KEY, max_cents integer NOT NULL CHECK(max_cents>=0), version integer NOT NULL DEFAULT 1
);
INSERT INTO care_fast_policy(merchant,max_cents) VALUES ('apparel',10000),('electronics',15000) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS care_pickup (
    operation_id uuid PRIMARY KEY REFERENCES refund_operation, parcel text NOT NULL UNIQUE,
    booked_at timestamptz NOT NULL DEFAULT now(), scanned_at timestamptz, max_cents integer NOT NULL,
    policy_version integer NOT NULL, decision text, approved boolean NOT NULL DEFAULT false
);

CREATE TABLE IF NOT EXISTS sale_stock (
    merchant text, sku text, option text, available integer NOT NULL CHECK(available>=0),
    dispatch_days integer NOT NULL, PRIMARY KEY(merchant,sku,option)
);
INSERT INTO sale_stock VALUES ('apparel','regular','M',80,0),('apparel','regular','L',35,0),
 ('apparel','collab','M',35,2),('apparel','collab','L',25,2),
 ('electronics','power','标准款',60,0),('electronics','power','雾蓝款',20,0),('electronics','travel','标准款',25,1) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS delivery_lane (
    merchant text, city text, min_days integer NOT NULL,max_days integer NOT NULL, PRIMARY KEY(merchant,city)
);
INSERT INTO delivery_lane VALUES ('apparel','上海',1,2),('apparel','杭州',1,1),('apparel','北京',2,4),
 ('electronics','深圳',1,1),('electronics','上海',2,3),('electronics','北京',2,4) ON CONFLICT DO NOTHING;
ALTER TABLE store_visit ADD COLUMN IF NOT EXISTS picking_at timestamptz;
CREATE TABLE IF NOT EXISTS care_attachment (
    case_id uuid REFERENCES case_view, digest text, label text NOT NULL, mime text NOT NULL, content bytea NOT NULL,
    submitted_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(case_id,digest)
);

ALTER TABLE store_visit ADD COLUMN IF NOT EXISTS stock_reserved boolean NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS care_payment_watch(
    operation_id uuid PRIMARY KEY REFERENCES refund_operation,case_id uuid REFERENCES case_view,conversation_id uuid REFERENCES conversation,
    due_at timestamptz NOT NULL,checked_at timestamptz,result text
);

CREATE TABLE IF NOT EXISTS order_freight_terms (
    merchant text,buyer text,order_ref text,parcel text,paid_freight integer NOT NULL CHECK(paid_freight>0),
    promised_at timestamp NOT NULL,clause text NOT NULL,PRIMARY KEY(merchant,buyer,order_ref,parcel)
);
INSERT INTO order_freight_terms VALUES('apparel','buyer-a','A-1001','P-101',600,'2026-11-30 20:00','DL-1')
ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS freight_payment (
    id uuid PRIMARY KEY,case_id uuid NOT NULL REFERENCES case_view,merchant text,buyer text,order_ref text,parcel text,
    amount integer NOT NULL CHECK(amount>0),requested_at timestamptz NOT NULL DEFAULT now(),paid_at timestamptz,
    UNIQUE(merchant,buyer,order_ref,parcel),FOREIGN KEY(merchant,buyer,order_ref,parcel) REFERENCES order_freight_terms
);

CREATE TABLE IF NOT EXISTS care_home_snooze (
    merchant text,buyer text,card text,until_at timestamptz NOT NULL,PRIMARY KEY(merchant,buyer,card)
);

CREATE TABLE IF NOT EXISTS buyer_guide_memory (
    merchant text NOT NULL, buyer text NOT NULL, target text NOT NULL,
    history boolean[] NOT NULL DEFAULT '{}', PRIMARY KEY (merchant,buyer)
);

ALTER TABLE store_visit ADD COLUMN IF NOT EXISTS shopping_brief jsonb;

ALTER TABLE display_solution_plan ADD COLUMN IF NOT EXISTS quoted jsonb;
ALTER TABLE care_attachment ADD COLUMN IF NOT EXISTS order_line text;
ALTER TABLE parcel_journey ADD COLUMN IF NOT EXISTS departed_at timestamp;
