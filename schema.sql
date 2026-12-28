-- 输入为 PostgreSQL 和 pgvector。
-- 输出为带模型与版本校验的独立空库和费用预留表。
-- 位置为启动时的幂等初始化，只添加新命名空间。
CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS shop_r02_cloud;

CREATE TABLE IF NOT EXISTS shop_r02_cloud.catalog (
  singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
  revision text UNIQUE NOT NULL,
  model text NOT NULL,
  dimensions integer NOT NULL,
  outputs text NOT NULL
);
INSERT INTO shop_r02_cloud.catalog(revision,model,dimensions,outputs)
VALUES ('r02-bailian-1024-sparse-v1','qwen3.7-text-embedding',1024,'dense&sparse')
ON CONFLICT (singleton) DO NOTHING;
CREATE TABLE IF NOT EXISTS shop_r02_cloud.product (
  id text PRIMARY KEY, revision text NOT NULL REFERENCES shop_r02_cloud.catalog(revision),
  name text NOT NULL, brand text NOT NULL, model text NOT NULL, category text NOT NULL,
  dense vector(1024) NOT NULL, sparse sparsevec(1000000) NOT NULL
);
CREATE TABLE IF NOT EXISTS shop_r02_cloud.document (
  id text PRIMARY KEY, revision text NOT NULL REFERENCES shop_r02_cloud.catalog(revision),
  product text NOT NULL REFERENCES shop_r02_cloud.product(id),
  title text NOT NULL, fingerprint text NOT NULL,
  imported timestamptz NOT NULL DEFAULT current_timestamp, UNIQUE(product,title)
);
CREATE TABLE IF NOT EXISTS shop_r02_cloud.passage (
  id text PRIMARY KEY, revision text NOT NULL REFERENCES shop_r02_cloud.catalog(revision),
  document text NOT NULL REFERENCES shop_r02_cloud.document(id),
  position integer NOT NULL CHECK(position>0), section text NOT NULL, body text NOT NULL,
  dense vector(1024) NOT NULL, sparse sparsevec(1000000) NOT NULL,
  UNIQUE(document,position)
);
CREATE INDEX IF NOT EXISTS passage_doc ON shop_r02_cloud.passage(document);
CREATE TABLE IF NOT EXISTS shop_r02_cloud.charges (
  id uuid PRIMARY KEY, model text NOT NULL, cost bigint NOT NULL CHECK(cost>=0),
  state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','measured','retained')),
  requested timestamptz NOT NULL DEFAULT current_timestamp
);
