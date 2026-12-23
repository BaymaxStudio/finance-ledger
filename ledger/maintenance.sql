-- 账单有记录的日期不能替代使用者对覆盖区间的明确声明。
CREATE TABLE source_versions (
  id INTEGER PRIMARY KEY,
  sources TEXT NOT NULL,
  reason TEXT NOT NULL CHECK(length(trim(reason)) > 0),
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE coverage_intervals (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL CHECK(length(trim(source)) > 0),
  start TEXT NOT NULL,
  end TEXT NOT NULL CHECK(end >= start),
  complete INTEGER NOT NULL CHECK(complete IN (0,1)),
  reason TEXT NOT NULL CHECK(length(trim(reason)) > 0),
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX coverage_dates ON coverage_intervals(source,start,end);
CREATE TABLE gap_versions (
  id INTEGER PRIMARY KEY,
  gap_key TEXT NOT NULL CHECK(length(trim(gap_key)) > 0),
  message TEXT NOT NULL CHECK(length(trim(message)) > 0),
  severity TEXT NOT NULL CHECK(severity IN ('info','warning','error')),
  source TEXT,
  start TEXT,
  end TEXT,
  resolved INTEGER NOT NULL CHECK(resolved IN (0,1)),
  reason TEXT NOT NULL CHECK(length(trim(reason)) > 0),
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK((start IS NULL)=(end IS NULL) AND (start IS NULL OR (source IS NOT NULL AND end>=start)))
);
CREATE INDEX gap_history ON gap_versions(gap_key,id);
CREATE VIEW current_gaps AS
SELECT g.* FROM gap_versions g
WHERE g.id=(SELECT max(v.id) FROM gap_versions v WHERE v.gap_key=g.gap_key);
