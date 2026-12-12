-- 预留：说说「发出去但没验到」的重试计数（第 4 步用到，先建好避免再改表）
ALTER TABLE amo_social_feeds ADD COLUMN verify_reason TEXT NOT NULL DEFAULT '';
