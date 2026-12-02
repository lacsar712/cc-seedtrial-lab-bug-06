#!/usr/bin/env python3
"""并发双请求脚本 race_st_b06_wx。

主链路「气象缓存顶替产量」并发段验证（编号 seedtrial-bugfix-06）：
1. 田间气象站空桩 /daily 必须 501，不吐缓存 yield_proxy；
2. 缓存来源/零读数产量写口两路并发皆被同事务拦截，正式产量零增；
3. 同小区两路实测并发抢「产量顶替互斥」，只许一路 200、一路 409，
   落败会话仅留产量争用痕（audit action=争用失败）。

用法：
  python scripts/race_st_b06_wx.py
脚本自带临时库与 uvicorn 服务，跑完即销毁，不碰现网 data/seedtrial.db。
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

# 隔离环境：临时库 + 独立静态目录，必须在 import 业务模块前设置。
_TMP = tempfile.mkdtemp(prefix="race_st_b06_wx_")
os.environ["SEEDTRIAL_DB"] = str(Path(_TMP) / "race.db")
os.environ["SEEDTRIAL_STATIC"] = str(ROOT / "frontend")

import httpx  # noqa: E402
import uvicorn  # noqa: E402

import db as dbmod  # noqa: E402
import phenotype_svc  # noqa: E402
from app import app  # noqa: E402

PORT = 12799
BASE = f"http://127.0.0.1:{PORT}"
YIELD_TRAIT = "T-YL"
MUTEX_PLACEHOLDER = "产量顶替互斥"


def _login(client: httpx.Client, username: str = "dispatcher", password: str = "seedtrial") -> str:
    r = client.post(f"{BASE}/api/auth/login", json={"username": username, "password": password})
    r.raise_for_status()
    return r.json()["token"]


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _yield_count(plot_id: int) -> int:
    with dbmod.connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) c FROM phenotype_records WHERE plot_id=? AND trait_code=?",
            (plot_id, YIELD_TRAIT),
        ).fetchone()["c"]


def _contention_audits() -> list[dict]:
    with dbmod.connect() as conn:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT actor, action, target FROM audit_logs WHERE action='争用失败' ORDER BY id"
            ).fetchall()
        ]


def main() -> int:
    dbmod.DB_PATH = Path(os.environ["SEEDTRIAL_DB"])
    dbmod.init_db(force=True)

    config = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(50):
        try:
            if httpx.get(f"{BASE}/api/health", timeout=1).status_code == 200:
                break
        except httpx.TransportError:
            time.sleep(0.1)

    failures: list[str] = []
    try:
        with httpx.Client(timeout=10) as client:
            token = _login(client)
            h = _headers(token)

            # --- 检查 1：空桩 501，无缓存 yield_proxy ---
            r = client.get(f"{BASE}/api/stubs/weather_station/daily", headers=h)
            if r.status_code != 501 or "yield_proxy" in r.text or "820" in r.text:
                failures.append(f"空桩日值应 501 且无缓存值，实际 {r.status_code} {r.text}")
            else:
                print("[1] 气象站空桩 /daily = 501，无缓存顶替值 OK")

            plots = client.get(f"{BASE}/api/plots", headers=h).json()["items"]
            plot_id = plots[0]["id"]

            # --- 检查 2：缓存顶替两路并发皆拒，正式产量零增 ---
            before = _yield_count(plot_id)
            payloads = [
                {"plot_id": plot_id, "trait_code": YIELD_TRAIT, "value_num": 0},
                {"plot_id": plot_id, "trait_code": YIELD_TRAIT, "value_num": 820.0, "source": "cache"},
            ]

            def _post(payload: dict) -> int:
                with httpx.Client(timeout=10) as c:
                    return c.post(f"{BASE}/api/phenotypes", headers=h, json=payload).status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                codes = list(pool.map(_post, payloads))
            if not all(400 <= c < 500 for c in codes) or _yield_count(plot_id) != before:
                failures.append(f"缓存顶替并发应双拒且零增，codes={codes}")
            else:
                print(f"[2] 缓存顶替两路并发皆拦截 codes={codes}，正式产量零增 OK")

            # --- 检查 3：实测并发抢产量顶替互斥，一成一败 ---
            held = threading.Event()
            attempted = threading.Event()

            def _hook() -> None:
                held.set()
                if not attempted.wait(timeout=5):
                    raise RuntimeError("第二路未在锁窗口内争用")

            phenotype_svc.YIELD_LOCK_BARRIER = _hook
            start = threading.Barrier(2)
            before = _yield_count(plot_id)

            def _race(value: float, wait_held: bool) -> int:
                with httpx.Client(timeout=10) as c:
                    start.wait()
                    if wait_held and not held.wait(timeout=5):
                        raise RuntimeError("第一路未持锁")
                    code = c.post(
                        f"{BASE}/api/phenotypes",
                        headers=h,
                        json={
                            "plot_id": plot_id,
                            "trait_code": YIELD_TRAIT,
                            "value_num": value,
                            "source": "observer",
                        },
                    ).status_code
                    if wait_held:
                        attempted.set()
                    return code

            with ThreadPoolExecutor(max_workers=2) as pool:
                futs = [
                    pool.submit(_race, 611.0, False),
                    pool.submit(_race, 622.0, True),
                ]
                race_codes = sorted(f.result() for f in futs)
            phenotype_svc.YIELD_LOCK_BARRIER = None

            audits = _contention_audits()
            mutex_ok = (
                race_codes == [200, 409]
                and _yield_count(plot_id) == before + 1
                and any(MUTEX_PLACEHOLDER in a["target"] for a in audits)
            )
            if not mutex_ok:
                failures.append(
                    f"互斥应[200,409]、增一行、留争用痕，实际 codes={race_codes} audits={audits}"
                )
            else:
                print(f"[3] 实测并发抢「{MUTEX_PLACEHOLDER}」codes={race_codes}，争用痕已留 OK")
    finally:
        phenotype_svc.YIELD_LOCK_BARRIER = None
        server.should_exit = True
        thread.join(timeout=5)

    if failures:
        print("\nRACE FAILED:")
        for f in failures:
            print(" -", f)
        return 1
    print("\nRACE PASSED: 空桩不吐缓存、缓存禁顶替、产量顶替互斥收口。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
