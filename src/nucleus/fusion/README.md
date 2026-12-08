# fusion（融合逻辑）
- 领域事件：RelationshipChanged、BankingCommandChain（quote→authorize→execute→receipt）、MedicalQuoteCreated→FinanceAuthorizationRequested→PaymentReceipt→TreatmentExecuted。
- 统一 ID：person_id/entity_id 跨模块唯一（ids.py 铸造、他模块仅 reference_*）。
- 授权 API：banking:write/read、health:read scope、跨模块只读 Quote API。
