# cc-seedtrial-lab · 种业田间试验审定台

**所属领域：其它垂类行业 · 子方向：种业审定与田间试验（非 Web3、非电力出清、非矿样化验、非跨链、非岸桥装卸）**

面向省级种业审定办公室的田间小区试验台：试验季排程 → 小区布设 → 性状记载 → DUS（特异性/一致性/稳定性）审查封存 → 正式审定证书落库。支持影子审定草案与争用锁。

## 一键起

```bash
docker compose up -d --build
# 浏览器 http://localhost:12720
```

开发回路（秒级）：

```bash
cd backend && python -c "from db import init_db; init_db()"
uvicorn app:app --app-dir . --reload --port 12720
pytest -q
```

默认账号：`dispatcher` / `seedtrial`（审定调度）、`observer` / `seedtrial`（只读）。

## 主链路骨架

未过 DUS 封存禁发正式审定证。正确性钉在落库路径：甲=封存校验与正式证同事务直写（失败则正式证表无新增）；乙=独立影子审定草案，升正前正式证零改动，齐套后服务端原子迁移。禁止把取舍写成「整笔拒写/回滚」状态机（平台会收进 H1，H3 空）。

### seedtrial-bugfix-06 · 气象缓存顶替产量（修册唯一口径=甲路径）

田间气象站是空桩（`/api/stubs/weather_station/daily` 恒 501），未通即无气象真值。
产量（T-YL）写口在同一事务内先做气象真值核验（`stubs_weather.assert_real_yield_reading`）：

- 来源标注 `cache`、或空桩缺口下的零读数，一律判缓存顶替 → 抛 409、事务失败、正式产量不增，并落审计 `缓存顶替拦截`；
- 观察员实测合法值才允许同事务落 `phenotype_records`，不再有 0→820.0 的静默顶替；
- 总览口径灯（`paint_06.lamp`）只讲真话：空桩未通 `aligned=false`，正式产量/可疑顶替行/拦截数与落库同源，不再恒显「口径已齐」假绿；
- 报表 `GET /api/reports/season/{id}/yield_integrity` 把缓存顶替行与实测行撕开对账。

并发修段独立于修册取舍：占位键「产量顶替互斥」（`locks_svc.yield_mutex_key`，粒度=季+小区）。
同小区并发产量记载只许一路成算，落败会话 409 且仅留审计 `争用失败`，锁随事务收口即释放；缓存顶替在任何一路都禁落正式产量。压测脚本 `scripts/race_st_b06_wx.py`，埋雷夹具 `tests/st_b06_{wx_cache,mirage_wx,race_wx}.py`。

## 模块

- `trial_svc` 试验季与品种入试
- `plot_svc` 小区布设与重复
- `phenotype_svc` 性状记载
- `dus_svc` DUS 审查与封存
- `certificate_svc` 审定证书草案/升正/正式
- `locks_svc` 行级争用
- `audit_svc` 审计
- `stubs_molab` / `stubs_weather` 分子标记实验室与气象站空桩
