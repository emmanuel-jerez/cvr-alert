WITH per_person AS (
      SELECT w.1 AS window,
        argMinIf(if(empty(substringUTF8(trim(replaceRegexpAll(replaceRegexpAll(coalesce(toString(properties.utm_campaign), ''), '\\p{Cf}', ''), '[\\s\\p{Z}\\p{Cc}]+', ' ')), 1, 120)), '(none)', substringUTF8(trim(replaceRegexpAll(replaceRegexpAll(coalesce(toString(properties.utm_campaign), ''), '\\p{Cf}', ''), '[\\s\\p{Z}\\p{Cc}]+', ' ')), 1, 120)), tuple(timestamp, uuid), event = '$pageview' AND timestamp < w.2) AS entry_source,
        minIf(timestamp, event = '$pageview' AND timestamp < w.2) AS entry_at,
        argMinIf(replaceRegexpAll(replaceRegexpAll(replaceRegexpAll(
          assumeNotNull(toString(properties.$current_url)), '[?#].*$', ''),
          '^https?://[^/]*', ''), '/+$', ''), tuple(timestamp, uuid),
          event = '$pageview' AND timestamp < w.2) AS entry_path,
        argMinIf(if(match(assumeNotNull(toString(properties.$current_url)), '^https://deals\\.beautyco\\.example/(eg41-bof-rd5|eg41-redesign|eg41-bof-otp-gifts|eg41-bof-gifts|eg41-bof|eg10-main-shopify)/?([?#].*)?$'), 1, 0), tuple(timestamp, uuid),
          event = '$pageview' AND timestamp < w.2) AS entry_is_monitored,
        maxIf(timestamp, event = '$pageview' AND match(assumeNotNull(toString(properties.$current_url)), '^https://deals\\.beautyco\\.example/(eg41-bof-rd5|eg41-redesign|eg41-bof-otp-gifts|eg41-bof-gifts|eg41-bof|eg10-main-shopify)/?([?#].*)?$')) AS last_monitored,
        maxIf(timestamp, event = 'purchase') AS last_purchase
      FROM events
      ARRAY JOIN [tuple('current', toDateTime('2026-10-16 00:00:00')), tuple('day_ago', toDateTime('2026-10-15 00:00:00')), tuple('week_ago', toDateTime('2026-10-09 00:00:00'))] AS w
      WHERE (event = 'purchase' OR properties.$host = 'deals.beautyco.example')
        AND event IN ('$pageview', 'purchase')
        AND timestamp >= toDateTime('2026-10-08 21:00:00')
        AND timestamp < toDateTime('2026-10-16 00:05:00')
        AND ((timestamp >= toDateTime('2026-10-15 21:00:00') AND timestamp < toDateTime('2026-10-16 00:05:00')) OR (timestamp >= toDateTime('2026-10-14 21:00:00') AND timestamp < toDateTime('2026-10-15 00:05:00')) OR (timestamp >= toDateTime('2026-10-08 21:00:00') AND timestamp < toDateTime('2026-10-09 00:05:00')))
        AND ((w.1 = 'current' AND timestamp >= toDateTime('2026-10-15 21:00:00') AND timestamp < toDateTime('2026-10-16 00:05:00') AND created_at < toDateTime('2026-10-16 00:05:00')) OR (w.1 = 'day_ago' AND timestamp >= toDateTime('2026-10-14 21:00:00') AND timestamp < toDateTime('2026-10-15 00:05:00') AND created_at < toDateTime('2026-10-15 00:05:00')) OR (w.1 = 'week_ago' AND timestamp >= toDateTime('2026-10-08 21:00:00') AND timestamp < toDateTime('2026-10-09 00:05:00') AND created_at < toDateTime('2026-10-09 00:05:00')))
      GROUP BY window, person_id
      HAVING countIf(event = '$pageview' AND timestamp < w.2) > 0
    ), paths AS (
      SELECT if(match(entry_path, '^/[a-z0-9-]{1,48}$') AND match(entry_path, '[a-z]')
        AND NOT match(entry_path, '[0-9]{8}') AND NOT match(entry_path, '[0-9a-f]{16}')
        AND NOT match(entry_path, '^/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'),
        entry_path, '(other path)') AS entry_page, entry_source,
        min(entry_is_monitored) AS all_monitored, max(entry_is_monitored) AS any_monitored,
        countIf(window = 'current') AS current_people, countIf(window = 'current' AND last_monitored >= entry_at) AS current_reached_monitored, countIf(window = 'current' AND last_purchase > entry_at) AS current_buyers, countIf(window = 'day_ago') AS day_ago_people, countIf(window = 'day_ago' AND last_monitored >= entry_at) AS day_ago_reached_monitored, countIf(window = 'day_ago' AND last_purchase > entry_at) AS day_ago_buyers, countIf(window = 'week_ago') AS week_ago_people, countIf(window = 'week_ago' AND last_monitored >= entry_at) AS week_ago_reached_monitored, countIf(window = 'week_ago' AND last_purchase > entry_at) AS week_ago_buyers
      FROM per_person GROUP BY entry_page, entry_source
    ), private_labels AS (
      SELECT if(sum(current_people) OVER (PARTITION BY entry_page) >= 5 OR sum(day_ago_people) OVER (PARTITION BY entry_page) >= 5 OR sum(week_ago_people) OVER (PARTITION BY entry_page) >= 5,
        entry_page, '(other path)') AS label, if(sum(current_people) OVER (PARTITION BY entry_source) >= 5 OR sum(day_ago_people) OVER (PARTITION BY entry_source) >= 5 OR sum(week_ago_people) OVER (PARTITION BY entry_source) >= 5, entry_source, '(other source)') AS source, all_monitored, any_monitored, current_people, current_reached_monitored, current_buyers, day_ago_people, day_ago_reached_monitored, day_ago_buyers, week_ago_people, week_ago_reached_monitored, week_ago_buyers
      FROM paths
    ), pages AS (
      SELECT label AS entry_page, source, min(all_monitored) AS all_monitored, max(any_monitored) AS any_monitored,
        sum(current_people) AS current_people, sum(current_reached_monitored) AS current_reached_monitored, sum(current_buyers) AS current_buyers, sum(day_ago_people) AS day_ago_people, sum(day_ago_reached_monitored) AS day_ago_reached_monitored, sum(day_ago_buyers) AS day_ago_buyers, sum(week_ago_people) AS week_ago_people, sum(week_ago_reached_monitored) AS week_ago_reached_monitored, sum(week_ago_buyers) AS week_ago_buyers
      FROM private_labels GROUP BY label, source
    ), ranked AS (
      SELECT *, row_number() OVER (ORDER BY current_people DESC, entry_page, source) AS position FROM pages
    ), folded AS (
      SELECT if(position <= 15 AND current_people > 0, entry_page, '(other pairs)') AS label, if(position <= 15 AND current_people > 0, source, '(other pairs)') AS source,
        all_monitored, any_monitored, current_people, current_reached_monitored, current_buyers, day_ago_people, day_ago_reached_monitored, day_ago_buyers, week_ago_people, week_ago_reached_monitored, week_ago_buyers FROM ranked
    ) SELECT label AS entry_page, min(all_monitored) AS all_monitored, max(any_monitored) AS any_monitored, sum(current_people) AS current_people, sum(current_reached_monitored) AS current_reached_monitored, sum(current_buyers) AS current_buyers, sum(day_ago_people) AS day_ago_people, sum(day_ago_reached_monitored) AS day_ago_reached_monitored, sum(day_ago_buyers) AS day_ago_buyers, sum(week_ago_people) AS week_ago_people, sum(week_ago_reached_monitored) AS week_ago_reached_monitored, sum(week_ago_buyers) AS week_ago_buyers, source
      FROM folded GROUP BY label, source ORDER BY current_people DESC, entry_page, source LIMIT 16
