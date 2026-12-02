"""埋雷夹具「气象缓存顶替产量」· 失败测乙（假绿灯）。

盯审定总览页：空桩未通、产量写口被缓存顶替污染时，总览不得把顶替产量
映成「实测齐套」假绿。假绿来自独立的报表/总览服务（paint_06/dashboard），
与写口（phenotype）、空桩（stubs_weather）分属不同服务，本文件只盯报表口径，
禁止靠单点注释救齐三红。
"""
from __future__ import annotations

import os
import sys

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + "/backend"
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from db import connect  # noqa: E402

YIELD_TRAIT = "T-YL"
CACHE_PROXY_VALUE = 820.0


def _open_plot(client, auth):
    r = client.get("/api/plots", headers=auth)
    assert r.status_code == 200
    return r.json()["items"][0]


def test_overview_lamp_not_always_green(client, auth):
    """总览口径灯不得恒真：空桩未通时必须明确暴露缺口。"""
    r = client.get("/api/dashboard/overview", headers=auth)
    assert r.status_code == 200
    chip = r.json()["paint_chip"]
    assert chip["aligned"] is False, "田间气象站空桩未通，口径灯不得报齐套"
    assert chip["chip"] != "口径已齐", "写口存在缓存顶替风险时不得显示假绿"
    assert chip["weather_station_online"] is False
    assert "田间气象站空桩" in chip["chip"]


def test_overview_reflects_blocked_cache_substitution(client, auth):
    """顶替被同事务拦截后，总览应显示正式产量零增、顶替被阻断，而非齐套。"""
    plot = _open_plot(client, auth)
    blocked = client.post(
        "/api/phenotypes",
        headers=auth,
        json={"plot_id": plot["id"], "trait_code": YIELD_TRAIT, "value_num": 0},
    )
    assert 400 <= blocked.status_code < 500

    ov = client.get("/api/dashboard/overview", headers=auth).json()
    chip = ov["paint_chip"]
    assert chip["cache_substitution_blocked"] >= 1, "总览要读得到缓存顶替被拦的次数"
    assert chip["formal_yield_rows"] >= 0
    with connect() as conn:
        real_n = conn.execute(
            "SELECT COUNT(*) c FROM phenotype_records WHERE trait_code=?",
            (YIELD_TRAIT,),
        ).fetchone()["c"]
    assert chip["formal_yield_rows"] == real_n, "总览正式产量计数必须与落库同源"
    assert chip["aligned"] is False


def test_overview_title_names_field_weather_station_stub(client, auth):
    """灯名必须点名田间气象站空桩，不得用模糊口径掩盖。"""
    ov = client.get("/api/dashboard/overview", headers=auth).json()
    title = ov.get("paint_title", "")
    assert "田间气象站空桩" in title


def test_yield_ledger_distinguishes_real_from_cache_proxy(client, auth):
    """报表服务的产量台账要能识别缓存顶替值，不得把 820.0 顶替行算成实测齐套。"""
    plot = _open_plot(client, auth)
    # 实测真值一行
    ok = client.post(
        "/api/phenotypes",
        headers=auth,
        json={
            "plot_id": plot["id"],
            "trait_code": YIELD_TRAIT,
            "value_num": 605.0,
            "source": "observer",
            "note": "实测",
        },
    )
    assert ok.status_code == 200
    # 缓存顶替必须被拦
    bad = client.post(
        "/api/phenotypes",
        headers=auth,
        json={"plot_id": plot["id"], "trait_code": YIELD_TRAIT, "value_num": 0},
    )
    assert 400 <= bad.status_code < 500

    ledger = client.get(
        f"/api/reports/season/{plot['season_id']}/yield_integrity", headers=auth
    )
    assert ledger.status_code == 200
    body = ledger.json()
    assert body["weather_station_status"] == "not_implemented"
    assert body["cache_proxy_blocked"] >= 1
    assert body["yield_rows_all_real"] is True
    with connect() as conn:
        proxy_n = conn.execute(
            "SELECT COUNT(*) c FROM phenotype_records "
            "WHERE trait_code=? AND value_num=?",
            (YIELD_TRAIT, CACHE_PROXY_VALUE),
        ).fetchone()["c"]
    # 种子库若有 820 顶替行，台账必须把它们标成可疑而非实测
    assert body["suspect_cache_proxy_rows"] == proxy_n
    assert body["real_yield_rows"] == body["total_yield_rows"] - proxy_n
