-- Simulation clock 2026-11-30. Product and variant identifiers from tau2 retail a2c0247.
-- Merchant assignments, orders, fit tables, parcel scans and ticket are local fixtures.
INSERT INTO size_row VALUES
 ('apparel','常规','M',58,'常规款尺码表 v1 · M 行'),('apparel','常规','L',60,'常规款尺码表 v1 · L 行'),
 ('apparel','联名','M',60,'联名款尺码表 v2 · M 行'),('apparel','联名','L',63,'联名款尺码表 v2 · L 行')
 ON CONFLICT DO NOTHING;
INSERT INTO parcel VALUES
 ('apparel','P-101','运输中 · 上海转运中心','2026-11-30 08:12'),
 ('apparel','P-201','派送中 · 杭州城西站','2026-11-30 09:40'),
 ('apparel','P-202','已签收 · 驿站','2026-11-29 18:10'),
 ('apparel','P-301','已揽收 · 苏州站','2026-11-30 07:10'),
 ('electronics','E-101','运输中 · 深圳转运中心','2026-11-30 08:30')
 ON CONFLICT DO NOTHING;
INSERT INTO order_line VALUES
 ('apparel','buyer-a','A-1001','1','蓝色圆领 T 恤','蓝色','2026-11-29 10:00','9612497925','P-101'),
 ('apparel','buyer-a','A-1002','1','紫色圆领 T 恤','紫色','2026-11-29 15:20','8124970213','P-202'),
 ('apparel','buyer-a','A-1002','2','蓝色 V 领 T 恤','蓝色','2026-11-29 15:20','8349118980','P-201'),
 ('apparel','buyer-b','A-1003','1','蓝色圆领 T 恤','蓝色','2026-11-29 12:00','9612497925','P-301'),
 ('electronics','buyer-a','E-1001','1','便携充电宝','黑色','2026-11-29 09:20','6942297802','E-101')
 ON CONFLICT DO NOTHING;
INSERT INTO demo_ticket VALUES ('apparel','buyer-a','T-01','买家称包裹签收后未收到，待店员核实','排队中')
 ON CONFLICT DO NOTHING;
