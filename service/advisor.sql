CREATE TABLE IF NOT EXISTS portal_login (
    token text PRIMARY KEY, account text NOT NULL, side text NOT NULL, merchant text NOT NULL,
    principal text NOT NULL, desk_token text, expires_at timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS buyer_memory (
    merchant text, buyer text, field text, value text NOT NULL, source uuid REFERENCES conversation,
    seq integer NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(merchant,buyer,field)
);
CREATE TABLE IF NOT EXISTS service_followup (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, merchant text NOT NULL,buyer text NOT NULL,
    order_ref text NOT NULL, parcel text NOT NULL, kind text NOT NULL, detail text NOT NULL,
    status text NOT NULL DEFAULT '待处理',reply text,created_at timestamptz NOT NULL DEFAULT now(),
    conversation_id uuid REFERENCES conversation, UNIQUE(merchant,buyer,order_ref,parcel,kind)
);
CREATE TABLE IF NOT EXISTS exchange_request (
    id uuid PRIMARY KEY, merchant text NOT NULL,buyer text NOT NULL,order_ref text NOT NULL,line text NOT NULL,
    target text NOT NULL,case_id uuid NOT NULL REFERENCES case_view, status text NOT NULL DEFAULT '待寄回',
    created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(merchant,buyer,order_ref,line)
);
CREATE TABLE IF NOT EXISTS parcel_journey (
    merchant text NOT NULL, package text NOT NULL, step integer NOT NULL, city text NOT NULL,
    lon real NOT NULL,lat real NOT NULL, phase text NOT NULL, sla_hours real NOT NULL,
    observed_at timestamp, reason text, PRIMARY KEY(merchant,package,step)
);
-- Carrier fixtures: checkpoint times are business time at the named station.
INSERT INTO parcel_journey VALUES
 ('apparel','P-101',0,'杭州仓',120.16,30.27,'仓库揽收',0,'2026-11-29 13:00',NULL),
 ('apparel','P-101',1,'嘉兴',120.75,30.75,'中转分拣',8,'2026-11-29 17:30',NULL),
 ('apparel','P-101',2,'上海',121.47,31.23,'到达转运中心',10,'2026-11-30 08:12','夜间干线因大雾限速'),
 ('apparel','P-101',3,'浦东配送站',121.55,31.22,'到站派送',6,NULL,NULL),
 ('apparel','P-101',4,'收件点',121.6,31.20,'签收',4,NULL,NULL),
 ('electronics','E-101',0,'东莞仓',113.75,23.02,'仓库揽收',0,'2026-11-29 14:30',NULL),
 ('electronics','E-101',1,'深圳',114.06,22.55,'到达转运中心',12,'2026-11-30 08:30',NULL),
 ('electronics','E-101',2,'南山站',113.93,22.53,'到站派送',8,NULL,NULL),
 ('electronics','E-101',3,'收件点',113.91,22.51,'签收',4,NULL,NULL)
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS exchange_variant (
    merchant text, product text, variant text, attributes jsonb NOT NULL,
    price_cents integer NOT NULL CHECK(price_cents>=0), available integer NOT NULL CHECK(available>=0),
    PRIMARY KEY(merchant,variant)
);
ALTER TABLE exchange_request ADD COLUMN IF NOT EXISTS price_difference_cents integer NOT NULL DEFAULT 0;
ALTER TABLE exchange_request ADD COLUMN IF NOT EXISTS payment_summary text;
ALTER TABLE exchange_request ADD COLUMN IF NOT EXISTS unit_no integer NOT NULL DEFAULT 1;
ALTER TABLE exchange_request ADD COLUMN IF NOT EXISTS return_ref text;
ALTER TABLE exchange_request ADD COLUMN IF NOT EXISTS replacement_ref text;
INSERT INTO parcel VALUES ('apparel','P-5010','已签收 · 本人签收',to_char(localtimestamp-interval '2 days','YYYY-MM-DD HH24:MI')) ON CONFLICT DO NOTHING;
INSERT INTO order_line(merchant,buyer,order_ref,line,label,color,placed_at,variant,package)
 VALUES ('apparel','buyer-a','A-5010','1','常规款针织上衣','白色',localtimestamp-interval '4 days','regular-M','P-5010') ON CONFLICT DO NOTHING;
INSERT INTO refund_line_terms(merchant,buyer,order_ref,line,purchased_quantity,unit_cents,currency,fulfillment,payment_summary)
 VALUES ('apparel','buyer-a','A-5010','1',1,ARRAY[8900],'CNY','delivered','微信支付') ON CONFLICT DO NOTHING;

-- Historical carrier examples use the same checkpoint contract as newly dispatched parcels.
INSERT INTO parcel_journey VALUES
 ('apparel','P-201',0,'杭州分拨中心',120.16,30.27,'已揽收',0,'2026-11-29 19:20',NULL),
 ('apparel','P-201',1,'杭州城西站',120.07,30.29,'到站派送',12,'2026-11-30 09:40',NULL),
 ('apparel','P-201',2,'收件点',120.05,30.30,'签收',6,NULL,NULL),
 ('apparel','P-301',0,'苏州站',120.58,31.30,'已揽收',0,'2026-11-30 07:10',NULL),
 ('apparel','P-301',1,'无锡转运站',120.30,31.57,'中转分拣',12,NULL,NULL),
 ('apparel','P-301',2,'收件点',120.27,31.59,'签收',8,NULL,NULL)
 ON CONFLICT DO NOTHING;
INSERT INTO parcel_journey(merchant,package,step,city,lon,lat,phase,sla_hours,observed_at)
 SELECT p.merchant,p.package,g.step,g.city,g.lon,g.lat,g.phase,g.sla,
 CASE WHEN p.package='P-202' AND g.step=0 THEN timestamp '2026-11-29 15:35'
      WHEN p.package='P-206' AND g.step=0 THEN timestamp '2026-11-28 15:20'
      WHEN p.package='P-206' AND g.step=1 THEN timestamp '2026-11-28 18:20'
      ELSE p.scanned_at::timestamp-g.before_delivery END
 FROM parcel p CROSS JOIN (VALUES
 (0,'店铺发货仓',120.16,30.27,'仓库揽收',0,interval '3 hours 50 minutes'),
 (1,'华东转运中心',120.22,30.32,'中转分拣',8,interval '2 hours'),
 (2,'收件点',120.27,30.34,'已签收',8,interval '0 hours')) AS g(step,city,lon,lat,phase,sla,before_delivery)
 WHERE p.merchant='apparel' AND p.package IN ('P-202','P-204','P-205','P-206','P-5010')
 ON CONFLICT DO NOTHING;

ALTER TABLE buyer_memory ADD COLUMN IF NOT EXISTS observations integer NOT NULL DEFAULT 1;
