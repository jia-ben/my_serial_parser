from parsers.base import BaseProtocol, GroupSpec, FieldDef, MessageSchema

class Demo200Protocol(BaseProtocol):
    name = "Demo"

    GROUPS = [
        GroupSpec(name="group_cmd",      base_id= 0x000,count=4, timeout_ms=50),
        GroupSpec(name="group_cd",       base_id=0x080,count=3, timeout_ms=50),
        GroupSpec(name="group_tele",     base_id=0x100,count=4, timeout_ms=50),
        GroupSpec(name="group_tele_ack", base_id=0x180,count=4, timeout_ms=50),
        GroupSpec(name="group_state",    base_id=0x200,count=4, timeout_ms=50),
        GroupSpec(name="group_version",  base_id=0x280,count=2, timeout_ms=50),
        GroupSpec(name="group2_cmd",      base_id= 0x020,count=4, timeout_ms=50),
        GroupSpec(name="group2_cd",       base_id=0x0a0,count=4, timeout_ms=50),
        GroupSpec(name="group2_tele",     base_id=0x120,count=4, timeout_ms=50),
        GroupSpec(name="group2_tele_ack", base_id=0x1a0,count=4, timeout_ms=50),
        GroupSpec(name="group2_state",    base_id=0x220,count=4, timeout_ms=50),
        GroupSpec(name="group2_version",  base_id=0x2a0,count=2, timeout_ms=50)
    ]

    SCHEMAS = [
        MessageSchema("Demo", "group_cmd", [
            FieldDef(name="时间",offset=0,length=4,dtype="uint32",endian="big",scale=0.0001,unit="s"),
            FieldDef(name="类型",offset=4,length=1,dtype="bytes",endian="big", scale=1, unit="0x92:命令;0x93:应答"),
            FieldDef(name="帧ID",offset=5, length=1, dtype="uint8", endian="big", scale=1,unit=""),
            FieldDef(name="系统周期号",offset=6, length=4, dtype="uint32", endian="big", scale=1, unit=""),
            FieldDef(name="系统时钟",offset=10, length=4, dtype="uint32", endian="big", scale=1, unit=""),
            FieldDef(name="命令码",
                     offset=14, 
                     length=16, 
                     dtype="bytes", 
                     endian="big", 
                     scale=1, 
                     unit=""
                     ),
            FieldDef(name="CRC",
                     offset=30, 
                     length=2, 
                     dtype="uint16", 
                     endian="big", 
                     scale=1, 
                     unit="crc"
                     )
        ]),
        MessageSchema("Demo", "group_cd", [
            FieldDef(name="时间",offset=0,length=4,dtype="uint32",endian="big",scale=0.0001,unit="s"),
            FieldDef(name="类型",offset=4,length=1,dtype="bytes",endian="big", scale=1, unit=""),
            FieldDef(name="ID",offset=5, length=1, dtype="uint8", endian="big", scale=1,unit=""),
            FieldDef(name="报文ID",offset=6,length=2,dtype="bytes",endian="big", scale=1, unit=""),
            FieldDef(name="应答器ID",offset=8,length=2,dtype="bytes",endian="big", scale=1, unit=""),
            FieldDef(name="应答器类型",offset=10,length=2,dtype="bytes",endian="big", scale=1, unit=""),
            
            FieldDef(name="系统周期号",offset=8, length=4, dtype="uint32", endian="big", scale=1, unit=""),
            FieldDef(name="系统时钟",offset=12, length=4, dtype="uint32", endian="big", scale=1, unit=""),
            FieldDef(name="电源板状态",offset=16, length=2, dtype="bytes", endian="big", scale=1, unit=""),
            FieldDef(name="功放板状态",offset=18, length=2, dtype="bytes", endian="big", scale=1, unit=""),
            FieldDef(name="接收板状态",offset=20, length=2, dtype="bytes", endian="big", scale=1, unit=""),
            FieldDef(name="保留",offset=22, length=2, dtype="bytes", endian="big", scale=1, unit=""),
            FieldDef(name="处理器板",offset=24, length=4, dtype="bytes", endian="big", scale=1, unit=""),
            FieldDef(name="保留",offset=28, length=2, dtype="bytes", endian="big", scale=1, unit=""),
            FieldDef(name="CRC",offset=30, length=2, dtype="bytes", endian="big", scale=1, unit=""),
        ]),
        MessageSchema("Demo", "group_state", [
            FieldDef(name="时间",offset=0,length=4,dtype="uint32",endian="big",scale=0.0001,unit="s"),
            FieldDef(name="类型",offset=4,length=1,dtype="uint8",endian="big", scale=1,enum_map={0x90: "数据", 0x91: "应答"}),
            FieldDef(name="ID",offset=5, length=1, dtype="uint8", endian="big", scale=1,unit=""),
            FieldDef(name="保留",offset=6,length=2,dtype="bytes",endian="big", scale=1, unit=""),
            FieldDef(name="系统周期号",offset=8, length=4, dtype="uint32", endian="big", scale=1, unit=""),
            FieldDef(name="系统时钟",offset=12, length=4, dtype="uint32", endian="big", scale=1, unit=""),
            FieldDef(name="电源板状态",offset=16, length=2, dtype="bytes", endian="big", scale=1, unit=""),
            FieldDef(name="功放板状态",offset=18, length=2, dtype="bytes", endian="big", scale=1, unit=""),
            FieldDef(name="接收板状态",offset=20, length=2, dtype="bytes", endian="big", scale=1, unit=""),
            FieldDef(name="保留",offset=22, length=2, dtype="bytes", endian="big", scale=1, unit=""),
            FieldDef(name="处理器板",offset=24, length=4, dtype="bytes", endian="big", scale=1, unit=""),
            FieldDef(name="保留",offset=28, length=2, dtype="bytes", endian="big", scale=1, unit=""),
            FieldDef(name="CRC",offset=30, length=2, dtype="bytes", endian="big", scale=1, unit=""),
        ]),
    ]

    def get_groups(self):
        return self.GROUPS

    def get_schemas(self):
        return self.SCHEMAS