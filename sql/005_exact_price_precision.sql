-- Opt-in archive precision. Apply to an existing deployment only after its own rollout review.
BEGIN;
SET LOCAL lock_timeout = '5s';
DO $$
DECLARE
    original_count integer;
    extended_count integer;
BEGIN
    SELECT count(*) FILTER (WHERE pg_catalog.format_type(atttypid, atttypmod) = 'numeric(18,6)'),
           count(*) FILTER (WHERE atttypid = 'pg_catalog.numeric'::regtype AND atttypmod = -1)
      INTO original_count, extended_count
      FROM pg_catalog.pg_attribute
     WHERE attrelid = 'labbet_api.price_revisions'::regclass AND NOT attisdropped
       AND attname IN ('open_price','high_price','low_price','close_price');
    IF original_count = 4 THEN
        ALTER TABLE labbet_api.price_revisions
            ALTER COLUMN open_price TYPE numeric, ALTER COLUMN high_price TYPE numeric,
            ALTER COLUMN low_price TYPE numeric, ALTER COLUMN close_price TYPE numeric;
    ELSIF extended_count <> 4 THEN
        RAISE EXCEPTION 'Unexpected price archive column types';
    END IF;
END;
$$;

-- A numeric typmod rounds before any CHECK/trigger runs. Receive exact NUMERIC
-- first and enforce the permitted precision from the actual parent run.
CREATE OR REPLACE FUNCTION labbet_api.require_exact_price_precision()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    places integer;
    value numeric;
BEGIN
    SELECT CASE WHEN contract_metadata->>'schema_version' = 'us-equity-eod-raw-ohlcv-v2' THEN 11 ELSE 6 END
      INTO places FROM labbet_api.ingestion_runs WHERE run_id = NEW.run_id;
    IF NOT FOUND THEN
        RETURN NEW;  -- The existing compound foreign key reports the missing parent.
    END IF;
    FOREACH value IN ARRAY ARRAY[NEW.open_price,NEW.high_price,NEW.low_price,NEW.close_price] LOOP
        IF NOT (value > 0 AND value < 1000000000000 AND value = trunc(value, places)) THEN
            RAISE EXCEPTION 'Price cannot be stored exactly under the declared contract' USING ERRCODE = '23514';
        END IF;
    END LOOP;
    -- Precision has already been verified. Normalize trailing zeroes only.
    NEW.open_price := round(NEW.open_price, places);
    NEW.high_price := round(NEW.high_price, places);
    NEW.low_price := round(NEW.low_price, places);
    NEW.close_price := round(NEW.close_price, places);
    RETURN NEW;
END;
$$;
CREATE OR REPLACE TRIGGER verify_exact_price_precision
    BEFORE INSERT ON labbet_api.price_revisions
    FOR EACH ROW EXECUTE FUNCTION labbet_api.require_exact_price_precision();
REVOKE ALL ON FUNCTION labbet_api.require_exact_price_precision() FROM PUBLIC;
COMMIT;
