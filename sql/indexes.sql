CREATE INDEX events_parcel_recent_idx ON tracking_events (parcel_id, event_time DESC, id DESC);
CREATE INDEX events_warehouse_parcel_idx ON tracking_events (warehouse_id, parcel_id);
