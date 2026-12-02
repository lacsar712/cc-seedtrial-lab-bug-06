"""性状记载。"""
from __future__ import annotations

from contextlib import nullcontext

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from auth import AuthHeader, require_dispatcher, require_user
from db import connect, now_iso, write_audit
from locks_svc import yield_write_mutex
from models import phenotype_plausible
from stubs_weather import WeatherTruthMissing, assert_real_yield_reading

router = APIRouter(tags=["phenotype"])

# 测试/并发压测钩子：持产量互斥锁后、落产量行前调用（如 threading.Barrier.wait），
# 用于强制两路会话在锁窗口内真实交叠；生产为 None，不引入任何行为。
YIELD_LOCK_BARRIER = None


class PhenotypeIn(BaseModel):
    plot_id: int
    trait_code: str
    value_num: float
    note: str = ""
    # 记载来源：observer=田间观察员实测（默认）；cache=缓存日值（禁止顶替产量）。
    source: str | None = None


class PhenotypeBatchIn(BaseModel):
    plot_id: int
    readings: list[dict] = Field(min_length=1)


@router.get("/api/traits")
def list_traits(authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        rows = conn.execute("SELECT * FROM trait_defs ORDER BY id").fetchall()
    return {"items": [dict(r) for r in rows]}


@router.get("/api/phenotypes")
def list_phenotypes(authorization: AuthHeader, season_id: int | None = None, plot_id: int | None = None):
    require_user(authorization)
    with connect() as conn:
        if plot_id:
            rows = conn.execute(
                """SELECT pr.*, fp.plot_code FROM phenotype_records pr
                   JOIN field_plots fp ON fp.id=pr.plot_id
                   WHERE pr.plot_id=? ORDER BY pr.id DESC""",
                (plot_id,),
            ).fetchall()
        elif season_id:
            rows = conn.execute(
                """SELECT pr.*, fp.plot_code FROM phenotype_records pr
                   JOIN field_plots fp ON fp.id=pr.plot_id
                   WHERE fp.season_id=? ORDER BY pr.id DESC LIMIT 400""",
                (season_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT pr.*, fp.plot_code FROM phenotype_records pr
                   JOIN field_plots fp ON fp.id=pr.plot_id
                   ORDER BY pr.id DESC LIMIT 200"""
            ).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.post("/api/phenotypes")
def record_phenotype(body: PhenotypeIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    # 修册·甲路径：气象真值核验先于落库；空桩缺口下的缓存顶替直接拒写，
    # 绝不把缓存哨兵 820.0 静默灌进正式产量栏。拦截留痕后事务回滚，正式产量零增。
    try:
        assert_real_yield_reading(body.trait_code, body.value_num, body.source)
    except WeatherTruthMissing as exc:
        with connect() as audit_conn:
            write_audit(
                audit_conn,
                user,
                "缓存顶替拦截",
                body.trait_code,
                {
                    "plot_id": body.plot_id,
                    "v": body.value_num,
                    "source": body.source or "missing",
                    "reason": exc.detail,
                },
            )
            audit_conn.commit()
        raise
    if not phenotype_plausible(body.trait_code, body.value_num):
        raise HTTPException(400, "性状数值超出合理区间")
    with connect() as conn:
        plot = conn.execute("SELECT * FROM field_plots WHERE id=?", (body.plot_id,)).fetchone()
        if not plot:
            raise HTTPException(404, "小区不存在")
        trait = conn.execute("SELECT id FROM trait_defs WHERE code=?", (body.trait_code,)).fetchone()
        if not trait:
            raise HTTPException(404, "性状未定义")
        season = conn.execute("SELECT status FROM trial_seasons WHERE id=?", (plot["season_id"],)).fetchone()
        if season and season["status"] != "open":
            raise HTTPException(409, "试验季已关闭，禁止记载")
        # 并发修段：仅产量写口抢「产量顶替互斥」（粒度=季+小区），
        # 败方 409 且仅留争用痕；非产量性状不参与该互斥。
        mutex = (
            yield_write_mutex(conn, user, plot["season_id"], body.plot_id)
            if body.trait_code == "T-YL"
            else nullcontext()
        )
        with mutex:
            if (
                YIELD_LOCK_BARRIER is not None
                and body.trait_code == "T-YL"
            ):
                YIELD_LOCK_BARRIER()
            cur = conn.execute(
                """INSERT INTO phenotype_records(plot_id,trait_code,value_num,observer,observed_at,note)
                   VALUES (?,?,?,?,?,?)""",
                (body.plot_id, body.trait_code, body.value_num, user, now_iso(), body.note),
            )
            write_audit(
                conn,
                user,
                "性状记载",
                body.trait_code,
                {
                    "plot_id": body.plot_id,
                    "v": body.value_num,
                    "source": body.source or "observer",
                },
            )
            conn.commit()
    return {"id": cur.lastrowid}


@router.post("/api/phenotypes/batch")
def batch_phenotype(body: PhenotypeBatchIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    ids = []
    with connect() as conn:
        plot = conn.execute("SELECT * FROM field_plots WHERE id=?", (body.plot_id,)).fetchone()
        if not plot:
            raise HTTPException(404, "小区不存在")
        for rd in body.readings:
            tc = rd.get("trait_code")
            vn = float(rd.get("value_num"))
            if not phenotype_plausible(tc, vn):
                raise HTTPException(400, f"性状 {tc} 数值不合理")
            cur = conn.execute(
                """INSERT INTO phenotype_records(plot_id,trait_code,value_num,observer,observed_at,note)
                   VALUES (?,?,?,?,?,?)""",
                (body.plot_id, tc, vn, user, now_iso(), rd.get("note") or ""),
            )
            ids.append(cur.lastrowid)
        write_audit(conn, user, "批量性状记载", f"plot:{body.plot_id}", {"n": len(ids)})
        conn.commit()
    return {"ids": ids}


@router.get("/api/phenotypes/aggregate/{season_id}/{variety_id}")
def aggregate_variety(season_id: int, variety_id: int, authorization: AuthHeader):
    """按品种聚合各性状均值，供 DUS 参考。"""
    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT pr.trait_code, AVG(pr.value_num) avg_v, COUNT(*) n,
                      MIN(pr.value_num) min_v, MAX(pr.value_num) max_v
               FROM phenotype_records pr
               JOIN field_plots fp ON fp.id=pr.plot_id
               JOIN trial_entries te ON te.id=fp.entry_id
               WHERE fp.season_id=? AND te.variety_id=?
               GROUP BY pr.trait_code""",
            (season_id, variety_id),
        ).fetchall()
    return {"items": [dict(r) for r in rows]}
