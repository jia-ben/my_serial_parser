"""解析/组帧/解码单元测试：python -m unittest discover -s tests -v"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from any_protocol.engine import prepare_from_file
from any_protocol.logformats import discover_formats, detect_format_text
from any_protocol.logformats.base import LogFormat, LogFormatDefinitionError
from any_protocol.logformats.serial_demo_text import SerialDemoTextFormat
from any_protocol.logformats.vector_asc import VectorAscFormat
from any_protocol.logformats.wzl_can_txt import WzlCanTxtFormat
from any_protocol.models import RawRecord
from any_protocol.parsers import discover_protocols
from any_protocol.parsers.base import BaseProtocol, FieldDef, MessageSchema, ProtocolDefinitionError
from any_protocol.parsers.demo import Demo200Protocol
from any_protocol.parsers.serial_demo import SerialDemoProtocol

SAMPLE = ROOT / "samples" / "Frame(0-9999).txt"
SERIAL = ROOT / "samples" / "serial_demo.log"


class TestDiscovery(unittest.TestCase):
    def test_protocols_found_and_valid(self):
        protocols, errors = discover_protocols()
        self.assertEqual(errors, [])
        self.assertEqual([p.protocol_id for p in protocols], ["demo_can", "serial_demo"])
        # 排序稳定：按显示名
        self.assertEqual([p.name for p in protocols], sorted(p.name for p in protocols))

    def test_formats_found_and_valid(self):
        formats, errors = discover_formats()
        self.assertEqual(errors, [])
        self.assertEqual({f.format_id for f in formats},
                         {"wzl_can_txt", "vector_asc", "serial_demo_text"})
        self.assertEqual([f.name for f in formats], sorted(f.name for f in formats))


class TestDemoCan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.prep = prepare_from_file(WzlCanTxtFormat, Demo200Protocol, SAMPLE)
        cls.proto = Demo200Protocol()
        cls.fmt = WzlCanTxtFormat()

    def test_definition_valid(self):
        Demo200Protocol().validate_definition()

    def test_sample_counts_and_no_fabricated_channel(self):
        p = self.prep
        self.assertEqual(p.record_count, 90)
        self.assertEqual(p.message_count, 24)
        self.assertEqual(p.skipped_lines, 0)
        self.assertEqual(p.warnings, [])
        # 样例日志没有通道列：协议不臆造通道，全部保持为空
        self.assertEqual({r.channel for r in p.records}, {""})
        self.assertEqual({m.channel for m in p.protocol_frames}, {""})
        complete = [m for m in p.protocol_frames if m.complete]
        incomplete = [m for m in p.protocol_frames if not m.complete]
        self.assertEqual(len(complete), 23)
        self.assertEqual([m.reason for m in incomplete], ["eof"])
        self.assertEqual(incomplete[0].group_name, "group2_state")

    def test_first_message_and_time(self):
        first = self.prep.protocol_frames[0]
        self.assertEqual(first.group_name, "group_state")
        self.assertTrue(first.complete)
        self.assertEqual(first.start_ts, "09:04:16.016.0")
        self.assertAlmostEqual(first.start_time, 9 * 3600 + 4 * 60 + 16.016)
        self.assertEqual(len(first.raw_hex.replace(" ", "")), 32 * 2)
        self.assertEqual(first.raw_hex.count(" "), 31)
        self.assertEqual(len(first.frames), 4)

    def test_extra_columns_declared_and_populated(self):
        # CAN 特有列由日志格式适配器声明为 extra 动态列（不再占用公共模型列）
        cols = [(c.key, c.label) for c in self.fmt.describe_raw_columns()]
        self.assertEqual(cols, [
            ("can_id", "ID"), ("frame_fmt", "帧格式"),
            ("frame_type", "帧类型"), ("length", "长度"),
        ])
        extra = self.prep.records[0].extra
        self.assertEqual(extra["can_id"], "0x00000200")
        self.assertEqual(extra["frame_fmt"], "数据帧")
        self.assertEqual(extra["frame_type"], "标准帧")
        self.assertEqual(extra["length"], "8")
        # 协议帧的基址 ID 是消息级 extra
        self.assertEqual(self.prep.protocol_frames[0].extra["base_id"], "0x200")
        self.assertEqual([(c.key, c.label) for c in self.proto.describe_message_columns()],
                         [("base_id", "基址ID")])

    def test_decode_state_fields(self):
        state = next(m for m in self.prep.protocol_frames
                     if m.group_name == "group_state" and m.complete)
        fields = {f.key: f for f in self.proto.decode(state)}
        self.assertEqual(fields["时间"].unit, "s")
        self.assertAlmostEqual(fields["时间"].value, 411212.244, places=3)
        self.assertEqual(fields["类型"].kind, "state")
        self.assertEqual(fields["类型"].value, 0x91)
        self.assertIn("应答", fields["类型"].display)
        self.assertEqual(fields["系统周期号"].raw_value, "03 00 A7 89")
        # 不存在重名字段（key 是稳定的）
        self.assertEqual(len(fields), len(self.proto.decode(state)))

    def test_group2_state_has_schema(self):
        msgs = [m for m in self.prep.protocol_frames
                if m.group_name == "group2_state" and m.complete]
        self.assertGreater(len(msgs), 0)
        fields = {f.key for f in self.proto.decode(msgs[0])}
        self.assertIn("类型", fields)

    def test_midnight_rollover(self):
        recs = [RawRecord(0, "23:59:59.900"), RawRecord(1, "00:00:00.050")]
        warnings = self.fmt.normalize_times(recs)
        self.assertEqual(warnings, [])
        self.assertAlmostEqual(recs[0].time_s, 86399.9)
        self.assertAlmostEqual(recs[1].time_s, 86400.05)

    def test_timeout_reason(self):
        def rec(seq, ts, cid):
            return RawRecord(seq=seq, timestamp=ts, payload=b"\x00" * 8,
                             channel="", row_no=seq,
                             extra={"can_id": f"0x{cid:X}"})
        records = [rec(0, "00:00:00.000", 0x200), rec(1, "00:00:00.200", 0x201)]
        self.fmt.normalize_times(records)
        out = self.proto.reassemble(records)
        self.assertEqual(len(out), 1)
        self.assertFalse(out[0].complete)
        self.assertEqual(out[0].reason, "timeout")

    def test_bad_line_and_length_mismatch(self):
        text = "\n".join([
            "序号\t传输方向\t时间戳\tID\t帧格式\t帧类型\t长度\t数据\t",
            "0\t接收\t09:04:16.016.0\t0x00000200\t数据帧\t标准帧\t8\tF5 1A 02 48 91 D1 00 00\t",
            "1\t接收\t09:04:16.016.0\t0x00000201\t数据帧\t标准帧\t8\t03 00 A7 89\t",  # 长度不符
            "not a line",
        ])
        report = WzlCanTxtFormat().parse_text(text)
        self.assertEqual(len(report.records), 1)
        self.assertEqual(report.skipped_lines, 2)
        self.assertTrue(any("长度" in w for w in report.warnings))
        self.assertTrue(any("第 4 行" in w for w in report.warnings))

    def test_invalid_definition_is_rejected(self):
        class Bad(BaseProtocol):
            protocol_id = "bad"
            def get_groups(self):
                return []
            def get_schemas(self):
                return [MessageSchema("bad", "g", [
                    FieldDef("a", 0, 2, "uint16"),
                    FieldDef("b", 1, 2, "uint16"),   # 与 a 重叠
                    FieldDef("a", 4, 2, "uint16"),   # 重名
                ])]
        with self.assertRaises(ProtocolDefinitionError) as ctx:
            Bad().validate_definition()
        self.assertIn("重叠", str(ctx.exception))

    def test_invalid_message_extra_column_declarations_are_rejected(self):
        from any_protocol.models import ColumnSpec
        bad = type("BadExtra", (BaseProtocol,), {
            "protocol_id": "bad_extra",
            "message_columns": [ColumnSpec("dup", "A"), ColumnSpec("dup", "B"),
                                ColumnSpec("", "空")],
        })
        with self.assertRaises(ProtocolDefinitionError) as ctx:
            bad().validate_definition()
        self.assertIn("重复", str(ctx.exception))
        self.assertIn("空 key", str(ctx.exception))

    def test_invalid_format_extra_column_declarations_are_rejected(self):
        from any_protocol.models import ColumnSpec
        bad = type("BadFmt", (LogFormat,), {
            "format_id": "bad_fmt",
            "raw_columns": [ColumnSpec("dup", "A"), ColumnSpec("dup", "B")],
        })
        with self.assertRaises(LogFormatDefinitionError) as ctx:
            bad().validate_definition()
        self.assertIn("重复", str(ctx.exception))

    def test_bitfield_signed_and_invalid(self):
        proto = BaseProtocol()
        schema = MessageSchema("t", "g", [
            FieldDef("signed4", 0, 2, "int16", bit_offset=12, bit_length=4),
            FieldDef("flag", 2, 1, "uint8", bit_offset=2, bit_length=1),
        ])
        fields = proto.decode_by_schema("80 00 04", schema)
        self.assertEqual(fields[0].value, -8)
        self.assertAlmostEqual(fields[1].value, 1)
        # 只设 bit_offset 不设 bit_length：validate 必须拒绝（而不是等到显示行才崩）
        bad = type("Bad", (BaseProtocol,), {
            "protocol_id": "bad",
            "get_schemas": lambda self: [MessageSchema("bad", "g", [
                FieldDef("x", 0, 1, "uint8", bit_offset=1),
            ])],
        })
        with self.assertRaises(ProtocolDefinitionError):
            bad().validate_definition()


class TestSerialDemo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.prep = prepare_from_file(SerialDemoTextFormat, SerialDemoProtocol, SERIAL)
        cls.proto = SerialDemoProtocol()
        cls.fmt = SerialDemoTextFormat()

    def test_definition_valid(self):
        SerialDemoProtocol().validate_definition()
        proto = SerialDemoProtocol()
        self.assertEqual(self.fmt.describe_raw_columns(), [])
        self.assertEqual(proto.describe_message_columns(), [])
        records = self.prep.records
        self.assertTrue(all(r.extra == {} for r in records))

    def test_stream_reassembly_and_broken_reasons(self):
        p = self.prep
        self.assertEqual(p.record_count, 557)
        self.assertEqual(p.skipped_lines, 0)
        complete = [m for m in p.protocol_frames if m.complete]
        incomplete = [m for m in p.protocol_frames if not m.complete]
        self.assertEqual(len(complete), 169)
        self.assertEqual(sorted(m.channel for m in complete), ["SERIAL1"] * 89 + ["SERIAL2"] * 80)
        reasons = sorted(m.reason for m in incomplete)
        self.assertEqual(reasons, ["bad_checksum", "eof", "eof", "timeout"])
        # 粘两帧（第 60/61 帧）成功；坏校验帧缺失、超时半包不影响后续帧
        seqs = []
        for m in complete:
            if m.channel == "SERIAL1":
                fields = {f.key: f for f in self.proto.decode(m)}
                seqs.append(fields["序号"].value)
        self.assertEqual(sorted(seqs), [i for i in range(90) if i != 25])

    def test_serial_decode(self):
        first = next(m for m in self.prep.protocol_frames if m.complete)
        fields = {f.key: f for f in self.proto.decode(first)}
        self.assertEqual(fields["温度"].unit, "℃")
        self.assertAlmostEqual(fields["温度"].value, 26.0)
        self.assertAlmostEqual(fields["电压"].value, 12.623)
        self.assertEqual(fields["模式"].kind, "state")
        self.assertEqual(fields["模式"].value, 0)
        self.assertEqual(fields["使能"].value, 1)
        # 模板的 describe_fields 能提供稳定字段清单
        infos = self.proto.describe_fields()
        self.assertEqual([fi.key for fi in infos][:4], ["命令", "序号", "温度", "电压"])

    def test_incomplete_decode_shows_raw_not_fields(self):
        bad = next(m for m in self.prep.protocol_frames if not m.complete)
        fields = self.proto.decode(bad)
        self.assertEqual(fields[0].key, "_raw")


if __name__ == "__main__":
    unittest.main()
