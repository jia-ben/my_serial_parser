"""SQLite 持久化层（schema v4）。

分层后的批次同时记录：
- format_id / format_version：日志格式适配器（wzl_can_txt / vector_asc / serial_demo_text ...）
- protocol_id / protocol_version：应用协议解析器（demo_can / serial_demo ...）

表结构采用「公共列 + extra_json」：
- frames：原始记录（格式适配器产出），公共列 + extra_json（如 CAN 的 ID/帧格式/帧类型/长度）。
- protocol_frames：协议组帧结果（协议解析器产出），公共列 + extra_json（如 CAN 的基址ID）。

工具尚未发布：不做旧 schema 迁移；发现旧版本数据库时直接丢弃旧表并按新 schema 重建。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .models import BatchInfo, ProtocolFrame, RawRecord

DB_PATH = str(Path(__file__).resolve().parent.parent / "can_frames.db")

SCHEMA_VERSION = 4

_CREATE_FRAMES = """
CREATE TABLE IF NOT EXISTS frames (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL REFERENCES import_batch(batch_id) ON DELETE CASCADE,
    row_no INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    timestamp TEXT NOT NULL,
    time_s REAL,
    channel TEXT NOT NULL DEFAULT '',
    direction TEXT NOT NULL DEFAULT '',
    data TEXT NOT NULL,
    extra_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(batch_id, row_no)
)
"""

_CREATE_PROTOCOL_FRAMES = """
CREATE TABLE IF NOT EXISTS protocol_frames (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL REFERENCES import_batch(batch_id) ON DELETE CASCADE,
    channel TEXT NOT NULL DEFAULT '',
    group_name TEXT NOT NULL,
    start_ts TEXT,
    end_ts TEXT,
    start_time REAL,
    end_time REAL,
    complete INTEGER NOT NULL,
    reason TEXT,
    raw_hex TEXT,
    frame_count INTEGER,
    extra_json TEXT NOT NULL DEFAULT '{}'
)
"""


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _drop_old_schema_if_any(conn: sqlite3.Connection) -> None:
    """工具未发布：旧 schema 不做迁移，直接删除旧表重建，避免半兼容状态。"""
    old_tables = [t for t in ("protocol_frames", "frames", "import_batch") if _table_exists(conn, t)]
    if not old_tables:
        return
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version == SCHEMA_VERSION:
        return
    # 旧版本（v1/v2/v3 或更早开发库）：旧表直接丢弃。
    conn.execute("PRAGMA foreign_keys=OFF")
    for t in ("protocol_frames", "frames", "import_batch"):
        conn.execute(f'DROP TABLE IF EXISTS "{t}"')
    conn.commit()
    conn.execute("PRAGMA foreign_keys=ON")


def init_db() -> None:
    conn = _conn()
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        _drop_old_schema_if_any(conn)
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS import_batch (
                batch_id INTEGER PRIMARY KEY AUTOINCREMENT,
                import_time TEXT NOT NULL,
                source_file TEXT NOT NULL,
                source_text TEXT NOT NULL,
                encoding TEXT NOT NULL DEFAULT '',
                format_id TEXT NOT NULL DEFAULT '',
                format_version TEXT NOT NULL DEFAULT '',
                protocol_id TEXT NOT NULL,
                protocol_version TEXT NOT NULL DEFAULT '',
                record_count INTEGER NOT NULL DEFAULT 0,
                message_count INTEGER NOT NULL DEFAULT 0,
                skipped_count INTEGER NOT NULL DEFAULT 0,
                warnings_text TEXT NOT NULL DEFAULT ''
            );
            """
            + _CREATE_FRAMES
            + """;
            CREATE INDEX IF NOT EXISTS idx_frames_batch_channel
                ON frames(batch_id, channel, row_no);
            """
            + _CREATE_PROTOCOL_FRAMES
            + """;
            CREATE INDEX IF NOT EXISTS idx_proto_batch_channel
                ON protocol_frames(batch_id, channel, start_time);
            """
        )
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        conn.commit()
    finally:
        conn.close()


# ----------------------------------------------------------------------
# 写入
# ----------------------------------------------------------------------
def _extra_json(extra: Optional[Dict[str, Any]]) -> str:
    if not extra:
        return "{}"
    return json.dumps({str(k): str(v) for k, v in extra.items()},
                      ensure_ascii=False, separators=(",", ":"))


def _load_extra(text: Optional[str]) -> Dict[str, str]:
    if not text:
        return {}
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    return {str(k): v for k, v in value.items()}


def _insert_records(conn: sqlite3.Connection, batch_id: int, records: Sequence[RawRecord]) -> None:
    conn.executemany(
        "INSERT INTO frames (batch_id, row_no, seq, timestamp, time_s, channel, direction, "
        "data, extra_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                batch_id, r.row_no, r.seq, r.timestamp, r.time_s, r.channel, r.direction,
                r.data_hex, _extra_json(r.extra),
            )
            for r in records
        ],
    )


def _insert_protocol_frames(conn: sqlite3.Connection, batch_id: int,
                            proto_frames: Sequence[ProtocolFrame]) -> None:
    rows = []
    for pf in proto_frames:
        rows.append((
            batch_id, pf.channel, pf.group_name,
            pf.start_ts, pf.end_ts, pf.start_time, pf.end_time,
            1 if pf.complete else 0, pf.reason, pf.raw_hex, len(pf.frames),
            _extra_json(pf.extra),
        ))
    conn.executemany(
        "INSERT INTO protocol_frames (batch_id, channel, group_name, start_ts, end_ts, "
        "start_time, end_time, complete, reason, raw_hex, frame_count, extra_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )


def _warnings_text(warnings: Sequence[str]) -> str:
    return "\n".join(warnings)[:20000]


def create_batch(*, source_file: str, source_text: str, encoding: str,
                 format_id: str, format_version: str,
                 protocol_id: str, protocol_version: str,
                 records: Sequence[RawRecord], proto_frames: Sequence[ProtocolFrame],
                 skipped_count: int = 0, warnings: Sequence[str] = ()) -> int:
    """原子创建批次并写入派生数据，返回 batch_id。"""
    if not records:
        raise ValueError("没有可入库的原始记录")
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur = conn.execute(
            "INSERT INTO import_batch (import_time, source_file, source_text, encoding, "
            "format_id, format_version, protocol_id, protocol_version, "
            "record_count, message_count, skipped_count, warnings_text) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (now, source_file, source_text, encoding,
             format_id, format_version, protocol_id, protocol_version,
             len(records), len(proto_frames), skipped_count, _warnings_text(warnings)),
        )
        batch_id = int(cur.lastrowid)
        _insert_records(conn, batch_id, records)
        _insert_protocol_frames(conn, batch_id, proto_frames)
        conn.commit()
        return batch_id
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def replace_batch_protocol(batch_id: int, *, protocol_id: str, protocol_version: str,
                           proto_frames: Sequence[ProtocolFrame]) -> None:
    """改选协议：只替换协议帧结果与协议 id/版本；原始记录（格式适配器产出）保持不变。"""
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        exists = conn.execute(
            "SELECT 1 FROM import_batch WHERE batch_id=?", (batch_id,)
        ).fetchone()
        if exists is None:
            raise ValueError(f"批次 {batch_id} 不存在")
        conn.execute("DELETE FROM protocol_frames WHERE batch_id=?", (batch_id,))
        _insert_protocol_frames(conn, batch_id, proto_frames)
        conn.execute(
            "UPDATE import_batch SET protocol_id=?, protocol_version=?, message_count=? "
            "WHERE batch_id=?",
            (protocol_id, protocol_version, len(proto_frames), batch_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def delete_batch(batch_id: int) -> bool:
    """删除批次及其原始帧、协议帧（外键级联 + 显式删除双保险）。"""
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM protocol_frames WHERE batch_id=?", (batch_id,))
        conn.execute("DELETE FROM frames WHERE batch_id=?", (batch_id,))
        cur = conn.execute("DELETE FROM import_batch WHERE batch_id=?", (batch_id,))
        conn.commit()
        return cur.rowcount > 0
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ----------------------------------------------------------------------
# 读取
# ----------------------------------------------------------------------
_BATCH_SUMMARY_COLS = (
    "batch_id, import_time, source_file, format_id, format_version, "
    "protocol_id, protocol_version, record_count, message_count, skipped_count"
)


def list_batches() -> List[BatchInfo]:
    """按导入顺序倒序（最新在前）。不读取 source_text，避免大字段拖慢列表。"""
    conn = _conn()
    try:
        rows = conn.execute(
            f"SELECT {_BATCH_SUMMARY_COLS} FROM import_batch ORDER BY batch_id DESC"
        ).fetchall()
        return [BatchInfo(**dict(r)) for r in rows]
    finally:
        conn.close()


def get_batch(batch_id: int) -> Optional[BatchInfo]:
    conn = _conn()
    try:
        row = conn.execute(
            f"SELECT {_BATCH_SUMMARY_COLS} FROM import_batch WHERE batch_id=?",
            (batch_id,),
        ).fetchone()
        return BatchInfo(**dict(row)) if row else None
    finally:
        conn.close()


def get_batch_source(batch_id: int) -> Optional[Dict[str, Any]]:
    """返回批次原始输入、格式与协议信息（重新组帧/诊断用）。"""
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT batch_id, source_text, encoding, format_id, format_version, "
            "protocol_id, protocol_version, source_file, import_time, skipped_count "
            "FROM import_batch WHERE batch_id=?",
            (batch_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_batch_warnings(batch_id: int) -> str:
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT warnings_text FROM import_batch WHERE batch_id=?", (batch_id,)
        ).fetchone()
        return row["warnings_text"] if row else ""
    finally:
        conn.close()


def list_channels(batch_id: int) -> List[str]:
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT DISTINCT channel FROM frames WHERE batch_id=? AND channel<>'' ORDER BY channel",
            (batch_id,),
        ).fetchall()
        return [r["channel"] for r in rows]
    finally:
        conn.close()


def load_batch_frames(batch_id: int) -> List[RawRecord]:
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT row_no, seq, timestamp, time_s, channel, direction, data, extra_json "
            "FROM frames WHERE batch_id=? ORDER BY row_no",
            (batch_id,),
        ).fetchall()
        return [
            RawRecord(
                seq=r["seq"],
                timestamp=r["timestamp"],
                channel=r["channel"] or "",
                direction=r["direction"] or "",
                payload=bytes.fromhex((r["data"] or "").replace(" ", "")),
                row_no=r["row_no"],
                time_s=r["time_s"],
                extra=_load_extra(r["extra_json"]),
            )
            for r in rows
        ]
    finally:
        conn.close()


def list_protocol_frames(batch_id: int, channel: Optional[str] = None) -> List[Dict[str, Any]]:
    """波形窗口用：返回批次内协议帧的轻量字典（按时间排序）。"""
    conn = _conn()
    try:
        sql = (
            "SELECT id, channel, group_name, start_ts, end_ts, start_time, end_time, "
            "complete, reason, raw_hex, frame_count, extra_json FROM protocol_frames WHERE batch_id=?"
        )
        params: list[Any] = [batch_id]
        if channel:
            sql += " AND channel=?"
            params.append(channel)
        sql += " ORDER BY COALESCE(start_time, 0.0), id"
        out: List[Dict[str, Any]] = []
        for r in conn.execute(sql, params).fetchall():
            d = dict(r)
            d["extra"] = _load_extra(d.pop("extra_json", None))
            out.append(d)
        return out
    finally:
        conn.close()


def list_protocol_frame_channels(batch_id: int) -> List[str]:
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT DISTINCT channel FROM protocol_frames WHERE batch_id=? AND channel<>'' ORDER BY channel",
            (batch_id,),
        ).fetchall()
        return [r["channel"] for r in rows]
    finally:
        conn.close()
