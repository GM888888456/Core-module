# 模块 Web API 契约（面板/外部 UI 对接用）

所有路由挂在 `/api/v1/plugins/extensions/<前缀>/<route>` 或 `/api/plug/<前缀>/<route>`，Bearer 仪表盘 JWT。

## amo_terminal (前缀 DeepSeek_Harness_Amo_Terminal / Astrbot_Amo_forever / amo_terminal)
- /bills
- /brain
- /chat/history
- /city/search
- /city/set
- /config
- /config/save
- /draw/decide
- /draw/status
- /draw/test
- /events
- /knowledge
- /memories
- /memory/add
- /memory/delete
- /mental
- /owned
- /photo/clear
- /photo/job
- /photo/last
- /photo/self
- /profile/delete
- /profile/links
- /profile/save
- /profiles
- /profiles/sync
- /providers
- /records
- /relation/delete
- /relation/save
- /relations
- /schedule/detail
- /schedule/regen
- /status
- /voice/save
- /wardrobe/delete
- /wardrobe/save
- /wardrobe/wear
- /weather/brief
- /world
- /worldview/regen

## amo_terminal mem (记忆终端)
- /backup/export
- /backup/import
- /backup/list
- /backup/now
- /backup/restore
- /diary/get
- /diary/list
- /log/clear
- /log/delete
- /memories
- /memory/delete
- /memory/maintain
- /memory/save
- /message/clear
- /message/delete
- /person/link
- /person/merge
- /person/unlink
- /profile/delete
- /profile/save
- /profiles
- /records
- /relation/delete
- /relation/save
- /relations
- /schedule/clear
- /schedule/delete
- /state/drink
- /state/eat
- /state/pantry
- /state/pantry/add
- /state/pantry/take
- /state/tick
- /state/vitals
- /status

## amo_market
- /status

## amo_finance
- /food/buy
- /food/propose
- /food/quote
- /status

## amo_medical
- /status

## amo_relationship
- /relationship/circle
- /relationship/edge/save
- /relationship/edges
- /relationship/event/save
- /relationship/events
- /relationship/interaction/record
- /relationship/interactions
- /relationship/people
- /relationship/person/save
- /relationship/snapshot

## 面板页面入口
- GET /api/v1/plugins/DeepSeek_Harness_Amo/pages/dashboard → data.content_path（终端面板 HTML）
- GET /api/v1/plugins/DeepSeek_Harness_Amo/pages/relationship → 关系面板
- 面板静态资源相对 content_path 解析（shell.js / page-*.js / dashboard-base.css）
