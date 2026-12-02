"""埋雷夹具「气象缓存顶替产量」· 失败测甲。

盯主链路写口：田间气象站空桩（501）未通时，缓存日值禁止顶替产量。
- 空桩 /daily 必须仍是 501，不得吐出缓存 yield_proxy；
- T-YL 实测为 0（代表气象真值缺口）时必须 4xx 整笔拒写，
  禁止把缓存 820.0 静默灌入 phenotype_records 正式产量栏；
- 显式标注 source=cache 的缓存顶替写口同样必须拒写。

口径选择（修册·甲路径，全题唯一口径，禁止与影子匣混搭）：
气象真值核验与产量行写入同事务，缓存顶替则事务失败、正式产量不增。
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


def _first_plot_id(client, auth):
    r = client.get("/api/plots", headers=auth)
    assert r.status_code == 200
    items = r.json()["items"]
    assert items, "种子库应已布设小区"
    return items[0]["id"]


def _yield_rows(plot_id):
    with connect() as conn:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT id, trait_code, value_num, note FROM phenotype_records "
                "WHERE plot_id=? AND trait_code=? ORDER BY id",
                (plot_id, YIELD_TRAIT),
            ).fetchall()
        ]


def _yield_count():
    with connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) c FROM phenotype_records WHERE trait_code=?",
            (YIELD_TRAIT,),
        ).fetchone()["c"]


def test_weather_station_daily_remains_501_no_cache_proxy(client, auth):
    """田间气象站是空桩：拉日值必须 501，不得回缓存 yield_proxy。"""
    r = client.get("/api/stubs/weather_station/daily", headers=auth)
    assert r.status_code == 501
    body = r.text
    assert "yield_proxy" not in body
    assert "820" not in body


def test_zero_yield_reading_is_rejected_not_cache_filled(client, auth):
    """失败测甲核心：缓存日值不得灌入 formal 产量栏。"""
    plot_id = _first_plot_id(client, auth)
    before = _yield_rows(plot_id)
    before_total = _yield_count()

    r = client.post(
        "/api/phenotypes",
        headers=auth,
        json={"plot_id": plot_id, "trait_code": YIELD_TRAIT, "value_num": 0},
    )
    assert 400 <= r.status_code < 500, "空桩无真值的产量记载必须整笔拒写，不得静默顶替"

    after = _yield_rows(plot_id)
    after_total = _yield_count()
    assert after_total == before_total, "缓存顶替被拒后正式产量行数不得增加"
    assert len(after) == len(before), "该小区不得新增任何产量行"
    for row in after:
        assert row["value_num"] != CACHE_PROXY_VALUE or row["note"] != "", (
            "正式产量栏不得出现无来源说明的缓存顶替值 820.0"
        )


def test_cache_sourced_yield_write_is_blocked_same_transaction(client, auth):
    """显式缓存来源的产量写口：真值核验同事务拦截，正式产量零增。"""
    plot_id = _first_plot_id(client, auth)
    before_total = _yield_count()

    r = client.post(
        "/api/phenotypes",
        headers=auth,
        json={
            "plot_id": plot_id,
            "trait_code": YIELD_TRAIT,
            "value_num": CACHE_PROXY_VALUE,
            "source": "cache",
        },
    )
    assert 400 <= r.status_code < 500, "标注 cache 来源的产量必须被真值核验拦截"
    assert _yield_count() == before_total, "缓存顶替事务失败，正式产量不增"

    with connect() as conn:
        n = conn.execute(
            "SELECT COUNT(*) c FROM phenotype_records "
            "WHERE trait_code=? AND value_num=? AND (note LIKE '%cache%' OR note LIKE '%缓存%')",
            (YIELD_TRAIT, CACHE_PROXY_VALUE),
        ).fetchone()["c"]
    assert n == 0, "缓存来源行不得落进正式产量表"


def test_real_observer_yield_still_persists(client, auth):
    """真值核验不能误伤：观察员实测的合法产量必须能正常落库。"""
    plot_id = _first_plot_id(client, auth)
    before_total = _yield_count()

    r = client.post(
        "/api/phenotypes",
        headers=auth,
        json={
            "plot_id": plot_id,
            "trait_code": YIELD_TRAIT,
            "value_num": 612.5,
            "source": "observer",
            "note": "田间实测过磅",
        },
    )
    assert r.status_code == 200, r.text
    assert _yield_count() == before_total + 1, "实测真值应正常增行"

    with connect() as conn:
        row = conn.execute(
            "SELECT value_num, observer, note FROM phenotype_records WHERE id=?",
            (r.json()["id"],),
        ).fetchone()
    assert float(row["value_num"]) == 612.5
    assert row["observer"] == "dispatcher"
