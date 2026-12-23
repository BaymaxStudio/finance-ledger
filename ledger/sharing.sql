-- 应收对应本人垫付的原支出，应付对应对方代付的约定。有实际流水时才改变现金流。
CREATE TABLE share_claims (
    claim_key TEXT PRIMARY KEY NOT NULL CHECK(length(trim(claim_key))>0),
    side TEXT NOT NULL CHECK(side IN ('in','out')),
    party TEXT NOT NULL CHECK(length(trim(party))>0),
    day TEXT NOT NULL,
    amount_minor INTEGER NOT NULL CHECK(typeof(amount_minor)='integer' AND amount_minor>0),
    entry_id INTEGER REFERENCES entries(id),
    basis INTEGER REFERENCES revisions(id),
    reason TEXT NOT NULL CHECK(length(trim(reason))>0),
    created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    cancelled TEXT CHECK(length(trim(cancelled))>0),
    cancelled_utc TEXT,
    CHECK((side='in' AND entry_id IS NOT NULL AND basis IS NOT NULL)
       OR (side='out' AND entry_id IS NULL AND basis IS NULL))
);
CREATE INDEX share_purchase ON share_claims(entry_id) WHERE cancelled IS NULL;

-- basis 指向首次分配前的版本。撤销最后一次匹配时可恢复原来的性质和份额。
CREATE TABLE share_payments (
    payment_key TEXT PRIMARY KEY NOT NULL CHECK(length(trim(payment_key))>0),
    claim_key TEXT NOT NULL REFERENCES share_claims(claim_key),
    against_key TEXT REFERENCES share_claims(claim_key),
    amount_minor INTEGER NOT NULL CHECK(typeof(amount_minor)='integer' AND amount_minor>0),
    entry_id INTEGER REFERENCES entries(id),
    basis INTEGER REFERENCES revisions(id),
    reason TEXT NOT NULL CHECK(length(trim(reason))>0),
    created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    revoked TEXT CHECK(length(trim(revoked))>0),
    revoked_utc TEXT,
    CHECK((against_key IS NULL AND entry_id IS NOT NULL AND basis IS NOT NULL)
       OR (against_key IS NOT NULL AND entry_id IS NULL AND basis IS NULL AND against_key<>claim_key))
);
CREATE INDEX share_receipt ON share_payments(entry_id) WHERE revoked IS NULL;
CREATE INDEX share_by_claim ON share_payments(claim_key);
CREATE INDEX share_by_offset ON share_payments(against_key);

CREATE VIEW share_balances AS
WITH applied AS (
    SELECT claim_key, amount_minor, against_key IS NOT NULL AS is_offset
      FROM share_payments WHERE revoked IS NULL
    UNION ALL
    SELECT against_key, amount_minor, 1
      FROM share_payments WHERE revoked IS NULL AND against_key IS NOT NULL
)
SELECT c.*, coalesce(sum(p.amount_minor),0) AS settled_minor,
       coalesce(sum(CASE WHEN p.is_offset THEN p.amount_minor ELSE 0 END),0) AS offset_minor,
       CASE WHEN c.cancelled IS NOT NULL THEN 0
            ELSE c.amount_minor-coalesce(sum(p.amount_minor),0) END AS remaining_minor
FROM share_claims c LEFT JOIN applied p USING(claim_key)
GROUP BY c.claim_key;

CREATE TABLE share_notes (
    id INTEGER PRIMARY KEY,
    party TEXT NOT NULL,
    state TEXT NOT NULL,
    expected_minor INTEGER NOT NULL CHECK(typeof(expected_minor)='integer'),
    reason TEXT NOT NULL CHECK(length(trim(reason))>0),
    created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
