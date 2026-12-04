-- eg_orders_warehouse: self-contained saved query of qualifying Eye Gel warehouse orders.
-- Classification and qualification must stay identical to replay/queries.sql.
-- Materialize in PostHog with sync_frequency 6hour; the runtime CTE excludes the controlled test.
SELECT oid, ot, channel
FROM (
      SELECT
        toString(legacy_resource_id) AS oid,
        parseDateTimeBestEffort(created_at) AS ot,
        JSONExtractString(assumeNotNull(toString(app)), 'id') AS app_id,
        multiIf(
          (source_name = 'channel:9601076' AND app_id = 'gid://shopify/App/12875497473')
            OR (source_name = 'channel:6094900' AND app_id = 'gid://shopify/App/6167201'), 'website',
          source_name = 'subscription_contract_checkout_one'
            OR app_id IN ('gid://shopify/App/1354745', 'gid://shopify/App/1424624',
                          'gid://shopify/App/2329312', 'gid://shopify/App/3890849'), 'non_website',
          'unclassified') AS channel
      FROM shopify.orders
      WHERE test = false
        AND NOT (position(assumeNotNull(toString(tags)), 'Subscription Recurring Order') > 0)
        AND (position(assumeNotNull(toString(line_items)), 'Product/8845892059188') > 0
          OR position(assumeNotNull(toString(line_items)), 'Product/8845892681780') > 0
          OR position(assumeNotNull(toString(line_items)), 'Product/8845892780084') > 0)
)
