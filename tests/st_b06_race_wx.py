"""埋雷夹具「气象缓存顶替产量」· 争用失败测（并发修段）。

占位键：「产量顶替互斥」。两路并发抢同一小区的产量写口时：
- 最多一路成算，落败会话仅留产量争用痕（审计 action=争用失败）；
- 缓存顶替在任何一路都禁止落正式产量。
本段只验互斥，不写修册甲乙取舍正文。
"""
from __future__ import annotations

import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + "/backend"
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
import phenotype_svc  # noqa: E402
from db import connect, now_iso, sha_password  # noqa: E402

YIELD_TRAIT = "T-YL"
MUTEX_PLACEHOLDER = "产量顶替互斥"


def _make_dispatcher(username: str) -> str:
    with connect() as conn:
        conn.execute(
            "INSERT INTO users(username,password_hash,display_name,role) VALUES(?,?,?,?)",
            (username, sha_password("seedtrial"), f"{username}显示", "dispatcher"),
        )
        conn.commit()
    c = TestClient(appmod.app)
    r = c.post("/api/auth/login", json={"username": username, "password": "seedtrial"})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _plot(client, auth):
    r = client.get("/api/plots", headers=auth)
    assert r.status_code == 200
    return r.json()["items"][0]


def _yield_count(plot_id):
    with connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) c FROM phenotype_records WHERE plot_id=? AND trait_code=?",
            (plot_id, YIELD_TRAIT),
        ).fetchone()["c"]


def _contention_audits():
    with connect() as conn:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT actor, action, target FROM audit_logs WHERE action='争用失败' ORDER BY id"
            ).fetchall()
        ]


def _fire_concurrent(payload_a, payload_b, lock_dance=False):
    """两路并发打同一产量写口。

    lock_dance=True 时用 Event 强制锁窗口交叠：
    甲路立即发请求（必然先抢到锁），持锁钩子置 held 并等 attempted；
    乙路先等 held，确认甲路持锁后才发请求（必然抢锁落败 409），
    响应后置 attempted 放行甲路。避免 SQLite 串行写下的时序侥幸与屏障死锁。
    """
    token_a = _make_dispatcher("disp_alpha")
    token_b = _make_dispatcher("disp_beta")
    outer = threading.Barrier(2)
    held = threading.Event()
    attempted = threading.Event()
    results = []

    if lock_dance:
        def _hook():
            held.set()
            assert attempted.wait(timeout=5), "乙路未在锁窗口内发起争用"

        phenotype_svc.YIELD_LOCK_BARRIER = _hook

    def _fire(token, payload, wait_held=False):
        client = TestClient(appmod.app)
        outer.wait()
        if wait_held:
            assert held.wait(timeout=5), "甲路未持有产量互斥锁"
        r = client.post("/api/phenotypes", headers={"Authorization": f"Bearer {token}"}, json=payload)
        if wait_held:
            attempted.set()
        return r.status_code, r.text

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = [
                pool.submit(_fire, token_a, payload_a, False),
                pool.submit(_fire, token_b, payload_b, lock_dance),
            ]
            for f in futs:
                results.append(f.result())
    finally:
        phenotype_svc.YIELD_LOCK_BARRIER = None
    return results, token_a, token_b


def test_two_sessions_race_yield_port_only_one_wins(client, auth):
    """无锁双成算必须收口：同小区并发实测产量，只许一路 200。"""
    plot = _plot(client, auth)
    before = _yield_count(plot["id"])
    base = {"plot_id": plot["id"], "trait_code": YIELD_TRAIT, "source": "observer"}
    results, token_a, token_b = _fire_concurrent(
        {**base, "value_num": 611.0, "note": "甲路实测"},
        {**base, "value_num": 622.0, "note": "乙路实测"},
        lock_dance=True,
    )
    statuses = sorted(s for s, _ in results)
    assert len(results) == 2
    assert statuses == [200, 409], f"须一路成算(200)一路争用落败(409)，实际 {statuses}"
    assert _yield_count(plot["id"]) == before + 1, "正式产量只许增一行"

    audits = _contention_audits()
    assert len(audits) >= 1, "落败会话必须留产量争用痕"
    latest = audits[-1]
    assert MUTEX_PLACEHOLDER in latest["target"], "争用痕必须挂占位键「产量顶替互斥」"
    assert latest["actor"] in ("disp_alpha", "disp_beta")

    # 争用结束后锁不得长期卡死写口
    locks = client.get("/api/locks", headers=auth).json()["items"]
    stuck = [l for l in locks if MUTEX_PLACEHOLDER in l["lock_key"]]
    assert stuck == [], "产量顶替互斥锁应在事务收口后释放，不得残留"


def test_race_with_cache_proxy_both_paths_blocked(client, auth):
    """并发两路都走缓存顶替：真值核验独立于互斥，两路皆禁落库。"""
    plot = _plot(client, auth)
    before = _yield_count(plot["id"])
    base = {"plot_id": plot["id"], "trait_code": YIELD_TRAIT}
    results, _, _ = _fire_concurrent(
        {**base, "value_num": 0},
        {**base, "value_num": 820.0, "source": "cache"},
    )
    for status, text in results:
        assert 400 <= status < 500, f"缓存顶替并发也必须拦截：{status} {text}"
    assert _yield_count(plot["id"]) == before, "缓存禁顶替产量，正式产量零增"
    with connect() as conn:
        n = conn.execute(
            "SELECT COUNT(*) c FROM phenotype_records "
            "WHERE plot_id=? AND trait_code='T-YL' AND value_num=820.0",
            (plot["id"],),
        ).fetchone()["c"]
    assert n == 0


def test_mutex_key_is_scoped_per_plot_and_season(client, auth):
    """互斥粒度：不同小区互不阻塞，同小区串行不互伤。"""
    r = client.get("/api/plots", headers=auth)
    plots = r.json()["items"]
    assert len(plots) >= 2
    p1, p2 = plots[0]["id"], plots[1]["id"]
    a = client.post(
        "/api/phenotypes",
        headers=auth,
        json={"plot_id": p1, "trait_code": YIELD_TRAIT, "value_num": 601.0, "source": "observer"},
    )
    b = client.post(
        "/api/phenotypes",
        headers=auth,
        json={"plot_id": p2, "trait_code": YIELD_TRAIT, "value_num": 602.0, "source": "observer"},
    )
    assert a.status_code == 200, a.text
    assert b.status_code == 200, b.text

    # 同小区串行第二笔实测仍应成功（锁已释放）
    c = client.post(
        "/api/phenotypes",
        headers=auth,
        json={"plot_id": p1, "trait_code": YIELD_TRAIT, "value_num": 603.0, "source": "observer"},
    )
    assert c.status_code == 200, c.text
