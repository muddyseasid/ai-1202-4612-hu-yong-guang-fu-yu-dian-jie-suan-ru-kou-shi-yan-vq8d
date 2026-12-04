# 户用光伏余电结算入口实验接口与数据契约规范

## 1. 服务定位

- **包名**：`solarrebate`
- **使用角色**：电网分布式能源产品运营
- **主业务对象**：户用光伏余电上网账单核对会话
- **主业务结果**：带层间互斥校验与失败归因降级的结算引导方案
- **核心指标字段**：`settle_error_rate`（标准单位 `ratio`，兼容辅助单位 `pct`，换算倍率 `0.01`）
- **业务分区字段**：`grid_county`

## 2. SQLite WAL 数据表清单

| 表名 | 角色 | 主键 / 唯一约束 |
| --- | --- | --- |
| `slr_edition_ledger` | 四维世代台账（lexicon/catalog/restriction/telemetry） | `PRIMARY KEY (slr_domain_slot)` |
| `slr_lexicon_rules` | 词典映射与生效时间窗规则 | `PRIMARY KEY (slr_rule_id)` |
| `slr_active_rebates` | 在线主目录记录 | `PRIMARY KEY (plan_id)` |
| `slr_staged_rebates` | 暂存待发布批次（坏行已隔离） | `PRIMARY KEY (slr_batch_id, plan_id)` |
| `slr_catalog_snapshots` | 历史目录世代全量快照 | `PRIMARY KEY (slr_generation)` |
| `slr_restriction_rules` | 禁售/停权独立约束表（不随目录回滚覆盖） | `PRIMARY KEY (plan_id, slr_win_start)` |
| `slr_telemetry_feed` | 双时点（采样/到达）遥测与实验观测流水 | 索引 `(plan_id, slr_sampled_at)` |
| `slr_issued_receipts` | 已签发回执与四维世代摘要台账（含核账县域、引导类目、词义快照与县域内容摘要） | `PRIMARY KEY (slr_receipt_id)` |
| `slr_runtime_state` | 授权凭据、Schema 版本与熔断开关状态 | `PRIMARY KEY (slr_state_key)` |

### 2.1 回执扩展列（核账核验）

| 列名 | 含义 |
| --- | --- |
| `slr_grid_county` | 核账县域（查询分区或全部引导方案一致归属县） |
| `slr_category` / `slr_categories_json` | 主导引导类目与全部命中类目（词典等价组，如 `solar-surplus` 户用余电 / `solar-ci` 工商业峰谷） |
| `slr_lexicon_terms_json` | 签发时该查询实际采用的词义规则快照（rule_id、源词、规范词、等价组） |
| `slr_county_digest` | 本县且属于引导类目方案集合的内容摘要（他县、他类方案变更不改变该值） |
| `slr_user_id` | 核账授权用户标识（可空） |

历史库由 `_migrate_slr_receipt_columns` 自动补齐上述列；无词义快照与县域摘要的旧回执回退为四维世代比对核验。

## 3. HTTP API 端点与状态码

- `GET /healthz` → `200 OK`：返回 WAL 模式、各表计数、四维世代与熔断状态。
- `GET /routes` → `200 OK`：返回全部已注册路由清单。
- `GET /api/v1/editions` → `200 OK`：返回当前四维世代号与有效 Schema。
- `GET|POST /api/v1/rebates` → `200 OK`：执行主查询，返回 `settlement_guides`、词典解析、可见性决策、召回轨迹、遥测摘要及绑定世代的 `receipt`。
- `POST /api/v1/lexicon` → `200 OK` / `400 Bad Request`：写入或更新词典规则并递增 `lexicon` 世代。
- `POST /api/v1/catalog/stage` → `200 OK`：校验待发布批次，合法行写入暂存表，非法行原样返回至 `rejected`。
- `POST /api/v1/catalog/publish` → `200 OK` / `409 Conflict`：校验 `expected_generation` 乐观锁后签发新世代。
- `POST /api/v1/catalog/restore` → `200 OK` / `409 Conflict`：按历史快照恢复主目录并继续递增目录世代号，保留独立禁售约束。
- `POST /api/v1/restrictions` / `POST /api/v1/grants` / `POST /api/v1/telemetry` → `200 OK`：分别推进 `restriction` / `telemetry` 世代。
- `GET /api/v1/receipts/<receipt_id>?user_id=&at=` → `200 OK`（可照原引导核账） / `409 Conflict`（词义、本县目录或停办状态漂移） / `403 Forbidden`（核账授权过期或被撤销） / `404 Not Found`。
- `POST /api/v1/receipts/<receipt_id>/feedback` → `200 OK` / `409 Conflict`（失效回执拦截） / `403 Forbidden`（越权核账拦截）。

### 3.1 回执核验判定维度（选择性失效，不再一律作废）

| 维度 | 判定内容 | 失效原因码 |
| --- | --- | --- |
| `grant` | 核账时刻处于授权窗 `[win_start, win_end)` 且未撤销 | `SLR_GRANT_EXPIRED` / `SLR_OPERATOR_SUSPENDED` |
| `lexicon` | 用当前词典重放回执查询，实际采用的词义规则与签发快照一致 | `SLR_LEXICON_SEMANTICS_DRIFT` |
| `catalog` | 本县且同属引导类目的方案内容摘要与签发时一致（他县、他类变更不拦截） | `SLR_CATALOG_COUNTY_DRIFT` |
| `restriction` | 回执引导方案在核账时刻未被停办、未出有效窗、未被移除 | `SLR_GUIDED_ITEM_BLOCKED` |
| `telemetry` | 仅观测上报，不参与拦截 | — |

### 3.2 召回类目命名空间隔离

查询经词典命中等价组（如"屋顶卖电核对"同时登记户用余电 `solar-surplus` 与工商业峰谷 `solar-ci` 两条词义，按优先级取主导类目）后，召回候选剔除明确归属其他类目的方案；未归属任何类目的方案不受影响。被剔除方案记录于召回结果的 `namespace_excluded_ids`，轨迹追加 `slr:namespace_isolated:<类目>`。

## 4. CLI 子命令约定

- `python3 -m solarrebate init-db [--force]`：建表并幂等装载 `sample_data/baseline_seed.json`。
- `python3 -m solarrebate status`：打印当前数据库状态与四维世代。
- `python3 -m solarrebate route-rebate --query "..." [--at ...] [--zone ...]`：执行单次查询并输出结构化 JSON。
- `python3 -m solarrebate demo-dirty`：一键演示脏查询退化、零结果轨迹与坏行隔离。
- `python3 -m solarrebate stage / publish / restore`：直接从终端验证目录发布与回滚。
- `python3 -m solarrebate verify-receipt --receipt-id ... [--user-id ...] [--at ...]`：判定该户还能不能照原引导核账（授权过期、词义漂移、本县目录漂移、引导方案停办分别给出原因码）。
- `python3 -m solarrebate feedback --receipt-id ... [--user-id ...]`：提交绑定回执的核账反馈。
