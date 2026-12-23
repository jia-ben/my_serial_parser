"""多窗口信号波形窗口（pyqtgraph）。

- 每个窗口 = 一个数据源（批次 + 通道），可多开窗口看不同数据源/不同字段；
- 字段来自协议 describe_fields()，支持数值与枚举/状态；
- 数字量默认阶梯保持（零阶保持）+ 采样点；枚举画成分色阶梯并在 Y 轴显示状态标签；
- 缺口：不完整/失败消息或超过断线阈值 → 曲线断开 + 浅红标记，绝不跨缺口连线；
- 断线阈值：默认按该组完整消息间隔中位数 ×3 自动估计，也可在窗口内手动覆盖；
- 全泳道共享时间轴与联动竖直光标，光标读数显示原始值/物理值/单位/采样时间。
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple, Type

import pyqtgraph as pg
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QPushButton, QSplitter, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from . import db
from .models import BatchInfo, FieldInfo
from .parsers.base import BaseProtocol
from .waveform_data import SeriesData, SignalCatalog, format_time_of_day

# 颜色循环
_COLORS = [
    (0, 114, 189), (217, 83, 25), (237, 177, 32), (126, 47, 142),
    (119, 172, 48), (77, 190, 238), (162, 20, 47), (57, 57, 57),
    (197, 111, 0), (0, 150, 100),
]


def _field_id(info: FieldInfo) -> str:
    return f"{info.group_name}\x1f{info.key}"


class TimeAxisItem(pg.AxisItem):
    """把 X 轴秒数格式化回时:分:秒.毫秒（原始日志时间）。"""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("orientation", "bottom")
        super().__init__(*args, **kwargs)

    def tickStrings(self, values, scale, spacing):
        out = []
        for v in values:
            try:
                out.append(format_time_of_day(v))
            except Exception:
                out.append("")
        return out


class WaveformWindow(QMainWindow):
    def __init__(self, parent, protocols_by_id: Dict[str, Type[BaseProtocol]],
                 initial_batch_id: Optional[int] = None,
                 initial_channel: Optional[str] = None):
        super().__init__(parent)
        self._protocols_by_id = protocols_by_id
        self._catalog: Optional[SignalCatalog] = None
        self._field_by_id: Dict[str, FieldInfo] = {}
        self._checked_ids: set[str] = set()
        self._plot_entries: List[Dict[str, Any]] = []
        self._building_tree = False
        self._origin_s = 0.0
        self._x_extent: Optional[Tuple[float, float]] = None
        self.setWindowTitle("信号波形")
        self.resize(1280, 820)
        self._build_ui()
        self._refresh_batches(select_batch_id=initial_batch_id, preferred_channel=initial_channel)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(6, 6, 6, 6)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("批次:"))
        self.batch_combo = QComboBox()
        self.batch_combo.setMinimumWidth(300)
        self.batch_combo.currentIndexChanged.connect(lambda _: self._reload_channels())
        bar.addWidget(self.batch_combo)

        self.channel_label = QLabel("通道:")
        bar.addWidget(self.channel_label)
        self.channel_combo = QComboBox()
        self.channel_combo.setMinimumWidth(120)
        self.channel_combo.currentIndexChanged.connect(lambda _: self._reload_catalog())
        bar.addWidget(self.channel_combo)
        self.channel_label.setVisible(False)
        self.channel_combo.setVisible(False)

        bar.addSpacing(12)
        self.auto_gap_check = QCheckBox("自动缺口阈值(3×中位周期)")
        self.auto_gap_check.setChecked(True)
        self.auto_gap_check.toggled.connect(self._on_gap_setting_changed)
        bar.addWidget(self.auto_gap_check)
        self.gap_spin = QDoubleSpinBox()
        self.gap_spin.setDecimals(1)
        self.gap_spin.setRange(0.1, 1_000_000.0)
        self.gap_spin.setSingleStep(50.0)
        self.gap_spin.setSuffix(" ms")
        self.gap_spin.setValue(600.0)
        self.gap_spin.setEnabled(False)
        self.gap_spin.valueChanged.connect(self._on_gap_setting_changed)
        bar.addWidget(self.gap_spin)

        self.btn_fit = QPushButton("全览")
        self.btn_fit.clicked.connect(self._fit_all)
        bar.addWidget(self.btn_fit)
        bar.addStretch()
        hint = QLabel("滚轮缩放 · 左键拖动平移 · 右键拖动缩放")
        hint.setStyleSheet("color:#666;")
        bar.addWidget(hint)
        root.addLayout(bar)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索字段…")
        self.search_edit.textChanged.connect(self._on_search)
        left_layout.addWidget(self.search_edit)
        self.field_tree = QTreeWidget()
        self.field_tree.setHeaderLabels(["字段", "单位"])
        self.field_tree.setColumnWidth(0, 170)
        self.field_tree.header().setStretchLastSection(True)
        self.field_tree.itemChanged.connect(self._on_tree_item_changed)
        left_layout.addWidget(self.field_tree)
        self.source_label = QLabel("")
        self.source_label.setWordWrap(True)
        self.source_label.setStyleSheet("color:#555;")
        left_layout.addWidget(self.source_label)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(4, 0, 0, 0)
        self.plot_widget = pg.GraphicsLayoutWidget()
        self.plot_widget.setBackground("w")
        self.plot_widget.scene().sigMouseMoved.connect(self._on_mouse_moved)
        right_layout.addWidget(self.plot_widget, 1)
        self.readout_label = QLabel("在左侧勾选字段后，把鼠标移到波形上查看联动读数。")
        self.readout_label.setTextFormat(Qt.TextFormat.PlainText)
        self.readout_label.setWordWrap(True)
        self.readout_label.setMinimumHeight(72)
        self.readout_label.setStyleSheet(
            "background:#f6f6f6; border:1px solid #ddd; padding:4px; "
            "font-family:Consolas,'Microsoft YaHei',monospace;"
        )
        right_layout.addWidget(self.readout_label)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 4)
        splitter.setSizes([270, 950])
        root.addWidget(splitter, 1)
        self.setCentralWidget(central)
        self.statusBar().showMessage("就绪")

    # ------------------------------------------------------- 数据源与字段目录
    def _refresh_batches(self, select_batch_id: Optional[int] = None,
                         preferred_channel: Optional[str] = None) -> None:
        batches = db.list_batches()
        current = select_batch_id if select_batch_id is not None else self.batch_combo.currentData()
        self.batch_combo.blockSignals(True)
        self.batch_combo.clear()
        for b in batches:
            self.batch_combo.addItem(f"#{b.batch_id}  {b.source_file}  [{b.import_time}]", b.batch_id)
        idx = self.batch_combo.findData(current) if current is not None else -1
        if idx < 0 and self.batch_combo.count() > 0:
            idx = 0
        if idx >= 0:
            self.batch_combo.setCurrentIndex(idx)
        self.batch_combo.blockSignals(False)
        self._reload_channels(preferred_channel)

    def _reload_channels(self, preferred: Optional[str] = None) -> None:
        if preferred is None:
            preferred = self.channel_combo.currentData()
        bid = self.batch_combo.currentData()
        channels = db.list_channels(bid) if bid is not None else []
        # 没有通道信息时：内部用一个空通道作为单一数据源，但不显示通道筛选。
        has_channel_info = bool(channels)
        self.channel_label.setVisible(has_channel_info)
        self.channel_combo.setVisible(has_channel_info)
        self.channel_combo.blockSignals(True)
        self.channel_combo.clear()
        if has_channel_info:
            for c in channels:
                self.channel_combo.addItem(str(c), c)
        else:
            self.channel_combo.addItem("（无通道信息）", "")
        idx = self.channel_combo.findData(preferred) if preferred is not None else -1
        if idx < 0 and self.channel_combo.count() > 0:
            idx = 0
        if idx >= 0:
            self.channel_combo.setCurrentIndex(idx)
        self.channel_combo.blockSignals(False)
        self._reload_catalog()

    def _relog(self) -> None:
        self.field_tree.blockSignals(True)
        self.field_tree.clear()
        self.field_tree.blockSignals(False)

    def _reload_catalog(self) -> None:
        self._checked_ids = set()
        self._field_by_id = {}
        self._catalog = None
        self._x_extent = None
        self._clear_plots()
        bid = self.batch_combo.currentData()
        channel = self.channel_combo.currentData()
        if bid is None or channel is None:
            self._relog()
            self.source_label.setText("当前没有可显示的批次。")
            self.readout_label.setText("没有数据。")
            self.setWindowTitle("信号波形")
            return
        batch = db.get_batch(int(bid))
        if batch is None:
            self._relog()
            self.source_label.setText("所选批次不存在。")
            return
        protocol_cls = self._protocols_by_id.get(batch.protocol_id)
        if protocol_cls is None:
            self._relog()
            msg = (
                f"协议解析器 {batch.protocol_id} 不可用（可能已删除），无法解码字段。"
                "可在主窗口改选协议后重新组帧。"
            )
            self.source_label.setText(msg)
            self.readout_label.setText(msg)
            self.statusBar().showMessage(msg)
            return
        has_channel_info = bool(db.list_channels(int(bid)))
        messages = db.list_protocol_frames(int(bid), str(channel) if (has_channel_info and channel) else None)
        protocol = protocol_cls()
        catalog = SignalCatalog(protocol, messages)
        self._catalog = catalog
        self._field_by_id = {_field_id(fi): fi for fi in catalog.fields()}
        times = [float(m["start_time"]) for m in messages if isinstance(m.get("start_time"), (int, float))]
        self._origin_s = min(times) if times else 0.0

        self.field_tree.blockSignals(True)
        self.field_tree.clear()
        for group in catalog.groups():
            top = QTreeWidgetItem([group, ""])
            top.setFlags(top.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            for fi in catalog.fields_for_group(group):
                child = QTreeWidgetItem([fi.name, fi.unit or ""])
                child.setFlags(child.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                child.setData(0, Qt.ItemDataRole.UserRole, _field_id(fi))
                child.setCheckState(0, Qt.CheckState.Unchecked)
                top.addChild(child)
            self.field_tree.addTopLevelItem(top)
            top.setExpanded(True)
        self.field_tree.blockSignals(False)
        self._on_search(self.search_edit.text())

        channel_line = f" · 通道: {channel}" if has_channel_info and channel else ""
        channel_title = f" [{channel}]" if has_channel_info and channel else ""
        self.source_label.setText(
            f"批次 #{batch.batch_id} · {batch.source_file}\n"
            f"格式: {batch.format_id} v{batch.format_version} · "
            f"协议: {batch.protocol_id} v{batch.protocol_version}{channel_line}\n"
            f"协议帧: {len(messages)} 条（完整 "
            f"{sum(1 for m in messages if m.get('complete'))} 条）\n"
            f"勾选字段后可查看波形；默认阶梯保持，缺口断开。"
        )
        self.setWindowTitle(f"信号波形 - #{batch.batch_id} {batch.source_file}{channel_title}")
        self.readout_label.setText("在左侧勾选字段后，把鼠标移到波形上查看联动读数。")
        self.statusBar().showMessage(
            f"已加载批次 #{batch.batch_id}{(' / ' + str(channel)) if has_channel_info and channel else ''}，"
            f"共 {len(messages)} 条协议帧"
        )
        self._refresh_plots()

    # ---------------------------------------------------------- 字段树交互
    def _on_search(self, text: str) -> None:
        needle = text.strip().lower()
        for i in range(self.field_tree.topLevelItemCount()):
            top = self.field_tree.topLevelItem(i)
            visible_children = 0
            for j in range(top.childCount()):
                child = top.child(j)
                show = not needle or needle in child.text(0).lower() or needle in (child.text(1) or "").lower()
                child.setHidden(not show)
                if show:
                    visible_children += 1
            top.setHidden(visible_children == 0)

    def _on_tree_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._building_tree:
            return
        fid = item.data(0, Qt.ItemDataRole.UserRole)
        if not fid:
            return
        if item.checkState(0) == Qt.CheckState.Checked:
            self._checked_ids.add(fid)
        else:
            self._checked_ids.discard(fid)
        self._refresh_plots()

    def _selected_infos(self) -> List[FieldInfo]:
        if self._catalog is None:
            return []
        return [fi for fi in self._catalog.fields() if _field_id(fi) in self._checked_ids]

    # ------------------------------------------------------------ 绘图
    def _clear_plots(self) -> None:
        self._plot_entries = []
        self.plot_widget.clear()

    def _show_placeholder(self, text: str) -> None:
        self.plot_widget.addLabel(
            text or "在左侧勾选一个或多个字段开始查看波形",
            row=0, col=0, color=(120, 120, 120),
        )

    def _on_gap_setting_changed(self, *args) -> None:
        self.gap_spin.setEnabled(not self.auto_gap_check.isChecked())
        if self._catalog is not None and self._checked_ids:
            self._refresh_plots()

    def _gap_override_ms(self) -> Optional[float]:
        if self.auto_gap_check.isChecked():
            return None
        return float(self.gap_spin.value())

    def _refresh_plots(self) -> None:
        self._clear_plots()
        entries: List[Dict[str, Any]] = []
        if self._catalog is None:
            return
        infos = self._selected_infos()
        if not infos:
            self._show_placeholder("")
            self.readout_label.setText("在左侧勾选字段后，把鼠标移到波形上查看联动读数。")
            self.statusBar().showMessage("请选择要查看的字段")
            return

        override = self._gap_override_ms()
        all_times: List[float] = []
        first_plot = None
        total = len(infos)
        for i, info in enumerate(infos):
            series = self._catalog.build_series(info, override)
            all_times.extend(p.t for p in series.points)
            color = _COLORS[self._plot_index(info) % len(_COLORS)]
            pen = pg.mkPen(color, width=2)
            plot = self.plot_widget.addPlot(row=i, col=0)
            plot.setAxisItems({"bottom": TimeAxisItem()})
            plot.showGrid(x=True, y=True, alpha=0.18)
            plot.setMenuEnabled(False)
            plot.hideButtons()
            label = f"{info.group_name}.{info.name}"
            if info.unit:
                label += f" ({info.unit})"
            plot.setLabel("left", label, color=color)
            if info.kind == "state" and info.labels:
                ticks = [(float(code), str(text)) for code, text in sorted(info.labels.items())]
                plot.getAxis("left").setTicks([ticks])
            if i > 0:
                plot.setXLink(first_plot)
                plot.hideAxis("bottom")
            else:
                first_plot = plot
            if i == total - 1:
                plot.getAxis("bottom").setLabel("时间")

            curve = plot.plot(series.x, series.y, pen=pen, connect="finite")
            scatter = pg.ScatterPlotItem(
                x=[p.t for p in series.points], y=[p.value for p in series.points],
                size=4, pen=pg.mkPen(color, width=1), brush=pg.mkBrush(color),
            )
            plot.addItem(scatter)

            # 不完整/失败消息的缺口阴影
            span = (max(all_times) - min(all_times)) if len(all_times) >= 2 else 1.0
            for s, e, reason in series.gap_spans[:300]:
                width = max((span * 0.004) if span > 0 else 0.02, 0.004)
                if e - s > 0:
                    a, b = s, e
                else:
                    a, b = s - width / 2, s + width / 2
                region = pg.LinearRegionItem(
                    values=(a, b), orientation="vertical", movable=False,
                    brush=pg.mkBrush(255, 70, 70, 32), pen=pg.mkPen(None),
                )
                region.setZValue(-10)
                plot.addItem(region)

            cursor_line = pg.InfiniteLine(
                angle=90, movable=False,
                pen=pg.mkPen((80, 80, 80), width=1, style=Qt.PenStyle.DashLine),
            )
            cursor_line.setZValue(20)
            cursor_line.hide()
            plot.addItem(cursor_line)

            entries.append({
                "info": info,
                "series": series,
                "plot": plot,
                "curve": curve,
                "scatter": scatter,
                "cursor_line": cursor_line,
                "color": color,
                "index": i,
            })

        self._plot_entries = entries
        if entries and all_times:
            self._x_extent = (min(all_times), max(all_times))
        self._fit_all()
        if first_plot is not None:
            try:
                first_plot.vb.sigXRangeChanged.connect(self._on_x_range_changed)
            except Exception:
                pass
        self.statusBar().showMessage(f"显示 {len(infos)} 个字段（阶梯保持；缺口断开）")
        self.readout_label.setText("把鼠标移到波形上查看同一时刻各字段的联动读数。")

    @staticmethod
    def _plot_index(info: FieldInfo) -> int:
        # 简单的稳定颜色：按 group+key 的字符和
        return sum(ord(c) for c in (info.group_name + info.key))

    def _fit_all(self) -> None:
        if not self._plot_entries:
            return
        if self._x_extent is None:
            return
        tmin, tmax = self._x_extent
        span = max(tmax - tmin, 0.001)
        pad = span * 0.03
        first = self._plot_entries[0]["plot"]
        try:
            first.setXRange(tmin - pad, tmax + pad, padding=0.0)
        except Exception:
            pass

    def _on_x_range_changed(self, viewbox=None, x_range=None) -> None:
        """可见区自动 Y 量程：缩放/平移后按当前 X 视窗内的点重算 Y 范围。"""
        if not self._plot_entries:
            return
        if x_range is None:
            try:
                x_range = self._plot_entries[0]["plot"].viewRange()[0]
            except Exception:
                return
        x0, x1 = x_range
        for e in self._plot_entries:
            pts = [p.value for p in e["series"].points if x0 <= p.t <= x1]
            if not pts:
                continue
            lo, hi = min(pts), max(pts)
            if hi == lo:
                pad = max(abs(lo) * 0.05, 0.5)
            else:
                pad = (hi - lo) * 0.12
            try:
                e["plot"].setYRange(lo - pad, hi + pad, padding=0.0)
            except Exception:
                pass

    # ---------------------------------------------------------- 光标联动
    def _on_mouse_moved(self, pos) -> None:
        if not self._plot_entries:
            return
        hit = None
        for e in self._plot_entries:
            try:
                if e["plot"].sceneBoundingRect().contains(pos):
                    hit = e
                    break
            except Exception:
                continue
        if hit is None:
            for e in self._plot_entries:
                e["cursor_line"].hide()
            return
        try:
            mouse_pt = hit["plot"].vb.mapSceneToView(pos)
            x = float(mouse_pt.x())
        except Exception:
            return
        for e in self._plot_entries:
            e["cursor_line"].setPos(x)
            e["cursor_line"].show()
        rel = x - self._origin_s
        if abs(rel) < 0.0005:
            rel = 0.0
        header = (
            f"光标时间 {format_time_of_day(x)}  |  相对批次起点 "
            f"+{rel:.3f} s"
        )
        lines = [header]
        for e in self._plot_entries:
            s: SeriesData = e["series"]
            info = s.info
            name = f"{info.group_name}.{info.name}"
            p = s.value_at(x)
            if p is None:
                lines.append(f"{name} = —（缺口/无数据）")
            else:
                unit = f" {info.unit}" if info.unit else ""
                lines.append(
                    f"{name} = {p.display}{unit}  @ {format_time_of_day(p.t)}"
                    f" (相对 +{p.t - self._origin_s:.3f} s)  原始值: {p.raw}"
                )
        self.readout_label.setText("\n".join(lines))

    # ---------------------------------------------------------- 外部数据变化
    def on_data_changed(self, batch_id: int = -1) -> None:
        """主窗口重新解析/删除批次后刷新本窗口（保持当前批次与通道）。

        只重载本窗口当前批次；其它批次变化只更新下拉选项，避免多窗口相互干扰。
        """
        current_batch = self.batch_combo.currentData()
        current_channel = self.channel_combo.currentData()
        if batch_id == -1 or batch_id == current_batch:
            self._refresh_batches(select_batch_id=current_batch, preferred_channel=current_channel)
            return
        batches = db.list_batches()
        self.batch_combo.blockSignals(True)
        self.batch_combo.clear()
        for b in batches:
            self.batch_combo.addItem(f"#{b.batch_id}  {b.source_file}  [{b.import_time}]", b.batch_id)
        idx = self.batch_combo.findData(current_batch)
        if idx >= 0:
            self.batch_combo.setCurrentIndex(idx)
            self.batch_combo.blockSignals(False)
        else:
            self.batch_combo.blockSignals(False)
            self._refresh_batches(select_batch_id=None, preferred_channel=None)

    def closeEvent(self, event) -> None:  # noqa: N802
        try:
            parent = self.parent()
            if parent is not None and hasattr(parent, "data_changed"):
                parent.data_changed.disconnect(self.on_data_changed)
        except Exception:
            pass
        super().closeEvent(event)
