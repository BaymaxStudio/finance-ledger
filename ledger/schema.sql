PRAGMA application_id = 1179403313;
PRAGMA user_version = 2;

CREATE TABLE book (
  id INTEGER PRIMARY KEY CHECK(id = 1),
  currency TEXT NOT NULL CHECK(currency GLOB '[A-Z][A-Z][A-Z]')
);
CREATE TABLE batches (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'csv',
  priority TEXT NOT NULL DEFAULT '',
  file_size INTEGER,
  digest TEXT NOT NULL UNIQUE,
  mapping TEXT NOT NULL,
  rules TEXT NOT NULL,
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 原始交易和证据分开保存，多份重叠账单可指向同一笔交易。
CREATE TABLE entries (
  id INTEGER PRIMARY KEY,
  date TEXT NOT NULL,
  account TEXT NOT NULL CHECK(length(account)>0),
  external_id TEXT,
  description TEXT NOT NULL,
  amount_minor INTEGER NOT NULL CHECK(typeof(amount_minor)='integer' AND amount_minor<>0),
  original_kind TEXT NOT NULL,
  original_category TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'manual',
  funding TEXT NOT NULL DEFAULT '',
  time TEXT NOT NULL DEFAULT '',
  counterparty TEXT NOT NULL DEFAULT '',
  original_currency TEXT NOT NULL DEFAULT '',
  original_minor INTEGER,
  UNIQUE (account, external_id)
);
CREATE INDEX entry_match ON entries(date, amount_minor);
CREATE TABLE evidence (
  entry_id INTEGER NOT NULL REFERENCES entries(id),
  batch_id INTEGER NOT NULL REFERENCES batches(id),
  line INTEGER NOT NULL CHECK(line>=1),
  observation TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY (batch_id, line)
);
CREATE INDEX evidence_entry ON evidence(entry_id);

-- 更正和撤销均追加新版本。原始日期、账户、方向和金额不参与更正。
CREATE TABLE revisions (
  id INTEGER PRIMARY KEY,
  entry_id INTEGER NOT NULL REFERENCES entries(id),
  kind TEXT NOT NULL CHECK(kind IN ('expense','income','transfer','refund','reimbursement')),
  category TEXT NOT NULL CHECK(length(category)>0),
  share_minor INTEGER NOT NULL CHECK(typeof(share_minor)='integer' AND share_minor>=0),
  refund_minor INTEGER NOT NULL DEFAULT 0 CHECK(refund_minor>=0),
  duplicate_of INTEGER REFERENCES entries(id) CHECK(duplicate_of<>entry_id),
  voided INTEGER NOT NULL DEFAULT 0 CHECK(voided IN (0,1) AND (voided=0 OR duplicate_of IS NULL)),
  reason TEXT NOT NULL CHECK(length(trim(reason))>0),
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX revision_entry ON revisions(entry_id,id);
CREATE VIEW current_entries AS
SELECT e.*, r.kind, r.category, r.share_minor, r.duplicate_of, r.voided, r.reason, r.refund_minor
FROM entries e JOIN revisions r
ON r.id = (SELECT max(v.id) FROM revisions v WHERE v.entry_id=e.id);

CREATE TABLE distinct_pairs (
  id INTEGER PRIMARY KEY,
  left_id INTEGER NOT NULL REFERENCES entries(id),
  right_id INTEGER NOT NULL REFERENCES entries(id),
  active INTEGER NOT NULL CHECK(active IN (0,1)),
  reason TEXT NOT NULL CHECK(length(trim(reason))>0),
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK(left_id<right_id)
);
CREATE INDEX pair_history ON distinct_pairs(left_id,right_id,id);
-- 若两笔交易已判定为独立，换用其他渠道的凭证也不能把它们合并。
CREATE VIEW distinct_roots AS
SELECT p.left_id, p.right_id, coalesce(a.duplicate_of,a.id) AS aroot,
       coalesce(b.duplicate_of,b.id) AS broot
FROM distinct_pairs p
JOIN current_entries a ON a.id=p.left_id
JOIN current_entries b ON b.id=p.right_id
WHERE p.active=1 AND p.id=(SELECT max(d.id) FROM distinct_pairs d
    WHERE d.left_id=p.left_id AND d.right_id=p.right_id);
CREATE TABLE budgets (
  id INTEGER PRIMARY KEY,
  month TEXT NOT NULL,
  limit_minor INTEGER NOT NULL CHECK(typeof(limit_minor)='integer' AND limit_minor>=0),
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE balances (
  id INTEGER PRIMARY KEY,
  date TEXT NOT NULL,
  account TEXT NOT NULL,
  amount_minor INTEGER NOT NULL CHECK(typeof(amount_minor)='integer'),
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE issues(
  id INTEGER PRIMARY KEY,
  entry_id INTEGER REFERENCES entries(id),
  batch_id INTEGER REFERENCES batches(id),
  message TEXT NOT NULL,
  resolution TEXT,
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  resolved_utc TEXT
);
CREATE TABLE refund_links(
  id INTEGER PRIMARY KEY,
  purchase INTEGER NOT NULL REFERENCES entries(id),
  credit INTEGER NOT NULL REFERENCES entries(id),
  amount_minor INTEGER NOT NULL CHECK(amount_minor>0),
  reason TEXT NOT NULL,
  revoked TEXT,
  purchase_version INTEGER REFERENCES revisions(id),
  credit_version INTEGER REFERENCES revisions(id),
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX credit_once ON refund_links(credit) WHERE revoked IS NULL;
CREATE INDEX purchase_history ON refund_links(purchase) WHERE revoked IS NULL;

CREATE TABLE facts(
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  value TEXT NOT NULL,
  as_of TEXT NOT NULL,
  reason TEXT NOT NULL,
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
