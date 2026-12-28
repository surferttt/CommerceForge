-- 输入为独立的本机 PostgreSQL 和 pgvector。
-- 输出为空的商品、资料和可引用片段表。
-- 位置为数据库初始化入口。
CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS shop_r02;

CREATE TABLE IF NOT EXISTS shop_r02.product (
  id text PRIMARY KEY,
  name text NOT NULL UNIQUE,
  dense vector(1024) NOT NULL,
  sparse sparsevec(1000000) NOT NULL
);
CREATE TABLE IF NOT EXISTS shop_r02.document (
  id text PRIMARY KEY,
  product text NOT NULL REFERENCES shop_r02.product(id),
  title text NOT NULL,
  imported timestamptz NOT NULL DEFAULT current_timestamp,
  UNIQUE(product, title)
);
CREATE TABLE IF NOT EXISTS shop_r02.passage (
  id text PRIMARY KEY,
  document text NOT NULL REFERENCES shop_r02.document(id) ON DELETE CASCADE,
  position integer NOT NULL CHECK (position > 0),
  section text NOT NULL,
  body text NOT NULL,
  dense vector(1024) NOT NULL,
  sparse sparsevec(1000000) NOT NULL,
  UNIQUE(document, position)
);
CREATE INDEX IF NOT EXISTS passage_doc ON shop_r02.passage(document);
