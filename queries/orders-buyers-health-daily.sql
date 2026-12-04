-- Daily orders-vs-buyers measurement health: the reconciliation layer of docs/plan.md (validated read-only Sep 15-22,
-- evidence/orders-buyers-health-2026-09-22.json). The eg_orders CTE is the reference implementation of the Eye Gel
-- qualifying order (docs/metric-contract.md). The hourly service's live checks use the Shopify Admin API instead.
-- PostHog project 194853 (HogQL). Read-only. Replace every {report_date} with the Pacific calendar day (YYYY-MM-DD).
-- Not scheduled or saved in PostHog. Daily drift thresholds are not set (open item in docs/plan.md).
-- Governed metric catalog consulted: no match. All outputs are noncanonical diagnostics.
--
-- Three counts per Pacific day, each from its own source and unit; they are compared, never added:
--   website_orders  distinct Shopify orders (shopify.orders warehouse sync, every six hours): test = false,
--                   no 'Subscription Recurring Order' tag, containing any of the three funnel Eye Gel packs
--                   (Targeted Fix 8845892059188, Double Coverage 8845892681780, Full Face Coverage 8845892780084;
--                   same product set as the marketer digest's 393), from the two reviewed website placements
--                   (source channel:9601076 + app 12875497473; source channel:6094900 + app 6167201).
--                   Known non-website placements (draft, Gorgias, Facebook & Instagram, Shop app, Loop renewal
--                   checkout) and any other combination (e.g. Online Store 580111) are reported separately.
--   matched_orders  website_orders whose decimal ID appears on at least one browser `purchase` event
--                   (purchase and order must be on the same Pacific day).
--   linked_buyers   distinct person_id behind matched_orders who are in the alert visitor set that day
--                   (a $pageview of the six-page set), i.e. buyers the alert CVR can see.
-- Unlinked buyers are split into those with some deals.beautyco.example event in the 8 Pacific days ending
-- {report_date} (other page or earlier day) and those with none: the Sep 22 deals -> checkout identity break.
--
-- alert_purchasers: viewers with any same-day purchase (the any-purchase comparison).
-- alert_purchasers_matched: viewers with a purchase tied to that day's website Eye Gel orders, i.e. the Eye Gel-only
-- numerator of the contract. alert_purchasers_unmatched are the rest (non-Eye Gel product, other channel or day, or
-- unsynced order); they are counted, not investigated.
--
-- `state` is threshold-free. orders_incomplete / events_incomplete: the warehouse or event data has nothing
-- later than the report day yet, so counts are partial. no_website_orders / no_matched_purchases /
-- no_linked_buyers: a hard gap that is never evidence of zero sales or healthy CVR. Otherwise 'evaluate':
-- ratios are ready for drift rules (not yet set). unclassified_orders > 0 means a new channel combination
-- needs a decision; it does not change `state`.
-- '\\.' in the SQL literal is the regex escaped dot.

WITH
  eg_orders AS (
    SELECT
      oid,
      any(channel) AS channel
    FROM (
      SELECT
        toString(legacy_resource_id) AS oid,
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
        -- Explicit documented controlled test; no order identifiers exported or stored.
        AND toString(legacy_resource_id) NOT IN (
          SELECT toString(properties.order_id) FROM events
          WHERE event = 'purchase'
            AND timestamp >= toDateTime('2026-09-21 22:06:00')
            AND timestamp < toDateTime('2026-09-21 22:08:00')
            AND toString(properties.implementation_revision) = 'beauty-co-posthog-2026-09-21-r2'
            AND abs(toFloat(properties.revenue) - 32.16) < 0.001
        )
        AND NOT (position(assumeNotNull(toString(tags)), 'Subscription Recurring Order') > 0)
        AND parseDateTimeBestEffort(created_at) >= toDateTime('{report_date} 00:00:00')
        AND parseDateTimeBestEffort(created_at) < toDateTime('{report_date} 00:00:00') + INTERVAL 2 DAY
        AND toDate(toTimeZone(parseDateTimeBestEffort(created_at), 'America/Los_Angeles')) = toDate('{report_date}')
        AND (position(assumeNotNull(toString(line_items)), 'Product/8845892059188') > 0
          OR position(assumeNotNull(toString(line_items)), 'Product/8845892681780') > 0
          OR position(assumeNotNull(toString(line_items)), 'Product/8845892780084') > 0)
    )
    GROUP BY oid
  ),
  -- one row per (website order, person) seen on a purchase event
  order_buyers AS (
    SELECT
      toString(properties.order_id) AS oid,
      person_id
    FROM events
    WHERE event = 'purchase'
      AND timestamp >= toDateTime('{report_date} 00:00:00')
      AND timestamp < toDateTime('{report_date} 00:00:00') + INTERVAL 2 DAY
      AND toDate(toTimeZone(timestamp, 'America/Los_Angeles')) = toDate('{report_date}')
      AND toString(properties.order_id) IN (SELECT oid FROM eg_orders WHERE channel = 'website')
    GROUP BY oid, person_id
  ),
  -- Pacific-day people: alert viewers and same-day purchasers
  day_people AS (
    SELECT
      person_id,
      max(event = '$pageview'
          AND match(assumeNotNull(toString(properties.$current_url)),
                    '^https://deals\\.beautyco\\.example/(eg41-bof-rd5|eg41-redesign|eg41-bof-otp-gifts|eg41-bof-gifts|eg41-bof|eg10-main-shopify)/?([?#].*)?$')) AS viewed,
      max(event = 'purchase') AS purchased
    FROM events
    WHERE timestamp >= toDateTime('{report_date} 00:00:00')
      AND timestamp < toDateTime('{report_date} 00:00:00') + INTERVAL 2 DAY
      AND toDate(toTimeZone(timestamp, 'America/Los_Angeles')) = toDate('{report_date}')
      AND event IN ('$pageview', 'purchase')
    GROUP BY person_id
    HAVING viewed OR purchased
  ),
  buyers AS (
    SELECT
      person_id,
      person_id IN (SELECT person_id FROM day_people WHERE viewed) AS linked
    FROM order_buyers
    GROUP BY person_id
  ),
  deals_8d AS (
    SELECT DISTINCT person_id
    FROM events
    WHERE timestamp >= toDateTime('{report_date} 00:00:00') - INTERVAL 7 DAY
      AND timestamp < toDateTime('{report_date} 00:00:00') + INTERVAL 2 DAY
      AND toDate(toTimeZone(timestamp, 'America/Los_Angeles')) >= toDate('{report_date}') - INTERVAL 7 DAY
      AND toDate(toTimeZone(timestamp, 'America/Los_Angeles')) <= toDate('{report_date}')
      AND toString(properties.$host) = 'deals.beautyco.example'
      AND person_id IN (SELECT person_id FROM buyers WHERE NOT linked)
  ),
  purchase_day AS (
    SELECT
      count() AS purchase_events,
      countIf(NOT match(assumeNotNull(toString(properties.order_id)), '^[0-9]{6,}$')) AS invalid_order_id_events
    FROM events
    WHERE event = 'purchase'
      AND timestamp >= toDateTime('{report_date} 00:00:00')
      AND timestamp < toDateTime('{report_date} 00:00:00') + INTERVAL 2 DAY
      AND toDate(toTimeZone(timestamp, 'America/Los_Angeles')) = toDate('{report_date}')
  ),
  freshness AS (
    SELECT
      (SELECT max(parseDateTimeBestEffort(created_at)) FROM shopify.orders
        WHERE created_at >= '{report_date}') AS orders_synced_through,
      (SELECT max(timestamp) FROM events
        WHERE event = 'purchase'
          AND timestamp >= toDateTime('{report_date} 00:00:00')
          AND timestamp < toDateTime('{report_date} 00:00:00') + INTERVAL 2 DAY) AS purchases_through
  ),
  counts AS (
    SELECT
      (SELECT count() FROM eg_orders) AS eg_orders_all,
      (SELECT countIf(channel = 'website') FROM eg_orders) AS website_orders,
      (SELECT countIf(channel = 'non_website') FROM eg_orders) AS nonwebsite_orders,
      (SELECT countIf(channel = 'unclassified') FROM eg_orders) AS unclassified_orders,
      (SELECT uniqExact(oid) FROM order_buyers) AS matched_orders,
      (SELECT countIf(n > 1) FROM (SELECT oid, uniqExact(person_id) AS n FROM order_buyers GROUP BY oid)) AS multi_person_orders,
      (SELECT count() FROM buyers) AS buyers,
      (SELECT countIf(linked) FROM buyers) AS linked_buyers,
      (SELECT count() FROM deals_8d) AS unlinked_other_deals_8d,
      (SELECT countIf(viewed AND purchased) FROM day_people) AS alert_purchasers,
      (SELECT countIf(viewed AND purchased AND person_id IN (SELECT person_id FROM order_buyers)) FROM day_people) AS alert_purchasers_matched
  )
SELECT
  toDate('{report_date}') AS report_date,
  f.orders_synced_through,
  toDate(toTimeZone(f.orders_synced_through, 'America/Los_Angeles')) > toDate('{report_date}') AS orders_complete,
  toDate(toTimeZone(f.purchases_through, 'America/Los_Angeles')) > toDate('{report_date}') AS events_complete,
  c.eg_orders_all,
  c.website_orders,
  c.nonwebsite_orders,
  c.unclassified_orders,
  c.matched_orders,
  c.website_orders - c.matched_orders AS unmatched_orders,
  if(c.website_orders = 0, NULL, round(100 * c.matched_orders / c.website_orders, 1)) AS capture_pct,
  c.multi_person_orders,
  c.buyers,
  c.matched_orders - c.buyers AS orders_minus_buyers,
  c.linked_buyers,
  if(c.buyers = 0, NULL, round(100 * c.linked_buyers / c.buyers, 1)) AS link_pct,
  c.unlinked_other_deals_8d,
  c.buyers - c.linked_buyers - c.unlinked_other_deals_8d AS unlinked_no_deals_8d,
  c.alert_purchasers,
  c.alert_purchasers_matched,
  c.alert_purchasers - c.alert_purchasers_matched AS alert_purchasers_unmatched,
  p.purchase_events,
  p.invalid_order_id_events,
  multiIf(
    NOT orders_complete, 'orders_incomplete',
    NOT events_complete, 'events_incomplete',
    c.website_orders = 0, 'no_website_orders',
    c.matched_orders = 0, 'no_matched_purchases',
    c.linked_buyers = 0, 'no_linked_buyers',
    'evaluate') AS state
FROM counts AS c, freshness AS f, purchase_day AS p
