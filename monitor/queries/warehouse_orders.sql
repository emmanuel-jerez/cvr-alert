-- Prior-day history reads the materialized Eye Gel view (6-hour refresh).
-- Definition: eg_orders_view.sql; retain the replay's bounded Sep 21 controlled-test exclusion.
-- Filters live in the inner subquery: at the outer level `ot` is the aggregate alias and HogQL rejects it in WHERE.
  eg_orders AS (
    SELECT
      oid,
      any(channel) AS channel,
      min(ot) AS ot
    FROM (
      SELECT oid, ot, channel
      FROM eg_orders_warehouse
      WHERE ot >= toDateTime('{order_start}')
        AND ot < toDateTime('{end}')
        -- Explicit documented controlled test; no order identifiers exported or stored.
        AND oid NOT IN (
          SELECT toString(properties.order_id) FROM events
          WHERE event = 'purchase'
            AND timestamp >= toDateTime('2026-09-21 22:06:00')
            AND timestamp < toDateTime('2026-09-21 22:08:00')
            AND toString(properties.implementation_revision) = 'beauty-co-posthog-2026-09-21-r2'
            AND abs(toFloat(properties.revenue) - 32.16) < 0.001
        )
    )
    GROUP BY oid
  ),
