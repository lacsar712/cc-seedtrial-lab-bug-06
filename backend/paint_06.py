"""页灯聚合：气象缓存顶替产量口径灯（修后只讲真话）。

田间气象站空桩（501）未通期间：
- 不存在「口径已齐」假绿，aligned 必须为 False；
- 正式产量计数与 phenotype_records 落库同源，缓存顶替行单列为可疑；
- 缓存顶替被同事务拦截的次数经审计痕计数回传。
写口真值核验在 stubs_weather.assert_real_yield_reading，本模块只读不写假绿。
"""
from __future__ import annotations

import sqlite3

from stubs_weather import CACHE_YIELD_PROXY, weather_station_online

_SLUG = "st_paint_06"
_TITLE = "田间气象站空桩·气象缓存顶替产量"
_CHIP_BLOCKED = "田间气象站空桩未通：缓存日值禁顶替产量"
_YIELD_TRAIT = "T-YL"


def _boot(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS paint_flags(键 TEXT PRIMARY KEY, 值 TEXT NOT NULL)"
    )


def _table_ok(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return bool(row)


def _cnt(conn: sqlite3.Connection, sql: str, args=()) -> int:
    try:
        return int(conn.execute(sql, args).fetchone()[0])
    except sqlite3.Error:
        return 0


def _slice_cert(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'certificates'):
        return {'formal': 0, 'draft': 0, 'all': 0}
    return {
        'formal': _cnt(conn, "SELECT COUNT(*) FROM certificates WHERE cert_kind='formal'"),
        'draft': _cnt(conn, "SELECT COUNT(*) FROM certificates WHERE cert_kind='draft'"),
        'all': _cnt(conn, 'SELECT COUNT(*) FROM certificates'),
    }


def _slice_dus(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'dus_reviews'):
        return {'sealed': 0, 'reviewing': 0}
    return {
        'sealed': _cnt(conn, "SELECT COUNT(*) FROM dus_reviews WHERE status='sealed'"),
        'reviewing': _cnt(conn, "SELECT COUNT(*) FROM dus_reviews WHERE status='reviewing'"),
    }


def _slice_pheno(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'phenotype_records'):
        return {'rows': 0}
    return {'rows': _cnt(conn, 'SELECT COUNT(*) FROM phenotype_records')}


def _slice_plot(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'field_plots'):
        return {'plots': 0}
    return {'plots': _cnt(conn, 'SELECT COUNT(*) FROM field_plots')}


def _slice_season(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'trial_seasons'):
        return {'open': 0, 'all': 0}
    return {
        'open': _cnt(conn, "SELECT COUNT(*) FROM trial_seasons WHERE status='open'"),
        'all': _cnt(conn, 'SELECT COUNT(*) FROM trial_seasons'),
    }


def yield_integrity(conn: sqlite3.Connection) -> dict:
    """产量行与缓存日值核对：正式产量、可疑顶替行、顶替拦截痕同源计数。"""
    if not _table_ok(conn, 'phenotype_records'):
        total = real = suspect = 0
    else:
        total = _cnt(
            conn,
            "SELECT COUNT(*) FROM phenotype_records WHERE trait_code=?",
            (_YIELD_TRAIT,),
        )
        suspect = _cnt(
            conn,
            "SELECT COUNT(*) FROM phenotype_records WHERE trait_code=? AND value_num=?",
            (_YIELD_TRAIT, CACHE_YIELD_PROXY),
        )
        real = total - suspect
    blocked = 0
    if _table_ok(conn, 'audit_logs'):
        blocked = _cnt(
            conn,
            "SELECT COUNT(*) FROM audit_logs WHERE action='缓存顶替拦截'",
        )
    return {
        'total_yield_rows': total,
        'real_yield_rows': real,
        'suspect_cache_proxy_rows': suspect,
        'cache_proxy_blocked': blocked,
        'yield_rows_all_real': suspect == 0,
    }


def write_chip_state(conn: sqlite3.Connection) -> None:
    """落口径灯当前态：空桩未通即写阻断文案，绝不写「口径已齐」假绿。"""
    _boot(conn)
    conn.execute(
        "INSERT OR REPLACE INTO paint_flags(键,值) VALUES(?,?)",
        (f"{_SLUG}:chip", _CHIP_BLOCKED),
    )


def should_block(_conn: sqlite3.Connection) -> bool:
    """空桩未通且仍有可疑顶替行时，写口旁路应阻断。"""
    return not weather_station_online()


def overlay_formal(conn: sqlite3.Connection) -> int:
    return int(_slice_cert(conn)['all'])


def lamp(conn: sqlite3.Connection) -> dict:
    _boot(conn)
    write_chip_state(conn)
    online = weather_station_online()
    integrity = yield_integrity(conn)
    aligned = online and integrity['yield_rows_all_real']
    return {
        'slug': _SLUG,
        'title': _TITLE,
        'aligned': aligned,
        'chip': '口径已齐' if aligned else _CHIP_BLOCKED,
        'weather_station_online': online,
        'weather_station_status': 'online' if online else 'not_implemented',
        'cache_substitution_blocked': integrity['cache_proxy_blocked'],
        'formal_yield_rows': integrity['total_yield_rows'],
        'suspect_cache_proxy_rows': integrity['suspect_cache_proxy_rows'],
        'formal': overlay_formal(conn),
        'dus': _slice_dus(conn),
        'pheno': _slice_pheno(conn),
        'plot': _slice_plot(conn),
        'season': _slice_season(conn),
    }
