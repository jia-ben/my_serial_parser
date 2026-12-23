"""波形数据模型（不依赖 Qt / pyqtgraph，便于单元测试）。

核心语义：
- 每个字段是一条**不规则时间采样序列**，点来自完整、成功解码的协议帧；
- 默认显示为阶梯保持（zero-order hold）：一个采样值保持到下一条完整消息；
- 缺口：不完整/失败的消息或超阈值的时间间隔会切断曲线，绝不跨缺口连线；
- 断线阈值与组帧 timeout 无关：默认 = 3 × 该组完整消息间隔中位数（可由窗口覆盖）。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from statistics import median
from typing import Any, Dict, List, Optional, Tuple

from .models import FieldInfo, ProtocolFrame
from .parsers.base import BaseProtocol


def format_time_of_day(seconds: float) -> str:
    """把秒数格式化成 HH:MM:SS.mmm（按 24 小时取模，超过 86400 视作次日）。"""
    ms_total = int(round(float(seconds) * 1000)) % 86400000
    h, rem = divmod(ms_total, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


@dataclass
class GroupData:
    group_name: str
    complete_messages: List[Dict[str, Any]] = field(default_factory=list)
    incomplete_messages: List[Dict[str, Any]] = field(default_factory=list)
    complete_times: List[float] = field(default_factory=list)
    median_period: Optional[float] = None       # 秒


@dataclass
class SeriesPoint:
    t: float
    value: float
    display: str
    raw: str = ""


@dataclass
class SeriesData:
    info: FieldInfo
    points: List[SeriesPoint]
    segments: List[List[SeriesPoint]]
    x: List[float]                       # 阶梯线顶点（段间一个 NaN 断开）
    y: List[float]
    auto_threshold_ms: Optional[float]   # 3×中位周期；无法估计时为 None
    threshold_ms: Optional[float]        # 实际使用的阈值（手动值或自动值）
    gap_spans: List[Tuple[float, float, str]] = field(default_factory=list)

    def value_at(self, cursor_t: float) -> Optional[SeriesPoint]:
        """联动光标读数：返回光标所在阶梯的值；落在缺口/序列之外返回 None。"""
        for seg in self.segments:
            if not seg:
                continue
            if seg[0].t <= cursor_t <= seg[-1].t:
                found = None
                for p in seg:
                    if p.t <= cursor_t:
                        found = p
                    else:
                        break
                if found is not None:
                    return found
        return None


def build_group_data(messages: List[Dict[str, Any]]) -> Dict[str, GroupData]:
    """把协议帧字典列表按组名归类（输入按时间排序）。"""
    groups: Dict[str, GroupData] = {}
    for m in messages:
        name = m.get("group_name") or ""
        gd = groups.setdefault(name, GroupData(group_name=name))
        t0 = m.get("start_time")
        if bool(m.get("complete")):
            gd.complete_messages.append(m)
            if isinstance(t0, (int, float)):
                gd.complete_times.append(float(t0))
        else:
            gd.incomplete_messages.append(m)

    for gd in groups.values():
        gd.complete_times.sort()
        diffs = [
            b - a for a, b in zip(gd.complete_times, gd.complete_times[1:])
            if b - a > 0
        ]
        gd.median_period = float(median(diffs)) if diffs else None
        gd.complete_messages.sort(key=lambda m: (m.get("start_time") if isinstance(m.get("start_time"), (int, float)) else math.inf, m.get("id", 0)))
    return groups


def auto_threshold_ms(group: GroupData, multiplier: float = 3.0) -> Optional[float]:
    if group.median_period is None:
        return None
    return group.median_period * multiplier * 1000.0


def message_to_protocol_frame(m: Dict[str, Any]) -> ProtocolFrame:
    return ProtocolFrame(
        group_name=m.get("group_name") or "",
        frames=[],
        complete=bool(m.get("complete")),
        reason=m.get("reason") or "",
        start_ts=m.get("start_ts") or "",
        end_ts=m.get("end_ts") or "",
        raw_hex=m.get("raw_hex") or "",
        channel=m.get("channel") or "",
        start_time=m.get("start_time"),
        end_time=m.get("end_time"),
        extra=dict(m.get("extra") or {}),
    )


def _incomplete_span(m: Dict[str, Any]) -> Optional[Tuple[float, float, str]]:
    s = m.get("start_time")
    e = m.get("end_time")
    if not isinstance(s, (int, float)):
        s = e if isinstance(e, (int, float)) else None
    if not isinstance(e, (int, float)):
        e = s
    if s is None or e is None:
        return None
    if e < s:
        s, e = e, s
    return float(s), float(e), str(m.get("reason") or "incomplete")


class SignalCatalog:
    """一个「批次 + 通道」的信号目录/序列构建器。"""

    def __init__(self, protocol: BaseProtocol, messages: List[Dict[str, Any]]):
        self.protocol = protocol
        self.messages = list(messages)
        self.group_data = build_group_data(self.messages)
        self._field_infos: List[FieldInfo] = [
            fi for fi in (protocol.describe_fields() or [])
            if fi.group_name in self.group_data and fi.plottable
        ]
        self._decoded: Dict[str, Tuple[Dict[str, List[SeriesPoint]], Dict[str, List[float]]]] = {}

    def fields(self) -> List[FieldInfo]:
        return list(self._field_infos)

    def fields_for_group(self, group_name: str) -> List[FieldInfo]:
        return [fi for fi in self._field_infos if fi.group_name == group_name]

    def groups(self) -> List[str]:
        # 只保留有可绘字段的组（组内字段顺序与 schema 一致）
        seen: List[str] = []
        for fi in self._field_infos:
            if fi.group_name not in seen:
                seen.append(fi.group_name)
        return seen

    def _decode_group(self, group_name: str):
        if group_name in self._decoded:
            return self._decoded[group_name]
        gd = self.group_data.get(group_name)
        infos = self.fields_for_group(group_name)
        keys = [fi.key for fi in infos]
        points: Dict[str, List[SeriesPoint]] = {k: [] for k in keys}
        invalid: Dict[str, List[float]] = {k: [] for k in keys}
        if gd is not None:
            for m in gd.complete_messages:
                t = m.get("start_time")
                if not isinstance(t, (int, float)):
                    continue
                t = float(t)
                try:
                    decoded = self.protocol.decode(message_to_protocol_frame(m)) or []
                except Exception:
                    for k in keys:
                        invalid[k].append(t)
                    continue
                by_key = {f.key: f for f in decoded}
                for k in keys:
                    f = by_key.get(k)
                    if f is None or f.value is None or isinstance(f.value, bool) \
                            or not isinstance(f.value, (int, float)):
                        invalid[k].append(t)
                        continue
                    points[k].append(SeriesPoint(
                        t=t, value=float(f.value), display=str(f.display),
                        raw=str(f.raw_value),
                    ))
        self._decoded[group_name] = (points, invalid)
        return points, invalid

    def build_series(self, info: FieldInfo, threshold_override_ms: Optional[float] = None) -> SeriesData:
        gd = self.group_data.get(info.group_name) or GroupData(group_name=info.group_name)
        points_by_key, invalid_by_key = self._decode_group(info.group_name)
        points = points_by_key.get(info.key, [])
        invalid_times = invalid_by_key.get(info.key, [])

        auto_ms = auto_threshold_ms(gd)
        threshold_ms = threshold_override_ms if threshold_override_ms is not None else auto_ms
        threshold_s = threshold_ms / 1000.0 if threshold_ms is not None else None

        gaps: List[Tuple[float, float, str]] = []
        for m in gd.incomplete_messages:
            span = _incomplete_span(m)
            if span is not None:
                gaps.append(span)
        for t in invalid_times:
            gaps.append((t, t, "decode_error"))

        def crosses_break(t_prev: float, t_cur: float) -> bool:
            if threshold_s is not None and (t_cur - t_prev) > threshold_s:
                return True
            if any(t_prev < t < t_cur for t in invalid_times):
                return True
            for s, e, _reason in gaps:
                if t_prev < s < t_cur or t_prev < e < t_cur:
                    return True
            return False

        segments: List[List[SeriesPoint]] = []
        current: List[SeriesPoint] = []
        prev_t: Optional[float] = None
        for p in points:
            if prev_t is not None and crosses_break(prev_t, p.t):
                if current:
                    segments.append(current)
                current = []
            current.append(p)
            prev_t = p.t
        if current:
            segments.append(current)

        # 阶梯保持几何：segment 内 (t0,v0) -> (t1,v0) -> (t1,v1) ...
        xs: List[float] = []
        ys: List[float] = []
        for si, seg in enumerate(segments):
            if si > 0:
                xs.append(float("nan"))
                ys.append(float("nan"))
            xs.append(seg[0].t)
            ys.append(seg[0].value)
            for prev_p, p in zip(seg, seg[1:]):
                xs.append(p.t)
                ys.append(prev_p.value)
                xs.append(p.t)
                ys.append(p.value)

        return SeriesData(
            info=info,
            points=list(points),
            segments=segments,
            x=xs,
            y=ys,
            auto_threshold_ms=auto_ms,
            threshold_ms=threshold_ms,
            gap_spans=sorted(gaps, key=lambda g: (g[0], g[1])),
        )
