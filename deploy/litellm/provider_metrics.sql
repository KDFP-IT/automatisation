-- Per-provider metrics for RouterAI traffic through LiteLLM.
-- Requires general_settings.store_prompts_in_spend_logs: true (response JSON
-- carries RouterAI's provider + usage.cost; LiteLLM's own spend column uses
-- LiteLLM pricing, not RouterAI's).
--
-- Run on the VPS as nikita_g:
--   set -a; . ~/litellm/.env; set +a
--   docker exec -i -e PGPASSWORD="$POSTGRES_PASSWORD" litellm-db-1 \
--     psql -U litellm -d litellm -f provider_metrics.sql

-- 1. Per-provider totals (all time, DeepSeek default model).
SELECT response->>'provider' AS provider,
       COUNT(*) AS calls,
       ROUND((100.0 * SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) / COUNT(*))::numeric, 2) AS success_pct,
       ROUND(SUM((response->'usage'->>'cost')::float)::numeric, 4) AS cost_rub,
       ROUND(AVG(EXTRACT(EPOCH FROM ("completionStartTime" - "startTime")) * 1000)::numeric, 0) AS ttft_ms_avg,
       ROUND((SUM(completion_tokens) / NULLIF(SUM(EXTRACT(EPOCH FROM ("endTime" - "completionStartTime"))), 0))::numeric, 1) AS tok_per_s,
       ROUND((100.0 * SUM(CASE WHEN (response->'usage'->'prompt_tokens_details'->>'cached_tokens')::int > 0 THEN 1 ELSE 0 END) / COUNT(*))::numeric, 2) AS cache_hit_pct
FROM "LiteLLM_SpendLogs"
WHERE model LIKE '%deepseek-v4.1-flash-1017%'
  AND status = 'success'
GROUP BY 1
ORDER BY calls DESC;

-- 2. Per-provider daily breakdown (last 14 days).
SELECT DATE("startTime") AS day,
       response->>'provider' AS provider,
       COUNT(*) AS calls,
       ROUND((100.0 * SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) / COUNT(*))::numeric, 2) AS success_pct,
       ROUND(SUM((response->'usage'->>'cost')::float)::numeric, 4) AS cost_rub,
       ROUND(AVG(EXTRACT(EPOCH FROM ("completionStartTime" - "startTime")) * 1000)::numeric, 0) AS ttft_ms_avg
FROM "LiteLLM_SpendLogs"
WHERE model LIKE '%deepseek-v4.1-flash-1017%'
  AND "startTime" > NOW() - INTERVAL '14 days'
GROUP BY 1, 2
ORDER BY 1 DESC, calls DESC;

