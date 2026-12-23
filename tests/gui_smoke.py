"""离屏 GUI 冒烟脚本（可选，手动运行）：

    $env:QT_QPA_PLATFORM='offscreen'; python tests/gui_smoke.py

覆盖主窗口、通道筛选、字段解码、波形窗口、联动读数、串口缺口、手动阈值。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def main() -> int:
    from any_protocol import db
    from any_protocol.engine import import_file
    from any_protocol.logformats.serial_demo_text import SerialDemoTextFormat
    from any_protocol.logformats.vector_asc import VectorAscFormat
    from any_protocol.logformats.wzl_can_txt import WzlCanTxtFormat
    from any_protocol.parsers.demo import Demo200Protocol
    from any_protocol.parsers.serial_demo import SerialDemoProtocol

    tmp = tempfile.mkdtemp()
    db.DB_PATH = os.path.join(tmp, "gui_smoke.db")
    db.init_db()
    import_file(WzlCanTxtFormat, Demo200Protocol, ROOT / "samples" / "Frame(0-9999).txt", "Frame(0-9999).txt")
    import_file(SerialDemoTextFormat, SerialDemoProtocol, ROOT / "samples" / "serial_demo.log", "serial_demo.log")
    import_file(VectorAscFormat, Demo200Protocol, ROOT / "samples" / "sample.asc", "sample.asc")

    from PyQt6.QtCore import QPointF, Qt
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from any_protocol import main_window as main
    from any_protocol.waveform import WaveformWindow

    win = main.MainWindow()
    win.show()
    app.processEvents()
    assert win.batch_combo.count() == 3
    assert [win.proto_combo.itemText(i) for i in range(win.proto_combo.count())] == [
        "Demo CAN（样例） v1.1", "串口 Demo（占位） v1.0",
    ]
    assert [win.import_format_combo.itemText(i) for i in range(win.import_format_combo.count())] == [
        "自动识别", "Vector ASC v1.0", "串口占位文本（假数据） v1.0", "周立功 CAN 文本 v1.0",
    ]

    win.tabs.setCurrentIndex(1)
    app.processEvents()
    win.batch_combo.setCurrentIndex(win.batch_combo.findData(1))
    app.processEvents()
    assert win.proto_model.rowCount() == 24
    # 公共列 + 协议声明的 extra 动态列；样例 CAN 日志没有通道信息 -> 不出现通道列/筛选
    raw_headers = [win.raw_model.headerData(i, Qt.Orientation.Horizontal)
                   for i in range(win.raw_model.columnCount())]
    assert raw_headers == ["时间戳", "序号", "方向", "ID", "帧格式", "帧类型", "长度", "原始字节"], raw_headers
    proto_headers = [win.proto_model.headerData(i, Qt.Orientation.Horizontal)
                     for i in range(win.proto_model.columnCount())]
    assert proto_headers == ["组名", "基址ID", "起始时间", "结束时间", "完整", "断帧原因", "帧数", "拼接字节"], proto_headers
    # extra 动态列的值来自 extra_json
    assert win.raw_model.data(win.raw_model.index(0, 3)) == "0x00000200"
    assert win.raw_model.data(win.raw_model.index(0, 7)) == "F5 1A 02 48 91 D1 00 00"
    assert win.proto_model.data(win.proto_model.index(0, 1)) == "0x200"
    channels = [win.channel_combo.itemText(i) for i in range(win.channel_combo.count())]
    assert channels == [], channels
    assert win.channel_combo.isHidden() and win.channel_label.isHidden()

    win.proto_table.selectRow(0)
    app.processEvents()
    assert win.field_table.rowCount() == 13
    assert win.field_header.text().startswith("group_state")
    assert not win.field_header.text().startswith("[")
    assert win.field_table.item(1, 2).text() == "145 (应答)"

    # 波形窗口：独立顶层窗口；无通道信息时内部作为单一数据源
    win.on_open_waveform()
    app.processEvents()
    wave = win._wave_windows[-1]
    assert isinstance(wave, WaveformWindow)
    assert wave.batch_combo.currentData() == 1
    assert wave.channel_combo.currentData() == ""
    assert wave.channel_combo.isHidden() and wave.channel_label.isHidden()
    assert wave.field_tree.topLevelItemCount() == 2
    top = wave.field_tree.topLevelItem(0)
    assert top.text(0) == "group_state"
    assert top.childCount() == 5

    # 勾选时间字段 → 有图、阶梯几何、联动光标读数
    top.child(0).setCheckState(0, Qt.CheckState.Checked)
    app.processEvents()
    assert len(wave._plot_entries) == 1
    e = wave._plot_entries[-1]
    s = e["series"]
    assert len(s.points) == 11 and len(s.segments) == 1
    assert len(s.x) == 21  # 1 + 2*(n-1)
    p = s.points[1]
    wave._on_mouse_moved(e["plot"].vb.mapViewToScene(QPointF(p.t, p.value)))
    app.processEvents()
    text = wave.readout_label.text()
    assert "group_state.时间" in text and "原始值" in text, text

    # Vector ASC 样例：自动识别格式（批次 3），真实通道 can1，动态 CAN extra 列
    win.batch_combo.setCurrentIndex(win.batch_combo.findData(3))
    app.processEvents()
    assert win.raw_model.rowCount() == 10
    assert win.proto_model.rowCount() == 10   # 样例 ID(0x210..) 不属于 Demo 分组 -> 未分组
    asc_raw_headers = [win.raw_model.headerData(i, Qt.Orientation.Horizontal)
                       for i in range(win.raw_model.columnCount())]
    assert asc_raw_headers == ["通道", "时间戳", "序号", "方向", "ID", "帧格式", "帧类型", "长度", "原始字节"], asc_raw_headers
    channels = [win.channel_combo.itemText(i) for i in range(win.channel_combo.count())]
    assert channels == ["全部通道", "can1"], channels
    assert not win.channel_combo.isHidden()
    assert win.raw_model.data(win.raw_model.index(0, 0)) == "can1"
    assert win.raw_model.data(win.raw_model.index(0, 4)) == "0x210"
    assert win.raw_model.data(win.raw_model.index(0, 1)) == "0.000000"
    assert win.batch_combo.currentText().endswith("sample.asc")
    info = win.browse_info_label.text()
    assert "Vector ASC" in info and "周立功" not in info, info
    win.batch_combo.setCurrentIndex(win.batch_combo.findData(1))
    app.processEvents()

    # 同一数据源再开第二个窗口（不同字段）——多窗口互不影响
    win.on_open_waveform()
    app.processEvents()
    wave2 = win._wave_windows[-1]
    assert wave2 is not wave
    assert wave2.channel_combo.currentData() == ""

    # 有通道信息的串口占位批次：浏览器显示通道筛选并可按通道过滤
    win.batch_combo.setCurrentIndex(win.batch_combo.findData(2))
    app.processEvents()
    channels = [win.channel_combo.itemText(i) for i in range(win.channel_combo.count())]
    assert channels == ["全部通道", "SERIAL1", "SERIAL2"], channels
    assert not win.channel_combo.isHidden() and not win.channel_label.isHidden()
    raw_headers = [win.raw_model.headerData(i, Qt.Orientation.Horizontal)
                   for i in range(win.raw_model.columnCount())]
    assert raw_headers == ["通道", "时间戳", "序号", "方向", "原始字节"], raw_headers
    proto_headers = [win.proto_model.headerData(i, Qt.Orientation.Horizontal)
                     for i in range(win.proto_model.columnCount())]
    assert proto_headers == ["通道", "组名", "起始时间", "结束时间", "完整", "断帧原因", "帧数", "拼接字节"], proto_headers
    win.channel_combo.setCurrentIndex(win.channel_combo.findData("SERIAL1"))
    app.processEvents()
    assert win.proto_model.rowCount() == 92
    assert win.proto_model.data(win.proto_model.index(0, 0)) == "SERIAL1"

    # 串口占位批次：通道选择 + 温度缺口/状态字段
    wave.batch_combo.setCurrentIndex(wave.batch_combo.findData(2))
    app.processEvents()
    assert wave.channel_combo.currentData() == "SERIAL1"
    assert not wave.channel_combo.isHidden() and not wave.channel_label.isHidden()
    top = wave.field_tree.topLevelItem(0)
    names = [top.child(j).text(0) for j in range(top.childCount())]
    assert names == ["命令", "序号", "温度", "电压", "模式", "告警", "使能", "保留位"], names
    for j in range(top.childCount()):
        if top.child(j).text(0) == "温度":
            top.child(j).setCheckState(0, Qt.CheckState.Checked)
    app.processEvents()
    e = wave._plot_entries[-1]
    s = e["series"]
    assert len(s.points) == 89
    assert len(s.segments) == 3
    assert any(reason == "bad_checksum" for _, _, reason in s.gap_spans)
    assert s.value_at(34205.0005) is None
    assert any(reason == "timeout" for _, _, reason in s.gap_spans)
    assert abs((s.auto_threshold_ms or 0) - 600.0) < 5.0

    wave.auto_gap_check.setChecked(False)
    wave.gap_spin.setValue(50.0)
    app.processEvents()
    assert wave._plot_entries[-1]["series"].threshold_ms == 50.0
    assert len(wave._plot_entries[-1]["series"].segments) > 50

    win.close()
    app.processEvents()
    print("GUI smoke OK; temp dir:", tmp)
    return 0


if __name__ == "__main__":
    sys.exit(main())
