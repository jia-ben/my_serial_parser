"""DB/引擎持久化测试：原子导入、改选协议重算（只用原始记录）、失败回滚、删除级联。"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from any_protocol import db, engine
from any_protocol.logformats.serial_demo_text import SerialDemoTextFormat
from any_protocol.logformats.wzl_can_txt import WzlCanTxtFormat
from any_protocol.parsers.demo import Demo200Protocol
from any_protocol.parsers.serial_demo import SerialDemoProtocol

SAMPLE = ROOT / "samples" / "Frame(0-9999).txt"
SERIAL = ROOT / "samples" / "serial_demo.log"


class AltDemo(Demo200Protocol):
    protocol_id = "alt_demo"
    name = "Alt Demo"
    version = "9.9"


class BrokenProtocol(Demo200Protocol):
    protocol_id = "broken_demo"
    version = "0.1"

    def reassemble(self, records):
        raise RuntimeError("boom")


class TestDatabase(unittest.TestCase):
    def setUp(self):
        self._old_path = db.DB_PATH
        self._tmp = tempfile.mkdtemp()
        db.DB_PATH = os.path.join(self._tmp, "test.db")
        db.init_db()

    def tearDown(self):
        db.DB_PATH = self._old_path
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _import_demo(self):
        return engine.import_file(WzlCanTxtFormat, Demo200Protocol, SAMPLE, "Frame(0-9999).txt")

    def test_import_listing_and_source_roundtrip(self):
        bid, prep = self._import_demo()
        bid2, _ = engine.import_file(SerialDemoTextFormat, SerialDemoProtocol, SERIAL, "serial_demo.log")
        batches = db.list_batches()
        self.assertEqual([b.batch_id for b in batches], [bid2, bid])  # 最新在前
        self.assertEqual(batches[1].source_file, "Frame(0-9999).txt")
        self.assertEqual(batches[1].format_id, "wzl_can_txt")
        self.assertEqual(batches[1].protocol_id, "demo_can")
        self.assertEqual(batches[1].format_version, "1.0")
        self.assertEqual(batches[1].protocol_version, "1.1")
        self.assertEqual(batches[1].record_count, 90)
        self.assertEqual(batches[1].message_count, 24)
        # 样例 CAN 日志没有通道信息：不产生任何通道，也不伪造
        self.assertEqual(db.list_channels(bid), [])
        self.assertEqual(db.list_channels(bid2), ["SERIAL1", "SERIAL2"])
        src = db.get_batch_source(bid)
        self.assertEqual(src["protocol_id"], "demo_can")
        self.assertEqual(src["format_id"], "wzl_can_txt")
        self.assertIn("序号", src["source_text"])
        raw = db.load_batch_frames(bid)
        self.assertEqual(len(raw), 90)
        # 公共列之外的 CAN 信息在 extra 中持久化，不再占用公共列
        self.assertEqual(raw[0].extra.get("can_id"), "0x00000200")
        self.assertEqual(raw[0].extra.get("frame_fmt"), "数据帧")
        self.assertEqual(raw[0].extra.get("frame_type"), "标准帧")
        self.assertEqual(raw[0].extra.get("length"), "8")
        self.assertEqual(raw[0].extra.get("nonexistent"), None)
        msgs = db.list_protocol_frames(bid)
        self.assertEqual(len(msgs), 24)
        self.assertEqual({m["channel"] for m in msgs}, {""})
        self.assertEqual(msgs[0]["extra"].get("base_id"), "0x200")
        # 串口协议没有声明扩展列：extra 为空
        serial_frames = db.load_batch_frames(bid2)
        self.assertTrue(all(f.extra == {} for f in serial_frames))
        # 只有日志格式确实给出通道信息的批次才可按通道筛选（串口占位样例）
        self.assertEqual(len(db.list_protocol_frames(bid2, "SERIAL1")), 92)
        self.assertEqual(len(db.list_protocol_frames(bid2, "SERIAL2")), 81)

    def test_atomic_import_failure_leaves_nothing(self):
        prep = engine.prepare_from_file(WzlCanTxtFormat, Demo200Protocol, SAMPLE)
        bad_records = list(prep.records)
        bad_records[1].row_no = bad_records[0].row_no  # 违反 UNIQUE(batch_id,row_no)
        with self.assertRaises(sqlite3.IntegrityError):
            db.create_batch(
                source_file="x.log", source_text="x", encoding="utf-8",
                format_id="wzl_can_txt", format_version="1.0",
                protocol_id="demo_can", protocol_version="1.1",
                records=bad_records, proto_frames=prep.protocol_frames,
            )
        self.assertEqual(db.list_batches(), [])
        conn = db._conn()
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM frames").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM protocol_frames").fetchone()[0], 0)
        finally:
            conn.close()

    def test_empty_parse_does_not_create_batch(self):
        # 用串口文本格式去读 CAN 文本 -> 0 条记录；在写库前就失败
        with self.assertRaises(ValueError):
            engine.import_file(SerialDemoTextFormat, SerialDemoProtocol, SAMPLE, "Frame(0-9999).txt")
        self.assertEqual(db.list_batches(), [])

    def test_switch_protocol_reassembles_from_saved_records(self):
        bid, _ = self._import_demo()
        before_source = db.get_batch_source(bid)["source_text"]
        before_rows = db.load_batch_frames(bid)
        before_times = [r.time_s for r in before_rows]
        prep = engine.reparse_batch(bid, AltDemo)
        self.assertEqual(prep.protocol_id, "alt_demo")
        b = db.get_batch(bid)
        self.assertEqual((b.protocol_id, b.protocol_version), ("alt_demo", "9.9"))
        self.assertEqual(b.record_count, 90)
        self.assertEqual(len(db.list_protocol_frames(bid)), 24)
        self.assertEqual(b.message_count, 24)
        # 原始记录/原始日志完全不变（只从数据库 raw 记录重新组帧，不再解析文本）
        after_rows = db.load_batch_frames(bid)
        self.assertEqual([r.time_s for r in after_rows], before_times)
        self.assertEqual(after_rows[0].extra, before_rows[0].extra)
        self.assertEqual(db.get_batch_source(bid)["source_text"], before_source)
        # 再改回 Demo
        engine.reparse_batch(bid, Demo200Protocol)
        self.assertEqual(db.get_batch(bid).protocol_id, "demo_can")

    def test_failed_reparse_keeps_old_results(self):
        bid, _ = self._import_demo()
        old_messages = db.list_protocol_frames(bid)
        old_batch = db.get_batch(bid)
        with self.assertRaises(RuntimeError):
            engine.reparse_batch(bid, BrokenProtocol)
        b = db.get_batch(bid)
        self.assertEqual((b.protocol_id, b.protocol_version), (old_batch.protocol_id, old_batch.protocol_version))
        self.assertEqual(len(db.list_protocol_frames(bid)), len(old_messages))
        self.assertEqual(len(db.load_batch_frames(bid)), 90)

    def test_replace_rollback_when_protocol_output_broken(self):
        bid, _ = self._import_demo()
        old_messages = db.list_protocol_frames(bid)
        # 故意传一个坏对象：写 protocol_frames 时出错 -> 事务回滚旧结果
        with self.assertRaises(AttributeError):
            db.replace_batch_protocol(
                bid, protocol_id="alt_demo", protocol_version="9.9",
                proto_frames=[object()],
            )
        self.assertEqual(db.get_batch(bid).protocol_id, "demo_can")
        self.assertEqual(len(db.list_protocol_frames(bid)), len(old_messages))
        self.assertEqual(len(db.load_batch_frames(bid)), 90)

    def test_delete_cascades(self):
        bid, _ = self._import_demo()
        self.assertTrue(db.delete_batch(bid))
        self.assertIsNone(db.get_batch(bid))
        self.assertEqual(db.list_protocol_frames(bid), [])
        self.assertEqual(db.load_batch_frames(bid), [])
        conn = db._conn()
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM frames").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM protocol_frames").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM import_batch").fetchone()[0], 0)
        finally:
            conn.close()

    def test_wal_and_foreign_keys_enabled(self):
        conn = db._conn()
        try:
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)
        finally:
            conn.close()

    def test_unreleased_old_schema_is_dropped_not_migrated(self):
        # 工具未发布：旧 schema（版本号不同）直接丢弃重建，不做迁移
        conn = sqlite3.connect(db.DB_PATH)
        conn.executescript(
            """
            DROP TABLE IF EXISTS protocol_frames;
            DROP TABLE IF EXISTS frames;
            DROP TABLE IF EXISTS import_batch;
            CREATE TABLE import_batch (batch_id INTEGER PRIMARY KEY, parser_id TEXT);
            CREATE TABLE frames (id INTEGER PRIMARY KEY, can_id TEXT);
            CREATE TABLE protocol_frames (id INTEGER PRIMARY KEY, base_id TEXT);
            PRAGMA user_version=2;
            INSERT INTO import_batch VALUES (1, 'old');
            """
        )
        conn.commit()
        conn.close()
        db.init_db()
        self.assertEqual(db.list_batches(), [])
        self.assertEqual(db.list_protocol_frames(1), [])
        conn = db._conn()
        try:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(import_batch)")}
            self.assertIn("format_id", cols)
            self.assertIn("protocol_id", cols)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
