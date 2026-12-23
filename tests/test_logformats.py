"""日志格式适配器测试：嗅探、ASC/WZL 文本解析、与协议层独立组合。

重点验证：同一 Demo 协议可以直接消费不同日志格式（WZL 文本 / Vector ASC）读出的记录，
日志格式只是输入层，不是新的业务协议。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from any_protocol.engine import prepare_from_text
from any_protocol.logformats import discover_formats, detect_format, detect_format_text
from any_protocol.logformats.base import LogFormat
from any_protocol.logformats.serial_demo_text import SerialDemoTextFormat
from any_protocol.logformats.vector_asc import VectorAscFormat
from any_protocol.logformats.wzl_can_txt import WzlCanTxtFormat
from any_protocol.parsers.demo import Demo200Protocol

SAMPLE_WZL = ROOT / "samples" / "Frame(0-9999).txt"
SAMPLE_CAN_TXT = ROOT / "samples" / "sample_can.txt"
SAMPLE_ASC = ROOT / "samples" / "sample.asc"
SERIAL = ROOT / "samples" / "serial_demo.log"


class TestFormatDetection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.formats, cls.errors = discover_formats()

    def test_discovery_ok(self):
        self.assertEqual(self.errors, [])
        self.assertEqual({f.format_id for f in self.formats},
                         {"wzl_can_txt", "vector_asc", "serial_demo_text"})

    def test_detect_by_content(self):
        wzl_text = SAMPLE_WZL.read_bytes().decode("gb18030")
        self.assertIs(detect_format_text(wzl_text, self.formats), WzlCanTxtFormat)
        can_txt_text = SAMPLE_CAN_TXT.read_text(encoding="utf-8")
        self.assertIs(detect_format_text(can_txt_text, self.formats), WzlCanTxtFormat)
        asc_text = SAMPLE_ASC.read_text(encoding="utf-8")
        self.assertIs(detect_format_text(asc_text, self.formats), VectorAscFormat)
        serial_text = SERIAL.read_text(encoding="utf-8")
        self.assertIs(detect_format_text(serial_text, self.formats), SerialDemoTextFormat)

    def test_detect_by_file(self):
        self.assertIs(detect_format(SAMPLE_ASC, self.formats), VectorAscFormat)
        self.assertIs(detect_format(SAMPLE_CAN_TXT, self.formats), WzlCanTxtFormat)

    def test_unknown_format(self):
        self.assertIsNone(detect_format_text("hello\nworld\n", self.formats))
        with self.assertRaises(ValueError):
            detect_format(ROOT / "README.md", self.formats)


class TestAscFormat(unittest.TestCase):
    def setUp(self):
        self.fmt = VectorAscFormat()
        self.text = SAMPLE_ASC.read_text(encoding="utf-8")
        report = self.fmt.parse_text(self.text)
        self.fmt.normalize_times(report.records)
        self.report = report

    def test_parse_records_and_extra(self):
        self.assertEqual(self.report.skipped_lines, 0)
        self.assertEqual(self.report.warnings, [])
        self.assertEqual(len(self.report.records), 10)
        first = self.report.records[0]
        self.assertEqual(first.channel, "can1")            # ASC 真实通道列
        self.assertEqual(first.direction, "rx")
        self.assertEqual(first.timestamp, "0.000000")
        self.assertEqual(first.seq, 0)
        self.assertEqual(first.time_s, 0.0)
        self.assertEqual(first.extra["can_id"], "0x210")
        self.assertEqual(first.extra["frame_fmt"], "数据帧")
        self.assertEqual(first.extra["frame_type"], "标准帧")
        self.assertEqual(first.extra["length"], "8")
        self.assertEqual(first.payload.hex(" ").upper(), "00 6D 69 62 DD C9 10 00")
        self.assertEqual(self.report.records[1].channel, "can1")
        self.assertEqual(self.report.records[1].extra["can_id"], "0x211")
        # 样例中的 0.194700 秒 等
        self.assertAlmostEqual(self.report.records[8].time_s, 0.1947)
        self.assertEqual(self.report.records[8].extra["can_id"], "0x220")

    def test_parse_time(self):
        self.assertAlmostEqual(VectorAscFormat.parse_time("0.194700"), 0.1947)
        self.assertIsNone(VectorAscFormat.parse_time("not-a-time"))

    def test_raw_columns_declared(self):
        cols = [(c.key, c.label) for c in self.fmt.describe_raw_columns()]
        self.assertEqual(cols, [
            ("can_id", "ID"), ("frame_fmt", "帧格式"),
            ("frame_type", "帧类型"), ("length", "长度"),
        ])

    def test_bad_lines_are_reported_not_silently_truncated(self):
        lines = [
            "base hex timestamps absolute",
            "0.000000 1 200 Rx d 8 11 22 33 44 55 66 77 88",      # 正常
            "0.000100 1 201 Rx d 7 11 22 33 44 55 66 77 88",      # DLC=7 但有 8 字节
            "0.000200 1 202x Rx d 8 11 22 33 44 55 66 77 88",     # 扩展帧
            "0.000300 1 203 Rx r 8 11 22 33 44 55 66 77 88",      # 远程帧
            "0.000400 1 204 Rx d 8 11 22",                        # 语法/长度不符
            "garbage",
        ]
        report = self.fmt.parse_text("\n".join(lines))
        self.assertEqual(len(report.records), 1)
        self.assertEqual(report.skipped_lines, 5)
        joined = "\n".join(report.warnings)
        self.assertIn("DLC", joined)
        self.assertIn("标准 CAN", joined)
        self.assertIn("仅支持数据帧", joined)

    def test_prepare_with_demo_protocol_on_asc_sample(self):
        # 外部 ASC 样例的 ID(0x210..) 不属于 Demo 分组 -> 未分组，但格式层读取正常
        prep = prepare_from_text(VectorAscFormat, Demo200Protocol, self.text)
        self.assertEqual(prep.format_id, "vector_asc")
        self.assertEqual(prep.protocol_id, "demo_can")
        self.assertEqual(prep.record_count, 10)
        self.assertEqual({r.channel for r in prep.records}, {"can1"})
        self.assertEqual(prep.message_count, 10)
        ungrouped = [m for m in prep.protocol_frames if m.reason == "ungrouped"]
        self.assertEqual(len(ungrouped), 9)               # 0x210..0x217、后一个 0x210
        # 0x220 属于 Demo 的 group2_state 首帧，但缺后续帧 -> 不完整组帧
        grouped = [m for m in prep.protocol_frames if m.group_name == "group2_state"]
        self.assertEqual(len(grouped), 1)
        self.assertFalse(grouped[0].complete)
        self.assertEqual(grouped[0].reason, "eof")

    def test_same_protocol_consumes_asc_records(self):
        # 在 ASC 格式里提供 Demo group_state 的 4 帧 -> 同一个 Demo 协议直接解出完整协议帧
        lines = [
            "date Wed Dec 16 03:26:21 PM 2026",
            "base hex timestamps absolute",
            "0.000000 1 200 Rx d 8 F5 1A 02 48 91 D1 00 00",
            "0.000010 1 201 Rx d 8 03 00 A7 89 B2 02 D4 29",
            "0.000020 1 202 Rx d 8 FF FF FF FF FF FF FF FF",
            "0.000030 1 203 Rx d 8 FF FF A9 FF 00 00 DF D8",
        ]
        prep = prepare_from_text(VectorAscFormat, Demo200Protocol, "\n".join(lines))
        self.assertEqual(prep.record_count, 4)
        self.assertEqual(prep.message_count, 1)
        msg = prep.protocol_frames[0]
        self.assertEqual(msg.group_name, "group_state")
        self.assertTrue(msg.complete)
        self.assertEqual(msg.channel, "can1")
        fields = {f.key: f for f in Demo200Protocol().decode(msg)}
        self.assertAlmostEqual(fields["时间"].value, 411212.244, places=3)
        self.assertIn("应答", fields["类型"].display)


class TestWzlAndBindings(unittest.TestCase):
    def test_wzl_parse_other_can_txt_sample(self):
        fmt = WzlCanTxtFormat()
        report = fmt.parse_text(SAMPLE_CAN_TXT.read_text(encoding="utf-8"))
        self.assertEqual(report.skipped_lines, 0)
        self.assertEqual(len(report.records), 10)
        self.assertEqual({r.channel for r in report.records}, {""})  # 没有通道列，不伪造
        self.assertEqual(report.records[0].extra["can_id"], "0x00000210")
        self.assertEqual(report.records[8].extra["can_id"], "0x00000450")
        self.assertTrue(hasattr(fmt, "describe_raw_columns"))

    def test_wzl_sample_is_same_format(self):
        fmt = WzlCanTxtFormat()
        report = fmt.parse_text(SAMPLE_WZL.read_bytes().decode("gb18030"))
        self.assertEqual(len(report.records), 90)

    def test_conversion_between_formats_is_not_protocol(self):
        # 两个格式都能产出 RawRecord；格式适配器类不是 Protocol 子类
        from any_protocol.parsers.base import BaseProtocol
        self.assertFalse(issubclass(VectorAscFormat, BaseProtocol))
        self.assertFalse(issubclass(WzlCanTxtFormat, BaseProtocol))
        self.assertTrue(issubclass(VectorAscFormat, LogFormat))


if __name__ == "__main__":
    unittest.main()
