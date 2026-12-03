-- Sale-time terms live beside the legacy order lines. Missing terms mean
-- the historical line can be looked up, but cannot receive an automatic quote.
ALTER TABLE order_line ALTER COLUMN package DROP NOT NULL;
CREATE TABLE IF NOT EXISTS refund_line_terms (
    merchant text, buyer text, order_ref text, line text,
    purchased_quantity integer NOT NULL CHECK (purchased_quantity > 0),
    unit_cents integer[] NOT NULL,
    currency text NOT NULL CHECK (currency = 'CNY'),
    fulfillment text NOT NULL CHECK (fulfillment IN ('unshipped','shipped','delivered')),
    payment_summary text NOT NULL,
    version integer NOT NULL DEFAULT 1,
    PRIMARY KEY (merchant,buyer,order_ref,line),
    FOREIGN KEY (merchant,buyer,order_ref,line) REFERENCES order_line,
    CHECK (cardinality(unit_cents) = purchased_quantity AND array_lower(unit_cents,1)=1
           AND array_ndims(unit_cents)=1 AND 0 <= ALL(unit_cents) AND array_position(unit_cents,NULL) IS NULL)
);
CREATE OR REPLACE FUNCTION bump_refund_terms_version() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.unit_cents, NEW.purchased_quantity) IS DISTINCT FROM (OLD.unit_cents, OLD.purchased_quantity)
        AND EXISTS (SELECT 1 FROM refund_unit_claim c
                    WHERE (c.merchant,c.buyer,c.order_ref,c.line)=(OLD.merchant,OLD.buyer,OLD.order_ref,OLD.line)
                      AND NEW.unit_cents[c.unit_no] IS DISTINCT FROM c.amount_cents) THEN
        RAISE EXCEPTION 'A claimed refund unit must retain its original paid allocation'
            USING ERRCODE='23514';
    END IF;
    NEW.version := OLD.version + 1;
    RETURN NEW;
END $$;
CREATE OR REPLACE TRIGGER refund_terms_updated BEFORE UPDATE ON refund_line_terms
FOR EACH ROW EXECUTE FUNCTION bump_refund_terms_version();
CREATE OR REPLACE FUNCTION bump_refund_product_version() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE refund_line_terms SET version=version+1
    WHERE (merchant,buyer,order_ref,line)=(NEW.merchant,NEW.buyer,NEW.order_ref,NEW.line);
    RETURN NEW;
END $$;
CREATE OR REPLACE TRIGGER refund_product_updated AFTER UPDATE OF label,color,variant ON order_line
FOR EACH ROW WHEN ((OLD.label,OLD.color,OLD.variant) IS DISTINCT FROM (NEW.label,NEW.color,NEW.variant))
EXECUTE FUNCTION bump_refund_product_version();

CREATE TABLE IF NOT EXISTS refund_preview (
    id uuid PRIMARY KEY, conversation_id uuid NOT NULL REFERENCES conversation,
    case_id uuid NOT NULL REFERENCES case_view, case_version integer NOT NULL,
    merchant text NOT NULL, buyer text NOT NULL, revision integer NOT NULL,
    frozen jsonb NOT NULL, status text NOT NULL DEFAULT 'pending'
      CHECK (status IN ('pending','superseded','canceled','confirmed')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL DEFAULT (clock_timestamp()+interval '15 minutes'),
    decided_at timestamptz,
    UNIQUE (case_id,revision)
);
CREATE UNIQUE INDEX IF NOT EXISTS refund_preview_pending ON refund_preview(case_id) WHERE status='pending';
CREATE TABLE IF NOT EXISTS refund_operation (
    id uuid PRIMARY KEY, preview_id uuid NOT NULL UNIQUE REFERENCES refund_preview,
    merchant text NOT NULL, buyer text NOT NULL, order_ref text NOT NULL, line text NOT NULL,
    quantity integer NOT NULL CHECK (quantity > 0), amount_cents integer NOT NULL CHECK (amount_cents >= 0),
    frozen jsonb NOT NULL, status text NOT NULL DEFAULT 'queued',
    after_sale_status text NOT NULL DEFAULT 'not_opened', funds_status text NOT NULL DEFAULT 'not_started',
    upstream_ref text, created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (merchant,buyer,order_ref,line) REFERENCES refund_line_terms,
    UNIQUE (merchant,buyer,upstream_ref)
);
-- A claim occupies a specific purchased unit, even after completion. Its
-- original allocation becomes available again only on authoritative refusal.
CREATE TABLE IF NOT EXISTS refund_unit_claim (
    merchant text, buyer text, order_ref text, line text, unit_no integer CHECK (unit_no > 0),
    amount_cents integer NOT NULL CHECK (amount_cents >= 0),
    operation_id uuid REFERENCES refund_operation, historical_receipt text,
    CHECK (num_nonnulls(operation_id,historical_receipt)=1),
    PRIMARY KEY (merchant,buyer,order_ref,line,unit_no),
    FOREIGN KEY (merchant,buyer,order_ref,line) REFERENCES refund_line_terms
);
CREATE INDEX IF NOT EXISTS refund_claim_operation ON refund_unit_claim(operation_id);

INSERT INTO parcel(merchant,package,status,scanned_at) VALUES
 ('apparel','P-204','已签收 · 本人签收','2026-11-28 10:30'),
 ('apparel','P-205','已签收 · 本人签收','2026-11-28 14:10')
 ON CONFLICT DO NOTHING;
INSERT INTO order_line(merchant,buyer,order_ref,line,label,color,placed_at,variant,package) VALUES
 ('apparel','buyer-a','A-2001','1','蓝色圆领上衣','蓝色','2026-11-26 10:00','9612497925',NULL),
 ('apparel','buyer-a','A-2002','1','紫色圆领上衣','紫色','2026-11-26 11:00','8124970213','P-204'),
 ('apparel','buyer-a','A-2003','1','蓝色 V 领上衣','蓝色','2026-11-26 12:00','8349118980','P-205')
 ON CONFLICT DO NOTHING;
INSERT INTO refund_line_terms(merchant,buyer,order_ref,line,purchased_quantity,unit_cents,currency,fulfillment,payment_summary) VALUES
 ('apparel','buyer-a','A-2001','1',2,ARRAY[8900,8900],'CNY','unshipped','微信支付'),
 ('apparel','buyer-a','A-2002','1',2,ARRAY[8900,8901],'CNY','delivered','银行卡尾号 6812'),
 ('apparel','buyer-a','A-2003','1',2,ARRAY[8900,8899],'CNY','delivered','支付宝'),
 ('apparel','buyer-a','A-1001','1',1,ARRAY[8900],'CNY','shipped','微信支付'),
 ('apparel','buyer-a','A-1002','1',1,ARRAY[7800],'CNY','delivered','微信支付'),
 ('apparel','buyer-a','A-1002','2',2,ARRAY[8900,8900],'CNY','shipped','微信支付'),
 ('apparel','buyer-b','A-1003','1',1,ARRAY[8900],'CNY','shipped','支付宝'),
 ('electronics','buyer-a','E-1001','1',1,ARRAY[11900],'CNY','shipped','微信支付')
 ON CONFLICT DO NOTHING;
INSERT INTO refund_unit_claim(merchant,buyer,order_ref,line,unit_no,amount_cents,historical_receipt)
 VALUES ('apparel','buyer-a','A-2003','1',1,8900,'历史退款回执 H-2003-1') ON CONFLICT DO NOTHING;
