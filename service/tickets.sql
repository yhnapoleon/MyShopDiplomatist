CREATE SEQUENCE IF NOT EXISTS ticket_number;
CREATE TABLE IF NOT EXISTS service_ticket (
    case_id uuid PRIMARY KEY REFERENCES case_view,
    ref text NOT NULL UNIQUE DEFAULT ('TK-' || nextval('ticket_number')),
    queue text NOT NULL, reason text NOT NULL, evidence jsonb NOT NULL,
    created_at timestamptz, queued_at timestamptz, claimed_at timestamptz,
    result text, assigned_to text, escalation_ref text UNIQUE, escalated_at timestamptz
);
CREATE TABLE IF NOT EXISTS ticket_event (
    case_id uuid NOT NULL REFERENCES service_ticket, version integer NOT NULL,
    action text NOT NULL, actor text NOT NULL, happened_at timestamptz NOT NULL DEFAULT now(),
    detail text NOT NULL, PRIMARY KEY(case_id,version,action)
);
CREATE TABLE IF NOT EXISTS desk_hours (
    merchant text PRIMARY KEY, opens time NOT NULL, closes time NOT NULL
);
CREATE TABLE IF NOT EXISTS complaint_replacement (
    case_id uuid PRIMARY KEY REFERENCES service_ticket,
    merchant text NOT NULL, buyer text NOT NULL, order_ref text NOT NULL, line text NOT NULL,
    original_package text NOT NULL, package text, step integer NOT NULL DEFAULT 0,
    delivered boolean NOT NULL DEFAULT false,
    FOREIGN KEY(merchant,buyer,order_ref,line) REFERENCES order_line,
    FOREIGN KEY(merchant,package) REFERENCES parcel, UNIQUE(merchant,package)
);
ALTER TABLE complaint_replacement ADD COLUMN IF NOT EXISTS next_scan_at timestamptz;
CREATE OR REPLACE VIEW tracked_order_parcel AS
    SELECT merchant,buyer,order_ref,line,package,quantity,NULL::text AS replacement_ticket FROM shipment_component
    UNION ALL
    SELECT r.merchant,r.buyer,r.order_ref,r.line,r.package,1,t.ref
    FROM complaint_replacement r JOIN service_ticket t USING(case_id) WHERE r.package IS NOT NULL;
INSERT INTO desk_hours VALUES ('apparel','09:00','18:00'),('electronics','10:00','19:00')
ON CONFLICT DO NOTHING;

-- Existing owners and their public conversations remain authoritative. Historical times may be unknown.
INSERT INTO service_ticket(case_id,queue,reason,evidence)
SELECT v.id,'服务','历史接管',jsonb_strip_nulls(jsonb_build_object(
    'handoff',v.state->'handoff','operation_id',v.state->'operation_id','shipment',v.state->'shipment'))
FROM case_view v WHERE v.owner <> 'bot' AND NOT EXISTS
    (SELECT 1 FROM service_ticket t WHERE t.case_id=v.id)
ON CONFLICT DO NOTHING;

INSERT INTO merchant_tool_permission(merchant,tool,enabled)
SELECT merchant,'get_ticket',true FROM desk_hours ON CONFLICT DO NOTHING;

-- Separate fixture for the white and blue parcel complaint; keep buyer A's baseline untouched.
INSERT INTO parcel VALUES
 ('apparel','P-401','已签收 · 驿站','2026-11-29 17:20'),
 ('apparel','P-402','运输中 · 华东转运中心','2026-11-30 08:30') ON CONFLICT DO NOTHING;
INSERT INTO order_line VALUES
 ('apparel','buyer-b','A-4001','1','白色圆领上衣','白色','2026-11-27 13:10','8124970213','P-401'),
 ('apparel','buyer-b','A-4001','2','蓝色圆领上衣','蓝色','2026-11-27 13:10','9612497925','P-402') ON CONFLICT DO NOTHING;
INSERT INTO shipment_component VALUES
 ('apparel','buyer-b','A-4001','1','P-401',1),('apparel','buyer-b','A-4001','2','P-402',1)
ON CONFLICT DO NOTHING;
