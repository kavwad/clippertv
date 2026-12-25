-- Whether a boarding is a transfer (not the first of its journey), and
-- whether its operator was already ridden in that journey. The rides list
-- used to work both out from every ride a rider has, on every page; now the
-- rebuild does it once (clippertv.derive.build.add_journeys).
ALTER TABLE boardings ADD COLUMN transfer INTEGER NOT NULL DEFAULT 0;
ALTER TABLE boardings ADD COLUMN operator_seen INTEGER NOT NULL DEFAULT 0;

-- Right from the start, not only after the next rebuild.
WITH leg AS (
    SELECT id,
           ROW_NUMBER() OVER (PARTITION BY journey ORDER BY ts, id) AS n,
           ROW_NUMBER() OVER (
               PARTITION BY journey, operator ORDER BY ts, id
           ) AS operator_n
    FROM boardings
)
UPDATE boardings SET transfer = 1, operator_seen = leg.operator_n > 1
FROM leg WHERE leg.id = boardings.id AND leg.n > 1;
