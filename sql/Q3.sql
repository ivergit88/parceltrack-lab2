SELECT id, warehouse_id, event_type, event_time
FROM tracking_events
WHERE parcel_id = ?
ORDER BY event_time DESC, id DESC
LIMIT 10;
