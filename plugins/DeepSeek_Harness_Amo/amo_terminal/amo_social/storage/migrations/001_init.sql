-- Amo 社交身份 / QQ 空间 · 初始表
-- 身份与社交记录分开；amo_social.db 与 amo_forever.db 互不影响。

CREATE TABLE IF NOT EXISTS amo_identity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL UNIQUE,
    current_nickname TEXT NOT NULL,
    persona_name TEXT NOT NULL DEFAULT '',
    display_name TEXT NOT NULL DEFAULT '',
    gender TEXT NOT NULL DEFAULT '',
    age INTEGER,
    identity_version INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT,
    last_sync_at TEXT,
    created_ts REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS amo_identity_aliases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    alias TEXT NOT NULL,
    alias_type TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT,
    updated_at TEXT,
    UNIQUE(account_id, alias)
);

CREATE INDEX IF NOT EXISTS idx_identity_aliases_account
    ON amo_identity_aliases(account_id, enabled, alias_type);

CREATE TABLE IF NOT EXISTS amo_identity_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    reason TEXT,
    source TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    request_id TEXT UNIQUE,
    notified INTEGER NOT NULL DEFAULT 0,
    payload TEXT,
    created_at TEXT,
    updated_at TEXT,
    created_ts REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_identity_events_account
    ON amo_identity_events(account_id, status, created_ts);

-- 她自己发出去的说说（外部动态 ID 以 QQ 空间返回为准）
CREATE TABLE IF NOT EXISTS amo_social_feeds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    external_feed_id TEXT,
    content TEXT,
    feed_type TEXT,
    published_at TEXT,
    status TEXT,
    source TEXT,
    request_id TEXT UNIQUE,
    images TEXT,
    raw TEXT,
    verify_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT,
    updated_at TEXT,
    created_ts REAL NOT NULL DEFAULT 0
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_social_feeds_external
    ON amo_social_feeds(account_id, external_feed_id)
    WHERE external_feed_id IS NOT NULL AND external_feed_id <> '';

-- 好友动态缓存（只用来判重、决定点不点赞，不是她的说说）
CREATE TABLE IF NOT EXISTS amo_social_feed_cache (
    external_feed_id TEXT NOT NULL,
    account_id TEXT NOT NULL DEFAULT '',
    uin TEXT NOT NULL DEFAULT '',
    nickname TEXT NOT NULL DEFAULT '',
    tid TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    published_ts REAL NOT NULL DEFAULT 0,
    like_count INTEGER NOT NULL DEFAULT 0,
    comment_count INTEGER NOT NULL DEFAULT 0,
    raw TEXT,
    first_seen_ts REAL NOT NULL DEFAULT 0,
    last_seen_ts REAL NOT NULL DEFAULT 0,
    handled INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(external_feed_id)
);

-- 点赞 / 评论 / 回复 / 删除，一条外部动作一行
CREATE TABLE IF NOT EXISTS amo_social_interactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    external_feed_id TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    target_uin TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    external_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'sent',
    dedupe_key TEXT NOT NULL UNIQUE,
    request_id TEXT UNIQUE,
    meta TEXT,
    created_at TEXT,
    updated_at TEXT,
    created_ts REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_social_interactions_account
    ON amo_social_interactions(account_id, action, created_ts);

-- 预算 / 游标 / 冷却（键值，值是 JSON）
CREATE TABLE IF NOT EXISTS amo_social_kv (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT
);
