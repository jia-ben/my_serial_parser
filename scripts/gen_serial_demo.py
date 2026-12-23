"""生成串口占位假数据 samples/serial_demo.log（确定性、可重复）。

流格式：AA 55 | LEN(1) | PAYLOAD(LEN) | CHECKSUM(sum(前 3+LEN 字节)&0xFF)
PAYLOAD：CMD(1) SEQ(2) 温度(int16,0.01℃) 电压(uint16,0.001V) 状态(1，含位域)

数据刻意包含：字节跨行、单行粘两帧、帧头前垃圾字节、坏校验、超时半包、EOF 半包、
两条通道 SERIAL1/SERIAL2（方便演示通道筛选与多数据源波形）。
"""
from __future__ import annotations

import math
import random
import struct
from pathlib import Path

HEADER = b"\xAA\x55"
BASE_SECONDS = 9 * 3600 + 30 * 60  # 09:30:00.000
OUT = Path(__file__).resolve().parent.parent / "samples" / "serial_demo.log"


def fmt_time(sec: float) -> str:
    ms_total = int(round(sec * 1000))
    h, rem = divmod(ms_total, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def make_payload(channel_index: int, i: int) -> bytes:
    if channel_index == 1:
        temp = 26.0 + 7.0 * math.sin(2 * math.pi * i / 38.0)
        volt = 12.0 + 1.6 * math.sin(2 * math.pi * i / 29.0 + 0.4)
        mode = (i // 6) % 4
        alert = 1 if temp > 30.5 else 0
        enable = 1 if i % 21 != 20 else 0
    else:
        temp = 31.0 + 5.0 * math.sin(2 * math.pi * i / 31.0 + 1.0)
        volt = 24.0 + 0.9 * math.sin(2 * math.pi * i / 23.0 + 2.0)
        mode = (i // 9) % 4
        alert = 1 if temp > 33.0 else 0
        enable = 1 if i % 17 != 16 else 0
    temp_raw = int(round(temp * 100))
    volt_raw = int(round(volt * 1000))
    status = (mode & 0x03) | ((alert & 1) << 2) | ((enable & 1) << 3)
    return bytes([1]) + struct.pack(">HhHB", i & 0xFFFF, temp_raw, volt_raw, status)


def make_frame(payload: bytes) -> bytes:
    body = HEADER + bytes([len(payload)]) + payload
    checksum = sum(body) & 0xFF
    return body + bytes([checksum])


def emit_chunks(events, t0: float, data: bytes, rng: random.Random, channel: str) -> None:
    """把一段字节按随机大小切成多条记录（模拟串口分包），时间略递增。"""
    offset = 0
    while offset < len(data):
        size = rng.choice([1, 2, 3, 4, 5, 7, 9])
        chunk = data[offset:offset + size]
        t = t0 + offset * 0.00015
        events.append((t, channel, "RX", chunk))
        offset += size


def gen_channel(events, channel: str, channel_index: int, n_frames: int, offset_s: float, seed: int) -> None:
    rng = random.Random(seed)
    payloads = [make_payload(channel_index, i) for i in range(n_frames)]
    frames = [make_frame(p) for p in payloads]
    i = 0
    while i < n_frames:
        t = BASE_SECONDS + offset_s + i * 0.2
        if channel_index == 1 and i == 10:
            events.append((t - 0.01, channel, "RX", b"\x00\x11\xEE"))  # 帧头前垃圾字节
        if channel_index == 1 and i in (25, 61):
            frames[i] = frames[i][:-1] + bytes([frames[i][-1] ^ 0xFF])  # 坏校验
        if channel_index == 1 and i == 60 and i + 1 < n_frames:
            # 单条记录里粘两帧
            emit_chunks(events, t, frames[60] + frames[61], rng, channel)
            i += 2
            continue
        emit_chunks(events, t, frames[i], rng, channel)
        if channel_index == 1 and i == 50 and i + 1 < n_frames:
            # 发出半个帧，然后约 160ms 没有后续字节 -> 触发 timeout
            partial = HEADER + bytes([len(payloads[51])]) + payloads[51][:3]
            events.append((t + 0.04, channel, "RX", partial))
        i += 1
    # 末尾再发半个帧 -> EOF 时仍是半包
    t_last = BASE_SECONDS + offset_s + (n_frames - 1) * 0.2
    tail = HEADER + bytes([8]) + payloads[0][:2]
    events.append((t_last + 0.15, channel, "RX", tail))


def main() -> None:
    events: list[tuple[float, str, str, bytes]] = []
    gen_channel(events, "SERIAL1", 1, 90, 0.0, seed=20241223)
    gen_channel(events, "SERIAL2", 2, 80, 0.07, seed=20241224)
    events.sort(key=lambda item: (item[0], item[1]))

    lines = [
        "# 串口占位日志（假数据），由 scripts/gen_serial_demo.py 生成，请勿手工修改",
        "# 格式: 时间戳<TAB>通道<TAB>方向<TAB>HEX 字节块",
        "时间戳\t通道\t方向\t数据",
    ]
    for t, channel, direction, chunk in events:
        lines.append(f"{fmt_time(t)}\t{channel}\t{direction}\t{chunk.hex(' ').upper()}")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT} ({len(lines)} lines, {len(events)} records)")


if __name__ == "__main__":
    main()
