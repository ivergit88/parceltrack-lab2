SELECT w.id, w.name, COUNT(*) AS event_count, COUNT(DISTINCT e.parcel_id) AS parcel_count
FROM warehouses AS w
JOIN tracking_events AS e ON e.warehouse_id = w.id
GROUP BY w.id, w.name
ORDER BY w.id;
