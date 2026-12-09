CREATE TABLE customers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE warehouses (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    city TEXT NOT NULL
);

CREATE TABLE parcels (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    status TEXT NOT NULL CHECK (status IN ('delivered', 'in_transit', 'created')),
    weight_g INTEGER NOT NULL CHECK (weight_g > 0)
);

CREATE TABLE tracking_events (
    id INTEGER PRIMARY KEY,
    parcel_id INTEGER NOT NULL REFERENCES parcels(id),
    warehouse_id INTEGER NOT NULL REFERENCES warehouses(id),
    event_type TEXT NOT NULL,
    event_time TIMESTAMP(0) WITHOUT TIME ZONE NOT NULL
);
