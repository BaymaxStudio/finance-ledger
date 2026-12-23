-- 初始值、改额及取消分开记录。名称是同一笔确定支出在各次记录间的标识。
CREATE TABLE commitment_versions (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL CHECK(length(trim(name))>0),
  due_date TEXT NOT NULL,
  account TEXT,
  amount_minor INTEGER NOT NULL CHECK(typeof(amount_minor)='integer' AND amount_minor>=0),
  cancelled INTEGER NOT NULL CHECK(cancelled IN (0,1)),
  reason TEXT NOT NULL CHECK(length(trim(reason))>0),
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX commitment_history ON commitment_versions(name,id);
CREATE TABLE commitment_payments (
  id INTEGER PRIMARY KEY,
  version_id INTEGER NOT NULL REFERENCES commitment_versions(id),
  entry_id INTEGER NOT NULL REFERENCES entries(id),
  amount_minor INTEGER NOT NULL CHECK(typeof(amount_minor)='integer' AND amount_minor>0),
  reason TEXT NOT NULL CHECK(length(trim(reason))>0),
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  revoked_reason TEXT CHECK(length(trim(revoked_reason))>0),
  revoked_utc TEXT
);
CREATE UNIQUE INDEX paid_once ON commitment_payments(entry_id) WHERE revoked_reason IS NULL;

CREATE TABLE reservations (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL CHECK(length(trim(name))>0),
  month TEXT NOT NULL,
  amount_minor INTEGER NOT NULL CHECK(typeof(amount_minor)='integer' AND amount_minor>0),
  reason TEXT NOT NULL CHECK(length(trim(reason))>0),
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE reservation_events (
  id INTEGER PRIMARY KEY,
  reservation_id INTEGER NOT NULL REFERENCES reservations(id),
  state TEXT NOT NULL CHECK(state IN ('active','fulfilled','released')),
  entry_id INTEGER REFERENCES entries(id),
  reason TEXT NOT NULL CHECK(length(trim(reason))>0),
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK((state='fulfilled')=(entry_id IS NOT NULL))
);
CREATE INDEX reservation_history ON reservation_events(reservation_id,id);
CREATE VIEW current_reservations AS
SELECT r.*, coalesce(e.state,'active') AS state,e.entry_id,e.reason AS last_reason
FROM reservations r LEFT JOIN reservation_events e
ON e.id=(SELECT max(v.id) FROM reservation_events v WHERE v.reservation_id=r.id);

CREATE TABLE budget_moves (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,
  target TEXT NOT NULL CHECK(source<>target),
  amount_minor INTEGER NOT NULL CHECK(typeof(amount_minor)='integer' AND amount_minor>0),
  reason TEXT NOT NULL CHECK(length(trim(reason))>0),
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE category_budgets (
  id INTEGER PRIMARY KEY,
  month TEXT NOT NULL,
  category TEXT NOT NULL CHECK(length(trim(category))>0),
  limit_minor INTEGER NOT NULL CHECK(typeof(limit_minor)='integer' AND limit_minor>=0),
  reason TEXT NOT NULL CHECK(length(trim(reason))>0),
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX category_history ON category_budgets(month,category,id);

CREATE TABLE spending_notes (
  id INTEGER PRIMARY KEY,
  entry_id INTEGER NOT NULL REFERENCES entries(id),
  treatment TEXT CHECK(treatment IN ('recurring','discretionary','commitment')),
  used TEXT CHECK(used IN ('yes','no','partly')),
  score INTEGER CHECK(score BETWEEN 1 AND 5),
  note TEXT NOT NULL,
  reason TEXT NOT NULL CHECK(length(trim(reason))>0),
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK((treatment IS NULL)<>(used IS NULL))
);
CREATE INDEX spending_history ON spending_notes(entry_id,id);

CREATE TABLE budget_snapshots (
  name TEXT PRIMARY KEY NOT NULL,
  month TEXT NOT NULL,
  payload TEXT NOT NULL,
  reason TEXT NOT NULL CHECK(length(trim(reason))>0),
  created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
