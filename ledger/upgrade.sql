-- 在新副本上更新早期通用版。原来每笔普通 CSV 和手工补录的金额、判断都保留。
PRAGMA user_version = 2;
ALTER TABLE batches ADD COLUMN source TEXT NOT NULL DEFAULT 'csv';
ALTER TABLE batches ADD COLUMN priority TEXT NOT NULL DEFAULT '';
ALTER TABLE batches ADD COLUMN file_size INTEGER;
ALTER TABLE evidence ADD COLUMN observation TEXT NOT NULL DEFAULT '{}';
ALTER TABLE entries ADD COLUMN source TEXT NOT NULL DEFAULT 'manual';
UPDATE entries SET source='csv' WHERE id IN (SELECT entry_id FROM evidence);
ALTER TABLE entries ADD COLUMN funding TEXT NOT NULL DEFAULT '';
ALTER TABLE entries ADD COLUMN time TEXT NOT NULL DEFAULT '';
ALTER TABLE entries ADD COLUMN counterparty TEXT NOT NULL DEFAULT '';
ALTER TABLE entries ADD COLUMN original_currency TEXT NOT NULL DEFAULT '';
ALTER TABLE entries ADD COLUMN original_minor INTEGER;
-- 旧表的性质约束不含往来回款，复制历史版本后再扩展。
CREATE TEMP TABLE saved_revisions AS SELECT * FROM revisions;
DROP TABLE revisions;
CREATE TABLE revisions (
  id INTEGER PRIMARY KEY,
  entry_id INTEGER NOT NULL REFERENCES entries(id),
  kind TEXT NOT NULL CHECK(kind IN ('expense','income','transfer','refund','reimbursement')),
  category TEXT NOT NULL CHECK(length(category)>0),
  share_minor INTEGER NOT NULL CHECK(typeof(share_minor)='integer' AND share_minor>=0),
  duplicate_of INTEGER REFERENCES entries(id) CHECK(duplicate_of<>entry_id),
  voided INTEGER NOT NULL DEFAULT 0 CHECK(voided IN (0,1) AND (voided=0 OR duplicate_of IS NULL)),
  reason TEXT NOT NULL CHECK(length(trim(reason))>0),
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX revision_entry ON revisions(entry_id,id);
INSERT INTO revisions SELECT * FROM saved_revisions;
DROP TABLE saved_revisions;
ALTER TABLE revisions ADD COLUMN refund_minor INTEGER NOT NULL DEFAULT 0 CHECK(refund_minor>=0);
DROP VIEW current_entries;
CREATE VIEW current_entries AS
SELECT e.*,r.kind,r.category,r.share_minor,r.duplicate_of,r.voided,r.reason,r.refund_minor
FROM entries e JOIN revisions r
ON r.id=(SELECT max(v.id) FROM revisions v WHERE v.entry_id=e.id);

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

-- 模型提取的第一笔编号从 1 起，准确页码/行号记录在 observation.locator。
CREATE TEMP TABLE saved_evidence AS SELECT * FROM evidence;
DROP TABLE evidence;
CREATE TABLE evidence (
  entry_id INTEGER NOT NULL REFERENCES entries(id),
  batch_id INTEGER NOT NULL REFERENCES batches(id),
  line INTEGER NOT NULL CHECK(line>=1),
  observation TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY (batch_id,line)
);
INSERT INTO evidence SELECT * FROM saved_evidence;
DROP TABLE saved_evidence;
CREATE INDEX evidence_entry ON evidence(entry_id);
