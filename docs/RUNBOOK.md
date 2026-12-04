# 户用光伏余电结算入口实验运行与验收手册

## 1. 本地直接运行（零装包）

```bash
PYTHONPATH=src python3 -m solarrebate init-db --force
PYTHONPATH=src python3 -m solarrebate status
PYTHONPATH=src python3 -m solarrebate route-rebate --query "屋顶卖电核对 余电" --at "2026-12-02T10:00:00Z"
PYTHONPATH=src python3 -m solarrebate demo-dirty
```

## 2. 本地测试验证

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
pytest -q
```

## 3. 容器化启动与重启持久化检查

```bash
docker compose up -d --build
curl -s http://127.0.0.1:18251/healthz
curl -s http://127.0.0.1:18251/routes
docker compose restart
curl -s http://127.0.0.1:18251/api/v1/editions
docker compose down -v --remove-orphans
```

## 4. 常见问题排查

- **409 冲突（目录发布或回滚失败）**：先请求 `GET /api/v1/editions` 获取最新 `catalog` 世代号，再填入 `expected_generation`。
- **409 回执失效（反馈被拒）**：按 `GET /api/v1/receipts/<id>` 返回的 `mismatched_slots` 定位：`lexicon` 表示该户查询实际采用的词义被改写，`catalog` 表示本县同类方案内容已变更，`restriction` 表示引导方案被停办或过期；确需最新引导时重新调用 `/api/v1/rebates` 获取新回执。他县调价、他类方案与无关词典变更不会使回执失效。
- **403 越权核账**：核账授权已过期或被撤销，需先通过 `POST /api/v1/grants` 续期授权窗 `[win_start, win_end)` 后再核验。
- **SQLite 路径覆盖**：通过环境变量 `SOLARREBATE_DB_PATH` 或命令行 `--db` 指定独立数据文件路径。

## 5. 核账核验演示

```bash
# 农户查询拿到引导与回执（回执含核账县域与当时采用的词义）
PYTHONPATH=src python3 -m solarrebate route-rebate --query "屋顶卖电核对 余电" --zone "鲁南农网" --at "2026-12-02T10:00:00Z"

# 凭回执继续核账：判定该户还能不能照原引导核账
PYTHONPATH=src python3 -m solarrebate verify-receipt --receipt-id SPL-XXXXXXXXXXXX --user-id farmer-01 --at "2026-12-04T09:00:00Z"
```
