"""波形数据语义测试（纯 Python，不依赖 GUI）：阶梯保持、缺口断开、阈值、光标取值。"""
from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from any_protocol.engine import prepare_from_file
from any_protocol.logformats.serial_demo_text import SerialDemoTextFormat
from any_protocol.logformats.wzl_can_txt import WzlCanTxtFormat
from any_protocol.parsers.demo import Demo200Protocol
from any_protocol.parsers.serial_demo import SerialDemoProtocol
from any_protocol.waveform_data import (
    SignalCatalog, format_time_of_day, auto_threshold_ms, build_group_data,
)

SAMPLE = ROOT / "samples" / "Frame(0-9999).txt"
SERIAL = ROOT / "samples" / "serial_demo.log"


def as_message_dicts(prep) -> List[Dict[str, Any]]:
    out = []
    for i, pf in enumerate(prep.protocol_frames, start=1):
        out.append({
            "id": i,
            "channel": pf.channel,
            "group_name": pf.group_name,
            "extra": dict(pf.extra),
            "start_ts": pf.start_ts,
            "end_ts": pf.end_ts,
            "start_time": pf.start_time,
            "end_time": pf.end_time,
            "complete": 1 if pf.complete else 0,
            "reason": pf.reason,
            "raw_hex": pf.raw_hex,
            "frame_count": len(pf.frames),
        })
    return out


class TestDemoWaveform(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.prep = prepare_from_file(WzlCanTxtFormat, Demo200Protocol, SAMPLE)
        cls.msgs = as_message_dicts(cls.prep)
        cls.proto = Demo200Protocol()
        # 样例 CAN 日志没有通道信息；按分组拆开以分别验证状态/版本报文
        cls.cat1 = SignalCatalog(cls.proto, [m for m in cls.msgs if m["group_name"] == "group_state"])
        cls.cat2 = SignalCatalog(cls.proto, [m for m in cls.msgs if m["group_name"] == "group2_state"])

    def _field(self, cat, key):
        return next(f for f in cat.fields() if f.key == key)

    def test_catalog_only_plottable_groups_present(self):
        names = [f.key for f in self.cat1.fields()]
        self.assertIn("时间", names)
        self.assertIn("类型", names)
        self.assertNotIn("CRC", names)     # bytes 字段不进入波形
        self.assertEqual(self.cat1.groups(), ["group_state"])
        self.assertEqual(self.cat2.groups(), ["group2_state"])

    def test_series_points_step_geometry_and_threshold(self):
        info = self._field(self.cat1, "时间")
        s = self.cat1.build_series(info)
        self.assertEqual(len(s.points), 11)
        self.assertEqual(len(s.segments), 1)          # group_state 无缺口，连续
        self.assertEqual(len(s.gap_spans), 0)
        self.assertAlmostEqual(s.auto_threshold_ms, 561.0, delta=3.0)
        self.assertEqual(s.threshold_ms, s.auto_threshold_ms)
        # 阶梯几何：起点 + 每个后续点两个顶点（水平+垂直）
        self.assertEqual(len(s.x), 1 + 2 * 10)
        self.assertEqual(len(s.x), len(s.y))
        p0, p1 = s.points[0], s.points[1]
        self.assertAlmostEqual(s.x[0], p0.t)
        self.assertAlmostEqual(s.x[1], p1.t)
        self.assertAlmostEqual(s.y[1], p0.value)       # 保持前一个值
        self.assertAlmostEqual(s.x[2], p1.t)
        self.assertAlmostEqual(s.y[2], p1.value)

    def test_cursor_value_at_uses_step_hold(self):
        info = self._field(self.cat1, "ID")
        s = self.cat1.build_series(info)
        p0, p1 = s.points[0], s.points[1]
        mid = (p0.t + p1.t) / 2
        v = s.value_at(mid)
        self.assertIsNotNone(v)
        self.assertEqual(v.t, p0.t)
        self.assertEqual(v.value, p0.value)
        # 恰好落在下一个采样时刻 -> 取新值
        self.assertEqual(s.value_at(p1.t).value, p1.value)
        # 序列首之前/末之后的外面没有值
        self.assertIsNone(s.value_at(p0.t - 1))

    def test_state_labels_present(self):
        info = self._field(self.cat1, "类型")
        self.assertEqual(info.kind, "state")
        self.assertIn(0x90, info.labels)
        self.assertIn(0x91, info.labels)
        s = self.cat1.build_series(info)
        self.assertEqual(len(s.points), 11)
        self.assertTrue(all("(" in p.display for p in s.points))

    def test_incomplete_eof_gap_marker_does_not_join(self):
        info = self._field(self.cat2, "时间")
        s = self.cat2.build_series(info)
        self.assertEqual(len(s.points), 10)
        # 末尾有一条 eof 断帧：作为缺口标记保留，但不会凭空多出数据点
        self.assertTrue(any(reason == "eof" for _, _, reason in s.gap_spans))
        self.assertEqual(len(s.segments), 1)

    def test_manual_threshold_override(self):
        info = self._field(self.cat1, "时间")
        s = self.cat1.build_series(info, threshold_override_ms=50.0)
        self.assertEqual(s.threshold_ms, 50.0)
        # 帧间隔约 186ms > 50ms：每个点都被切开（自动阈值下是连续的）
        self.assertGreater(len(s.segments), 5)


class TestSerialWaveform(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.prep = prepare_from_file(SerialDemoTextFormat, SerialDemoProtocol, SERIAL)
        cls.msgs = [m for m in as_message_dicts(cls.prep) if m["channel"] == "SERIAL1"]
        cls.proto = SerialDemoProtocol()
        cls.cat = SignalCatalog(cls.proto, cls.msgs)

    def _field(self, key):
        return next(f for f in self.cat.fields() if f.key == key)

    def test_temperature_series_breaks_at_bad_checksum_and_timeout(self):
        s = self.cat.build_series(self._field("温度"))
        self.assertEqual(len(s.points), 89)
        self.assertEqual(len(s.segments), 3)        # bad_checksum / timeout 两处断开
        self.assertEqual(sum(len(seg) for seg in s.segments), len(s.points))
        self.assertAlmostEqual(s.auto_threshold_ms, 600.0, delta=5.0)
        reasons = [r for _, _, r in s.gap_spans]
        self.assertIn("bad_checksum", reasons)
        self.assertIn("timeout", reasons)
        self.assertIn("eof", reasons)
        # 缺口区间内读数为空；缺口两侧点不会被连到同一段
        self.assertIsNone(s.value_at(34205.0 + 0.0005))
        for seg in s.segments:
            self.assertFalse(seg[0].t < 34205.0 < seg[-1].t)
            self.assertFalse(seg[0].t < 34210.04 < seg[-1].t)
        # 几何数据没有跨缺口连线：段间恰好有 len(segments)-1 个 NaN
        self.assertEqual(sum(1 for v in s.y if isinstance(v, float) and math.isnan(v)),
                         len(s.segments) - 1)

    def test_manual_threshold_and_state_fields(self):
        s = self.cat.build_series(self._field("温度"), threshold_override_ms=50.0)
        self.assertEqual(s.threshold_ms, 50.0)
        self.assertGreater(len(s.segments), 50)
        mode = self._field("模式")
        self.assertEqual(mode.kind, "state")
        self.assertEqual(mode.labels[0], "待机")
        ms = self.cat.build_series(mode)
        self.assertEqual(len(ms.points), 89)
        self.assertTrue(all(p.value in (0, 1, 2, 3) for p in ms.points))

    def test_serial_incomplete_messages_not_points(self):
        # 不完整消息（bad_checksum等）不应产生字段点
        ps = self.cat.build_series(self._field("电压"))
        self.assertEqual(len(ps.points), 89)

    def test_auto_threshold_helper_and_format(self):
        gd = build_group_data(self.msgs)["串口遥测"]
        self.assertGreater(len(gd.incomplete_messages), 0)
        self.assertAlmostEqual(auto_threshold_ms(gd), 600.0, delta=5.0)
        self.assertEqual(format_time_of_day(34200.0), "09:30:00.000")
        self.assertEqual(format_time_of_day(86400.0 + 3661.5), "01:01:01.500")


if __name__ == "__main__":
    unittest.main()
