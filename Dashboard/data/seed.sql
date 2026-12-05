CREATE TABLE IF NOT EXISTS employees (
  employee_id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  role TEXT NOT NULL,
  organisation TEXT NOT NULL,
  warehouse_id TEXT NOT NULL,
  active_from TEXT NOT NULL,
  active_to TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS price_list (
  warehouse_id TEXT NOT NULL,
  sku TEXT NOT NULL,
  unit_price INTEGER NOT NULL,
  effective_from TEXT NOT NULL,
  PRIMARY KEY (warehouse_id, sku)
);

INSERT INTO employees VALUES (1, 'Ravi Kumar', 'supervisor', 'Godavari Freight Chennai', 'WH-CHN-01', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (2, 'Meena Iyer', 'dock_clerk', 'Godavari Freight Chennai', 'WH-CHN-01', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (3, 'Arun Sharma', 'customer_contact', 'Sri Balaji Traders', 'WH-CHN-01', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (4, 'Farhan Ali', 'customer_contact', 'Kaveri Foods', 'WH-CHN-01', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (5, 'Divya Selvam', 'customer_contact', 'Vel Hardware', 'WH-CHN-01', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (6, 'Lakshmi Narayanan', 'customer_contact', 'Annai Retail', 'WH-CHN-01', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (7, 'Suresh Babu', 'carrier_driver', 'BlueDart', 'WH-CHN-01', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (8, 'Imran Khan', 'carrier_driver', 'Gati Logistics', 'WH-CHN-01', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (9, 'Karthik Raja', 'carrier_driver', 'VRL Cargo', 'WH-CHN-01', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (10, 'Priya Natarajan', 'supervisor', 'Godavari Freight Madurai', 'WH-MDU-02', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (11, 'Ganesh Murugan', 'dock_clerk', 'Godavari Freight Madurai', 'WH-MDU-02', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (12, 'Mohan Das', 'customer_contact', 'Meenakshi Traders', 'WH-MDU-02', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (13, 'Shalini Rao', 'customer_contact', 'Golden Grains', 'WH-MDU-02', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (14, 'Rahul Verma', 'customer_contact', 'Tirupati Stores', 'WH-MDU-02', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (15, 'Nisha Jacob', 'customer_contact', 'Blue Lotus Foods', 'WH-MDU-02', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (16, 'Vijay Kumar', 'carrier_driver', 'Safexpress', 'WH-MDU-02', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (17, 'Anand Pillai', 'carrier_driver', 'DTDC', 'WH-MDU-02', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (18, 'Sanjay Nair', 'carrier_driver', 'Professional Couriers', 'WH-MDU-02', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (19, 'Deepa Ramasamy', 'supervisor', 'Godavari Freight Coimbatore', 'WH-CBE-03', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (20, 'Sathish Kannan', 'dock_clerk', 'Godavari Freight Coimbatore', 'WH-CBE-03', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (21, 'Prakash Gowda', 'customer_contact', 'Kovai Textiles', 'WH-CBE-03', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (22, 'Meera Joseph', 'customer_contact', 'Nilgiris Mart', 'WH-CBE-03', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (23, 'Hari Prasad', 'customer_contact', 'Sree Ganesh Mills', 'WH-CBE-03', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (24, 'Latha Bhat', 'customer_contact', 'Coconut Valley', 'WH-CBE-03', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (25, 'Ajay Menon', 'carrier_driver', 'Blue Star Transport', 'WH-CBE-03', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (26, 'Naveen Raj', 'carrier_driver', 'Shree Maruti Cargo', 'WH-CBE-03', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (27, 'Ramesh Thakur', 'carrier_driver', 'Sri Kumaran Lines', 'WH-CBE-03', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (28, 'Kavitha Selvan', 'supervisor', 'Godavari Freight Trichy', 'WH-TRY-04', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (29, 'Arjun Pandian', 'dock_clerk', 'Godavari Freight Trichy', 'WH-TRY-04', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (30, 'Sundar Babu', 'customer_contact', 'Cauvery Agro', 'WH-TRY-04', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (31, 'Revathi Shankar', 'customer_contact', 'Rockfort Supplies', 'WH-TRY-04', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (32, 'Imtiaz Ahmed', 'customer_contact', 'Gold Leaf Traders', 'WH-TRY-04', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (33, 'Pooja Menon', 'customer_contact', 'Srirangam Foods', 'WH-TRY-04', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (34, 'Dinesh Rao', 'carrier_driver', 'Sri Murugan Logistics', 'WH-TRY-04', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (35, 'Kumaran Velu', 'carrier_driver', 'TCI Express', 'WH-TRY-04', '2026-12-03T21:00:00', '2026-12-04T09:00:00');
INSERT INTO employees VALUES (36, 'Stephen Dsouza', 'carrier_driver', 'TCI Freight', 'WH-TRY-04', '2026-12-03T21:00:00', '2026-12-04T09:00:00');

INSERT INTO price_list VALUES ('WH-CHN-01', 'SKU-RICE-25KG', 1490, '2026-12-03T21:00:00');
INSERT INTO price_list VALUES ('WH-CHN-01', 'SKU-OIL-5L', 750, '2026-12-03T21:00:00');
INSERT INTO price_list VALUES ('WH-CHN-01', 'SKU-SUGAR-50KG', 2100, '2026-12-03T21:00:00');
INSERT INTO price_list VALUES ('WH-CHN-01', 'SKU-DAL-10KG', 960, '2026-12-03T21:00:00');
INSERT INTO price_list VALUES ('WH-MDU-02', 'SKU-RICE-25KG', 1490, '2026-12-03T21:00:00');
INSERT INTO price_list VALUES ('WH-MDU-02', 'SKU-OIL-5L', 750, '2026-12-03T21:00:00');
INSERT INTO price_list VALUES ('WH-MDU-02', 'SKU-SUGAR-50KG', 2140, '2026-12-03T21:00:00');
INSERT INTO price_list VALUES ('WH-MDU-02', 'SKU-DAL-10KG', 980, '2026-12-03T21:00:00');
INSERT INTO price_list VALUES ('WH-CBE-03', 'SKU-RICE-25KG', 1450, '2026-12-03T21:00:00');
INSERT INTO price_list VALUES ('WH-CBE-03', 'SKU-OIL-5L', 800, '2026-12-03T21:00:00');
INSERT INTO price_list VALUES ('WH-CBE-03', 'SKU-SUGAR-50KG', 2070, '2026-12-03T21:00:00');
INSERT INTO price_list VALUES ('WH-CBE-03', 'SKU-DAL-10KG', 980, '2026-12-03T21:00:00');
INSERT INTO price_list VALUES ('WH-TRY-04', 'SKU-RICE-25KG', 1490, '2026-12-03T21:00:00');
INSERT INTO price_list VALUES ('WH-TRY-04', 'SKU-OIL-5L', 780, '2026-12-03T21:00:00');
INSERT INTO price_list VALUES ('WH-TRY-04', 'SKU-SUGAR-50KG', 2140, '2026-12-03T21:00:00');
INSERT INTO price_list VALUES ('WH-TRY-04', 'SKU-DAL-10KG', 960, '2026-12-03T21:00:00');
