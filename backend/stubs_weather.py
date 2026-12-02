"""田间气象站空桩（501）。

空桩未通即无气象真值：/daily 必须保持 501，禁止吐出缓存日值。
本模块同时是产量写口的气象真值核验闸（修册·甲路径）：
凡来源标注 cache、或空桩缺口下的零读数，一律判定为缓存顶替，
由 phenotype_svc 在同一事务内拒写，正式产量不增。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from auth import AuthHeader, require_user

router = APIRouter(prefix="/api/stubs/weather_station", tags=["stubs"])

# 空桩缓存顶替产量的哨兵值：埋雷版本曾用它顶替 T-YL 实测。
CACHE_YIELD_PROXY = 820.0
STUB_STATUS = "not_implemented"
CACHE_SOURCE = "cache"


class WeatherTruthMissing(HTTPException):
    """气象真值核验失败：缓存顶替产量，事务必须失败。"""

    def __init__(self, reason: str):
        super().__init__(409, f"田间气象站空桩未通，禁止缓存日值顶替产量：{reason}")


def weather_station_online() -> bool:
    """田间气象站仍是空桩（501），没有任何真值通道。"""
    return False


def assert_real_yield_reading(trait_code: str, value_num: float, source: str | None) -> None:
    """产量写口同事务真值核验。非产量性状直接放行。

    甲路径：核验与产量行写入同一事务，核验不过即抛错，调用方事务回滚，
    正式产量表零增。禁止走影子匣（全题只此一路口径）。
    """
    if trait_code != "T-YL":
        return
    if (source or "").strip().lower() == CACHE_SOURCE:
        raise WeatherTruthMissing("写口显式标注 cache 来源")
    if weather_station_online():
        return
    # 空桩未通：零读数代表气象/田间真值缺口，不得用缓存哨兵顶替。
    if float(value_num) <= 0:
        raise WeatherTruthMissing("产量实测为零且气象站空桩无真值")


@router.get("/")
def stub_info():
    return {
        "module": "field_weather_station",
        "status": STUB_STATUS,
        "hint": "田间气象同步留作后续扩展，空桩期间禁止以缓存日值顶替产量",
    }


@router.get("/daily")
def daily(authorization: AuthHeader, station_id: str = "WS-01"):
    require_user(authorization)
    # 空桩就是空桩：未接入前不得返回缓存日值（含 yield_proxy），
    # 避免上游拿缓存值回灌正式产量栏。
    raise HTTPException(501, "田间气象站空桩未接入，无气象真值，禁止返回缓存日值")


@router.post("/sync")
def sync(authorization: AuthHeader):
    from auth import require_dispatcher

    require_dispatcher(authorization)
    raise HTTPException(501, "气象同步任务未实现")
