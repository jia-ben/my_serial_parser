import sqlite3
from datetime import datetime
from typing import List, Tuple
from models import CanFrame, ProtocolFrame

DB_PATH = "can_frames.db"

def _conn():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("PRAGMA busy_timeout=30000")
    return conn

def init_db():
    conn = _conn()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS import_batch (
            batch_id INTEGER PRIMARY KEY AUTOINCREMENT,
            import_time TEXT NOT NULL,
            source_file TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS frames (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id INTEGER NOT NULL,
            timestamp TEXT NOT NULL,
            seq INTEGER NOT NULL,
            direction TEXT,
            can_id TEXT NOT NULL,
            frame_fmt TEXT,
            frame_type TEXT,
            length INTEGER,
            data TEXT
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_frames_batch ON frames(batch_id, seq)")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS protocol_frames (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id INTEGER NOT NULL,
            group_name TEXT NOT NULL,
            base_id TEXT NOT NULL,
            start_ts TEXT,
            end_ts TEXT,
            complete INTEGER NOT NULL,
            reason TEXT,
            raw_hex TEXT,
            frame_count INTEGER
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_proto_batch ON protocol_frames(batch_id, start_ts)")
    conn.commit()
    conn.close()

def add_batch(source_file: str) -> int:
    """插入一条导入记录，返回 batch_id"""
    conn = _conn()
    try:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur = conn.execute(
            "INSERT INTO import_batch (import_time, source_file) VALUES (?, ?)",
            (now, source_file),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()

def replace_file_data(batch_id: int, frames: List[CanFrame], proto_frames: List[ProtocolFrame]):
    """按 batch_id 写入原始帧和协议帧，不删旧记录（调用方先删 batch 再调）"""
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(
            "INSERT INTO frames (batch_id, timestamp, seq, direction, can_id, frame_fmt, frame_type, length, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (batch_id, f.timestamp, f.seq, f.direction, f.can_id,
                 f.frame_fmt, f.frame_type, f.length, f.data)
                for f in frames
            ],
        )

        proto_rows = []
        for pf in proto_frames:
            raw = b"".join(bytes.fromhex(f.data.replace(" ", "")) for f in pf.frames)
            proto_rows.append((
                batch_id, pf.group_name, hex(pf.base_id), pf.start_ts, pf.end_ts,
                1 if pf.complete else 0, pf.reason, raw.hex(" ").upper(), len(pf.frames)
            ))
        conn.executemany(
            "INSERT INTO protocol_frames "
            "(batch_id, group_name, base_id, start_ts, end_ts, complete, reason, raw_hex, frame_count) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            proto_rows,
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def delete_batch(batch_id: int):
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM frames WHERE batch_id = ?", (batch_id,))
        conn.execute("DELETE FROM protocol_frames WHERE batch_id = ?", (batch_id,))
        conn.execute("DELETE FROM import_batch WHERE batch_id = ?", (batch_id,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def list_batches() -> List[Tuple[int, str, str]]:
    """返回 (batch_id, import_time, source_file)，按导入时间倒序"""
    conn = _conn()
    try:
        return conn.execute(
            "SELECT batch_id, import_time, source_file FROM import_batch ORDER BY batch_id DESC"
        ).fetchall()
    finally:
        conn.close()
def replace_file_frames_only(batch_id: int, frames: List[CanFrame]):
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM frames WHERE batch_id = ?", (batch_id,))
        conn.executemany(
            "INSERT INTO frames (batch_id, timestamp, seq, direction, can_id, frame_fmt, frame_type, length, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (batch_id, f.timestamp, f.seq, f.direction, f.can_id,
                 f.frame_fmt, f.frame_type, f.length, f.data)
                for f in frames
            ],
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def replace_batch_protocol_frames(batch_id: int, proto_frames):
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM protocol_frames WHERE batch_id = ?", (batch_id,))
        rows = []
        for pf in proto_frames:
            raw = b"".join(bytes.fromhex(f.data.replace(" ", "")) for f in pf.frames)
            rows.append((
                batch_id, pf.group_name, hex(pf.base_id), pf.start_ts, pf.end_ts,
                1 if pf.complete else 0, pf.reason, raw.hex(" ").upper(), len(pf.frames)
            ))
        conn.executemany(
            "INSERT INTO protocol_frames "
            "(batch_id, group_name, base_id, start_ts, end_ts, complete, reason, raw_hex, frame_count) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def load_batch_frames(batch_id: int) -> List[CanFrame]:
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT timestamp, seq, direction, can_id, frame_fmt, frame_type, length, data "
            "FROM frames WHERE batch_id = ? ORDER BY seq",
            (batch_id,)
        ).fetchall()
        return [CanFrame(*r) for r in rows]
    finally:
        conn.close()