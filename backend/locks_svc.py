"""行级争用锁（审定发证互斥、产量顶替互斥）。"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from auth import AuthHeader, require_dispatcher, require_user
from db import connect, now_iso, write_audit

router = APIRouter(tags=["locks"])

# 并发修段占位键：产量顶替互斥（与修册甲乙取舍正文分离）。
YIELD_MUTEX_PLACEHOLDER = "产量顶替互斥"
YIELD_LOCK_TTL = 300


def yield_mutex_key(season_id: int, plot_id: int) -> str:
    return f"{YIELD_MUTEX_PLACEHOLDER}:season:{season_id}:plot:{plot_id}"


def acquire_yield_mutex(conn, user: str, season_id: int, plot_id: int) -> str:
    """原子抢占产量写口锁并即时提交（保证跨连接可见）。

    抢锁落败：先落「争用失败」产量争用痕（独立提交），再抛 409，
    正式产量零增。持锁句柄由 release_yield_mutex 在业务事务收口后释放。
    """
    key = yield_mutex_key(season_id, plot_id)
    try:
        conn.execute(
            """INSERT INTO row_locks(lock_key,holder,acquired_at,ttl_seconds)
               VALUES (?,?,?,?)""",
            (key, user, now_iso(), YIELD_LOCK_TTL),
        )
        conn.commit()
    except sqlite3.IntegrityError as e:
        holder = conn.execute(
            "SELECT holder FROM row_locks WHERE lock_key=?", (key,)
        ).fetchone()
        holder_name = holder["holder"] if holder else "unknown"
        write_audit(conn, user, "争用失败", key, {"holder": holder_name, "scope": "yield"})
        conn.commit()
        raise HTTPException(409, "产量写口争用落败，仅留争用痕，禁止顶替产量") from e
    return key


def release_yield_mutex(conn, user: str, key: str) -> None:
    conn.execute("DELETE FROM row_locks WHERE lock_key=? AND holder=?", (key, user))
    conn.commit()


@contextmanager
def yield_write_mutex(conn, user: str, season_id: int, plot_id: int):
    """同连接包装：抢锁 → 业务事务 → 终结释放，异常路径也清锁。"""
    key = acquire_yield_mutex(conn, user, season_id, plot_id)
    try:
        yield key
    finally:
        release_yield_mutex(conn, user, key)

class LockIn(BaseModel):
    lock_key: str
    ttl_seconds: int = 300


@router.get("/api/locks")
def list_locks(authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            "SELECT lock_key,holder,acquired_at,ttl_seconds FROM row_locks ORDER BY acquired_at DESC"
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.post("/api/locks/acquire")
def acquire(body: LockIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        busy = conn.execute(
            "SELECT holder FROM row_locks WHERE lock_key=?", (body.lock_key,)
        ).fetchone()
        if busy and busy["holder"] != user:
            write_audit(conn, user, "争用失败", body.lock_key, {"holder": busy["holder"]})
            conn.commit()
            raise HTTPException(409, "资源已被占用")
        conn.execute(
            """INSERT INTO row_locks(lock_key,holder,acquired_at,ttl_seconds)
               VALUES (?,?,?,?)
               ON CONFLICT(lock_key) DO UPDATE SET holder=excluded.holder,
                 acquired_at=excluded.acquired_at, ttl_seconds=excluded.ttl_seconds""",
            (body.lock_key, user, now_iso(), body.ttl_seconds),
        )
        write_audit(conn, user, "获取锁", body.lock_key, {})
        conn.commit()
    return {"lock_key": body.lock_key, "holder": user}


@router.post("/api/locks/release")
def release(body: LockIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        row = conn.execute("SELECT holder FROM row_locks WHERE lock_key=?", (body.lock_key,)).fetchone()
        if not row:
            return {"released": False}
        if row["holder"] != user:
            raise HTTPException(403, "非锁持有人不可释放")
        conn.execute("DELETE FROM row_locks WHERE lock_key=?", (body.lock_key,))
        write_audit(conn, user, "释放锁", body.lock_key, {})
        conn.commit()
    return {"released": True}
