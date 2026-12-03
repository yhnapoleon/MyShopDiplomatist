-- Carrier observations retain their source and time independently of dialogue turns.
CREATE TABLE IF NOT EXISTS shipment_component (
    merchant text NOT NULL, buyer text NOT NULL, order_ref text NOT NULL, line text NOT NULL,
    package text NOT NULL, quantity integer CHECK (quantity > 0),
    PRIMARY KEY (merchant,buyer,order_ref,line,package),
    FOREIGN KEY (merchant,buyer,order_ref,line) REFERENCES order_line ON DELETE CASCADE,
    FOREIGN KEY (merchant,package) REFERENCES parcel
);
CREATE TABLE IF NOT EXISTS shipment_scan (
    merchant text NOT NULL, package text NOT NULL, scanned_at text NOT NULL,
    status text NOT NULL, source text NOT NULL,
    PRIMARY KEY (merchant,package,scanned_at,status),
    FOREIGN KEY (merchant,package) REFERENCES parcel ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS shipment_delivery_time (
    merchant text NOT NULL, package text NOT NULL, kind text NOT NULL CHECK (kind IN ('estimated','promised')),
    arrival_at timestamp NOT NULL, reported_at timestamp NOT NULL, source text NOT NULL,
    PRIMARY KEY (merchant,package,kind), FOREIGN KEY (merchant,package) REFERENCES parcel ON DELETE CASCADE
);
CREATE OR REPLACE FUNCTION record_carrier_scan() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO shipment_scan VALUES (NEW.merchant,NEW.package,NEW.scanned_at,NEW.status,'模拟承运商轨迹')
    ON CONFLICT DO NOTHING;
    RETURN NEW;
END $$;
CREATE OR REPLACE TRIGGER carrier_scan_history AFTER INSERT OR UPDATE OF status, scanned_at ON parcel
    FOR EACH ROW EXECUTE FUNCTION record_carrier_scan();

-- The original links prove which parcel was associated, but unknown old orders
-- have no trusted quantity. Split fulfilments write their component counts explicitly.
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM dialogue_migration WHERE name='gateway-shipments-v1') THEN
        INSERT INTO parcel VALUES ('apparel','P-206','已签收 · 收件点','2026-11-29 15:30')
            ON CONFLICT DO NOTHING;
        INSERT INTO shipment_component
            SELECT l.merchant,l.buyer,l.order_ref,l.line,l.package,
                   CASE WHEN (l.merchant,l.buyer,l.order_ref,l.line)=('apparel','buyer-a','A-2002','1') THEN 1
                        ELSE t.purchased_quantity END
              FROM order_line l LEFT JOIN refund_line_terms t USING(merchant,buyer,order_ref,line)
             WHERE l.package IS NOT NULL ON CONFLICT DO NOTHING;
        INSERT INTO shipment_component VALUES ('apparel','buyer-a','A-2002','1','P-206',1)
            ON CONFLICT DO NOTHING;
        INSERT INTO shipment_scan SELECT merchant,package,scanned_at,status,'模拟承运商轨迹' FROM parcel
            ON CONFLICT DO NOTHING;
        INSERT INTO shipment_scan VALUES
            ('apparel','P-201','2026-11-29 19:20','已揽收 · 杭州分拨中心','模拟承运商轨迹'),
            ('apparel','P-206','2026-11-28 18:20','运输中 · 华东转运中心','模拟承运商轨迹')
            ON CONFLICT DO NOTHING;
        INSERT INTO shipment_delivery_time VALUES
            ('apparel','P-201','estimated','2026-11-30 18:00','2026-11-30 09:40','模拟承运商预估'),
            ('apparel','P-206','promised','2026-11-29 20:00','2026-11-26 10:00','模拟商户订单承诺')
            ON CONFLICT DO NOTHING;
        INSERT INTO dialogue_migration VALUES ('gateway-shipments-v1');
    END IF;
END $$;

-- Keep legacy callers which assign a first parcel through order_line.package
-- working alongside new callers that store split packages explicitly.
CREATE OR REPLACE FUNCTION sync_legacy_parcel_link() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    assigned integer;
BEGIN
    IF TG_OP='UPDATE' THEN
        IF OLD.package IS NOT DISTINCT FROM NEW.package THEN RETURN NEW; END IF;
        DELETE FROM shipment_component
            WHERE (merchant,buyer,order_ref,line,package)=(OLD.merchant,OLD.buyer,OLD.order_ref,OLD.line,OLD.package)
            RETURNING quantity INTO assigned;
    END IF;
    IF NEW.package IS NULL THEN RETURN NEW; END IF;
    IF assigned IS NULL AND NOT EXISTS (SELECT FROM shipment_component
            WHERE (merchant,buyer,order_ref,line)=(NEW.merchant,NEW.buyer,NEW.order_ref,NEW.line)) THEN
        SELECT purchased_quantity INTO assigned FROM refund_line_terms
            WHERE (merchant,buyer,order_ref,line)=(NEW.merchant,NEW.buyer,NEW.order_ref,NEW.line);
    END IF;
    INSERT INTO shipment_component VALUES (NEW.merchant,NEW.buyer,NEW.order_ref,NEW.line,NEW.package,assigned)
        ON CONFLICT (merchant,buyer,order_ref,line,package)
        DO UPDATE SET quantity=shipment_component.quantity+EXCLUDED.quantity;
    RETURN NEW;
END $$;
CREATE OR REPLACE TRIGGER legacy_parcel_link AFTER INSERT OR UPDATE OF package ON order_line
    FOR EACH ROW EXECUTE FUNCTION sync_legacy_parcel_link();

CREATE TABLE IF NOT EXISTS merchant_tool_permission (
    merchant text NOT NULL, tool text NOT NULL, enabled boolean NOT NULL DEFAULT true,
    PRIMARY KEY (merchant,tool)
);
INSERT INTO merchant_tool_permission (merchant,tool)
    SELECT m,t FROM unnest(ARRAY['apparel','electronics']) m,
                    unnest(ARRAY['list_my_orders','get_order','get_shipment','get_refund_options','preview_refund','get_after_sale','search_knowledge']) t
    ON CONFLICT DO NOTHING;

-- Purchase-time campaign attribution belongs to the order, not to the knowledge index.
CREATE TABLE IF NOT EXISTS order_campaign (
    merchant text, buyer text, order_ref text, line text, activity text NOT NULL, region text,
    PRIMARY KEY (merchant,buyer,order_ref,line),
    FOREIGN KEY (merchant,buyer,order_ref,line) REFERENCES order_line
);
INSERT INTO order_campaign VALUES ('apparel','buyer-a','A-1001','1','winter-cup','浙江')
    ON CONFLICT DO NOTHING;

-- Calls can predate the commit of a turn or case, so their trace cannot take
-- a foreign-key lock on an in-flight conversation or be rolled back with it.
CREATE TABLE IF NOT EXISTS gateway_call (
    call_id uuid PRIMARY KEY, conversation_id uuid NOT NULL, case_id uuid, turn_id uuid,
    merchant text NOT NULL, buyer text NOT NULL, role text NOT NULL, owner text, case_version integer,
    channel text NOT NULL, tool text NOT NULL, tool_version integer, proposed jsonb NOT NULL,
    proposed_at timestamptz NOT NULL DEFAULT clock_timestamp(), dispatched_at timestamptz,
    sent jsonb, outcome text NOT NULL DEFAULT 'proposed', reason text, result jsonb, finished_at timestamptz
);
CREATE INDEX IF NOT EXISTS gateway_call_turn ON gateway_call(turn_id);
