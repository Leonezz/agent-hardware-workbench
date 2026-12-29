#!/usr/bin/env python3
"""G1 电气接口回归。python3 -B hardware/tools/check_interfaces.py [--self-test]

只在内存中构造器件表，不加载 PCB、KiCad 或第三方库。按实物脚号追踪通道，
不从生成器复用 MCU_MAP、pinmap、边口表或逻辑器件接线函数。Rust / RTL 仅
提取本项目使用的声明和表达式。遇到无法识别的写法时中止，需人工复核。
这不是芯片手册、时序、电气极限、实装方向或运行时功能的验证。
"""
import argparse
import re
import sys
from collections import defaultdict
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(TOOLS))
from build import circuit


class Mismatch(ValueError):
    pass


def require(ok, what):
    if not ok:
        raise Mismatch(what)


def same(where, actual, expected):
    if actual != expected:
        raise Mismatch(f"{where}  读取 {actual!r}，期望 {expected!r}")


def compact(s):
    return re.sub(r"\s+", "", s)


def number(s):
    return int(s.replace("_", ""), 0)


class Source:
    """限制在单个函数内匹配调用，忽略注释、空白、换行和尾逗号。"""
    def __init__(self, name, text):
        self.name = name
        if name.endswith((".toml", ".sh", ".pcf")):
            self.text = re.sub(r"(?m)^[ \t]*#.*$", "", text)
        else:
            self.text = re.sub(r"//[^\n]*|/\*.*?\*/", "", text, flags=re.S)

    def one(self, expr):
        hits = re.findall(expr, self.text, re.S)
        same(f"{self.name} /{expr}/ 匹配数", len(hits), 1)
        return hits[0]

    def fn(self, name):
        start = re.search(r"\bfn\s+" + name + r"\b[^{}]*\{", self.text)
        require(start, f"{self.name} 缺少函数 {name}")
        depth = 1
        for i in range(start.end(), len(self.text)):
            depth += (self.text[i] == "{") - (self.text[i] == "}")
            if depth == 0:
                return Source(f"{self.name}::{name}", self.text[start.end():i])
        raise Mismatch(f"{self.name} {name} 函数体不完整")

    def const(self, name):
        return number(self.one(r"\bconst\s+" + name + r"\s*:\s*\w+\s*=\s*([\w]+)\s*;"))

    def ordered(self, *steps):
        s = re.sub(r",(?=[)\]])", "", compact(self.text))
        offset = 0
        for step in steps:
            token = compact(step)
            pos = s.find(token, offset)
            require(pos >= 0, f"{self.name} 缺少或次序异常 {step}")
            offset = pos + len(token)


def sources():
    paths = {k: f"firmware/board/src/{k}.rs" for k in ("lib", "system", "flash", "ports", "slot")}
    paths.update({k: f"firmware/board/src/bin/g1-{k}.rs" for k in ("boot", "app")})
    paths.update({k: f"firmware/device/src/{k}.rs" for k in ("guard", "io", "node", "bench", "power")})
    paths.update(link="protocol/src/link.rs", rtl="hardware/logic/guard.v",
                 pcf="hardware/logic/guard.pcf", synth="hardware/logic/verify.sh",
                 features="firmware/board/Cargo.toml")
    return {k: Source(path, (ROOT / path).read_text(encoding="utf-8")) for k, path in paths.items()}


G, A, B, F, V = "GND", "AON3V3", "BOOT3V3", "FP3V3", "F_MAIN_3V3"
SIDES = "NESW"


def net(part, pin):
    require(str(pin) in part.pins, f"{part.ref}.{pin} 未定义")
    return part.pins[str(pin)][1]


class Board:
    """按器件封装的物理脚组合建立索引，跨器件匹配带使能、供电域的通路。"""
    channels = {
        # (input, output, enable, VCC), 先检查两组 OE，各通道不能借用另一组。
        "SN74LVC244APWR": [(2, 18, 1, 20), (4, 16, 1, 20), (6, 14, 1, 20), (8, 12, 1, 20),
                          (11, 9, 19, 20), (13, 7, 19, 20), (15, 5, 19, 20), (17, 3, 19, 20)],
        "TMUX1511PWR": [(2, 3, 1, 14), (5, 6, 4, 14), (9, 8, 10, 14), (12, 11, 13, 14)],
        "SN74LVC2G17DBVR": [(1, 6, 5), (3, 4, 5)],
        "SN74LVC11APWR": [(1, 2, 13, 12, 14), (3, 4, 5, 6, 14), (9, 10, 11, 8, 14)],
        "SN74HCS74PWR": [(1, 2, 3, 4, 5, 6, 14), (13, 12, 11, 10, 9, 8, 14)],
        "SN74HCS08PWR": [(1, 2, 3, 14), (4, 5, 6, 14), (9, 10, 8, 14), (12, 13, 11, 14)],
        "SN74HCS14PWR": [(1, 2, 14), (3, 4, 14), (5, 6, 14), (9, 8, 14), (11, 10, 14), (13, 12, 14)],
    }
    channels["SN74LV14APWR"] = channels["SN74HCS14PWR"]
    channels["SN74HCS32PWR"] = channels["SN74HCS08PWR"]

    def __init__(self, c):
        self.name, self.parts = c.name, c.parts
        self.routes = defaultdict(list)
        self.passives = defaultdict(list)
        self.contacts = defaultdict(set)
        for p in self.parts.values():
            if p.dnp:
                continue
            for pad, (_, signal) in p.pins.items():
                if signal is not None:
                    self.contacts[signal].add((p.ref, pad))
            for row in self.channels.get(p.value, []):
                gnd = {20: 10, 14: 7, 5: 2}[row[-1]]
                same(f"{self.name}/{p.ref}.{gnd}", net(p, gnd), G)
                self.routes[p.value, tuple(net(p, i) for i in row)].append(p.ref)
            if p.ref[0] in "RC" and len(p.pins) == 2:
                self.passives[p.ref[0], frozenset((net(p, 1), net(p, 2)))].append(p)

    def part(self, ref, value):
        p = self.parts.get(ref)
        require(p and not p.dnp, f"{self.name}/{ref} 缺失或 DNP")
        same(f"{self.name}/{ref}", p.value, value)
        return p

    def pins(self, ref, value, expected):
        p = self.part(ref, value)
        if not isinstance(expected, dict):
            if isinstance(expected, str):
                expected = [None if x == "-" else x for x in expected.split()]
            same(f"{self.name}/{ref} 脚数", len(p.pins), len(expected))
            expected = dict(enumerate(expected, 1))
        for pin, wanted in expected.items():
            same(f"{self.name}/{ref}.{pin}", net(p, pin), wanted)
        return p

    def path(self, value, *nodes):
        matches = self.routes[value, nodes]
        same(f"{self.name}/{value} {nodes} 通路数", len(matches), 1)

    def via(self, src, dst, value, kind="R"):
        matches = self.passives[kind, frozenset((src, dst))]
        same(f"{self.name} {src} ↔ {dst} {kind}", [m.value.split()[0] for m in matches], [value])

    def mux(self, src, dst, gate, rail=A):
        self.path("TMUX1511PWR", src, dst, gate, rail)

    def buffer(self, src, dst, oe, rail):
        self.path("SN74LVC244APWR", src, dst, oe, rail)


def check_connectors(base, core, io):
    # 连接器契约独立于设计生成器。两板同时改错同一针也应失败。
    for card, ref, value, pins in (
        (core, "J8", "JR28", """ROOT20 ROOT20 GND GND SYS5 SYS5 AON3V3 GND STOP_OK ROOT_N
          USB_DP USB_DM GND HOST_VBUS_OK P4_AP P4_AN P4_BP P4_BN GND GND
          P4_CP P4_CN P4_DP P4_DN SYS_SCL SYS_SDA PD_OK GND"""),
        (io, "J7", "F24", """GND ID_3V3 ID_CTL_SCL ID_CTL_SDA GND F_MAIN_3V3 F_MAIN_5V
          F_MAIN_5V GND SPI_SCK SPI_MOSI SPI_MISO SPI_CS_N GND IRQ_N RESET_N PERMIT
          HEALTH SYNC TRIG EVENT GND FLEX0 FLEX1"""),
    ):
        for b in (base, card):
            p = b.pins(ref, value, pins)
            for signal in set(pins.split()):
                require(any(r != ref for r, _ in b.contacts[signal]),
                        f"{b.name}/{ref} {signal} 只连接到自身")
    # E28 同一全局脚序。只允许 DET、全双工 UART 对向交叉，不翻转其他信号。
    edge = """GND AP AN GND BP BN GND CP CN GND DP DN DET_S DET_RET
              GND MAIN MAIN GND AUX TXP TXN RXP RXN RUN_OK HEALTH_OK SYNC TRIG EVENT""".split()
    for i, side in enumerate(SIDES):
        order = list(edge)
        if side in "SW":
            order[12:14] = ("DET_RET", "DET_S")
            order[19:23] = ("RXP", "RXN", "TXP", "TXN")
        base.pins(f"J{i+1}", f"E28-{side}", [f"{side}_{x}" if x != G else G for x in order])


def check_mcu(base, src):
    # WCH LQFP100 封装序号与逻辑端口相互独立，尤其不能把专用 OSC 误作 PD0/1。
    package = """PE2 PE3 PE4 PE5 PE6 VBAT PC13 PC14 PC15 VSS VDD OSC_IN OSC_OUT NRST PC0 PC1 PC2 PC3 VSSA VREF- VREF+ VDDA PA0 PA1 PA2
         PA3 VSS VDD PA4 PA5 PA6 PA7 PC4 PC5 PB0 PB1 PB2 PE7 PE8 PE9 PE10 PE11 PE12 PE13 PE14 PE15 PB10 PB11 VSS VIO
         PB12 PB13 PB14 PB15 PD8 PD9 PD10 PD11 PD12 PD13 PD14 PD15 PC6 PC7 PC8 PC9 PA8 PA9 PA10 PA11 PA12 SWDIO NC VSS VDD
         SWCLK PA15 PC10 PC11 PC12 PD0 PD1 PD2 PD3 PD4 PD5 PD6 PD7 PB3 PB4 PB5 PB6 PB7 BOOT0 PB8 PB9 PE0 PE1 VSS VIO""".split()
    mcu = base.part("U1", "CH32V307VCT6")
    same("base/U1 LQFP100", len(mcu.pins), 100)
    binding = {}

    def connect(pin, signal):
        require(pin in package and pin not in binding, f"base/U1 未知或重复使用 {pin}")
        binding[pin] = signal

    for signal, pins in [(A, "VDD VIO VBAT"), (G, "VSS VSSA VREF-"), ("VDDA", "VDDA VREF+"),
                         ("HSE_IN", "OSC_IN"), ("HSE_OUT", "OSC_OUT"), ("RESET_OK", "NRST"),
                         ("BOOT1", "PB2"), ("BOOT0", "BOOT0"), ("SWDIO", "SWDIO"), ("SWCLK", "SWCLK")]:
        for pin in pins.split():
            connect(pin, signal)
    base.pins("Y1", "8MHz CL12p", "HSE_IN GND HSE_OUT GND")
    base.pins("U2", "TPS3828-33DBVR", "RESET_OK GND MR_N WDI AON3V3")
    for sig in ("RESET_OK", "MR_N", "NOR_CS_N", "GUARD_CS_N", "MCU_CS_N", "IRQ_N"):
        base.via(sig, A, "10k")
    for sig in ("BOOT0", "BOOT1", "ARM_REQ", "WDI", "SW_RST_REQ_N"):
        base.via(sig, G, "10k")
    app, boot, lib = (src[k] for k in ("app", "boot", "lib"))
    lib.fn("init").ordered("SYSCLK_FREQ_96MHZ_HSE")
    lib.fn("new").ordered("arm:Output::new(arm,Level::Low", "switch_reset:Output::new(reset,Level::Low")
    lib.fn("panic").ordered("write_volatile(0x4001_1014 as *mut u32,1<<8)")
    for image in (app, boot):
        pins = image.one(r"Inhibit::new\(\s*p\.(P\w+)\s*,\s*p\.(P\w+)\s*,?\s*\)")
        same(image.name + " ARM 和交换机复位", pins, ("PC8", "PD12"))
        require(not re.search(r"\.switch_reset\b", image.text), f"{image.name} 交换机复位已被操作，需重新审核")
        image.ordered("Output::new(p.PC7,Level::Low")
    connect(pins[0], "ARM_REQ")
    connect(pins[1], "SW_RST_REQ_N")
    connect("PC7", "LED_STATUS")
    base.via("LED_STATUS", "LED_A", "1k")
    base.pins("D1", "GREEN", "GND LED_A")
    for key, sig in (("stop_ok", "LOCAL_STOP_OK"), ("fault_n", "PWR_FAULT_N"),
                     ("host_vbus", "HOST_VBUS_OK")):
        connect(app.one(key + r"\s*:\s*Input::new\(\s*p\.(P\w+),"), sig)
    connect(app.one(r"let\s+root\s*=\s*Input::new\(\s*p\.(P\w+),[^)]*\)\.is_low\(\)"), "ROOT_SENSE_N")
    for pin, sig in zip(app.one(r"SystemBus::new\(\s*p\.(P\w+),\s*p\.(P\w+)"), ("SYS_SCL", "SYS_SDA")):
        connect(pin, sig)
    for pin, sig in zip(app.one(r"otg_fs::Driver::new\(\s*p\.OTG_FS,\s*p\.(P\w+),\s*p\.(P\w+)"), ("FS_DP", "FS_DM")):
        connect(pin, sig)
    app.fn("main").ordered("board::store!(p,false)", "board::slot!(p)", "board::ports!(p)",
                           "while !root || runtime.host_vbus.is_low()", "CdcAcmClass::new(")
    boot.ordered("board::store!(p,true)")
    for pin, sig in zip(boot.one(r"Uart::new_blocking::<0>\(\s*p\.USART1,\s*p\.(P\w+),\s*p\.(P\w+)"), ("REC_RX", "REC_TX")):
        connect(pin, sig)
    for key, buses, functions in (
        ("flash", {"spi": "SPI1", "flash": "FLASH"}, dict(sck="FLASH_SCK", miso="FLASH_MISO",
          mosi="FLASH_MOSI", nor="NOR_CS_N", logic="GUARD_CS_N", wdi="WDI")),
        ("slot", {"bus": "I2C1", "spi": "SPI3"}, dict(scl="CARD_SCL", sda="CARD_SDA",
          sck="MCU_SCK", mosi="MCU_MOSI", latch="MCU_CS_N", irq="IRQ_N")),
    ):
        unit = src[key]
        assignments = re.findall(r"(\w+)\s*:\s*\$p\.(\w+)", unit.text)
        declared = dict(re.findall(r"pub\s+(\w+)\s*:\s*Peri<[^,]+,\s*(\w+)>", unit.text))
        same(key + " HAL 宏与类型", dict(assignments), declared)
        same(key + " HAL 字段数", len(assignments), len(functions) + len(buses))
        for name, peripheral in buses.items():
            same(key + "." + name, declared.get(name), peripheral)
        for name, signal in functions.items():
            connect(declared[name], signal)
    check_uart(src, connect)
    # 新增的 HAL 引脚占用（包括预留的 SPI3 RX、MII、SMI）必须同步审查。
    actual_pins = set()
    for key in ("boot", "app", "lib", "system", "slot", "ports", "flash"):
        actual_pins.update(re.findall(r"\bp\.(P[A-E]\d+)\b", src[key].text))
    used = {pin for pin in binding if re.fullmatch(r"P[A-E]\d+", pin)} - {"PB2"}  # BOOT1 硬拉低
    same("HAL 引脚占用差集", sorted(actual_pins ^ used), [])
    src["features"].ordered("ch32-hal=", '"ch32v307vct6"')
    # 硬件布线存在，但固件暂不使用这些引脚。
    for pin, sig in {"PC11": "MCU_MISO", "PD4": "LOCAL_FLEX0", "PD5": "LOCAL_FLEX1",
                     "PD14": "SMI_CK", "PD15": "SMI_DA"}.items():
        connect(pin, sig)
    for pins, names in (("PB12 PB13 PC2 PB8", "TXD0 TXD1 TXD2 TXD3"),
                        ("PC4 PC5 PB0 PB1", "RXD0 RXD1 RXD2 RXD3"),
                        ("PB11 PA7 PC3 PA1 PA0 PA3 PB10", "TX_EN RX_DV TX_CLK RX_CLK CRS COL RX_ER")):
        for pin, name in zip(pins.split(), names.split()):
            connect(pin, "MII_" + name)
    for pad, name in enumerate(package, 1):
        same(f"base/U1.{pad} {name}", mcu.pins.get(str(pad)), (name, binding.get(name)))


def check_uart(src, connect):
    port, link = src["ports"], src["link"]
    names = ("North", "East", "South", "West")
    sides = link.one(r"enum\s+Side\s*\{([^}]+)\}")
    same("Side 枚举位序", tuple(re.findall(r"\w+", sides)), names)
    same("Side::ALL", re.findall(r"Self::(\w+)", link.one(r"const\s+ALL[^=]+=\s*\[([^]]+)\]")), list(names))
    link.fn("bit").ordered("1<<(self as u8)")
    link.fn("opposite").ordered("Self::ALL[(self as usize+2)%4]")
    regs = re.findall(r"pac::(USART\d+)", port.one(r"const\s+UART[^=]+=\s*\[([^]]+)\]"))
    same("UART RX 中断向量", re.findall(r"pac::Interrupt::(USART\d+)", port.text), regs)
    same("UART RX 引脚顺序", re.findall(r"Input::new\(p\.(\w+)\.2,\s*Pull::None\)", port.text), list("nesw"))
    same("管理串口速率", number(port.one(r"cfg.baudrate\s*=\s*([\d_]+)")), 1_000_000)
    port.fn("poll").ordered("let i=side as usize", "RX.borrow(cs).borrow_mut()[i].pop()")
    for i, side in enumerate(SIDES):
        short, field, uart = side.lower(), names[i].lower(), f"USART{i+5}"
        vals = port.one(r"\b" + short + r":\s*\(\$p\.(\w+),\s*\$p\.(\w+),\s*\$p\.(\w+)")
        types = re.findall(r"Peri<[^,]+,\s*(\w+)>", port.one(r"pub\s+" + short + r":\s*\(([^)]+)\)"))
        same(f"{side} HAL 引脚元组", tuple(types), vals)
        same(f"{side} 管理收发", vals, (uart, f"PE{i*2+8}", f"PE{i*2+9}"))
        same(f"{side} UART 寄存器", regs[i], uart)
        port.ordered(f"isr!({uart},{i})", f"let {field}=UartTx::new_blocking::<2>(p.{short}.0,p.{short}.1,cfg)")
        port.fn("send").ordered(f"Side::{names[i]}=>self.{field}.blocking_write(", f"self.{field}.blocking_flush()")
        connect(vals[1], side + "_UART_TX")
        connect(vals[2], side + "_UART_RX")


def check_guard(base, src):
    rtl, flash = src["rtl"], src["flash"]
    pcf = {}
    for n, row in enumerate(src["pcf"].text.splitlines(), 1):
        line = row.split("#")[0].strip()
        if not line:
            continue
        m = re.fullmatch(r"set_io\s+(\w+(?:\[\d+])?)\s+(\d+)", line)
        require(m and m[1] not in pcf, f"guard.pcf:{n} 格式错误或重复信号 {line}")
        pcf[m[1]] = int(m[2])
    same("PCF 信号数", len(pcf), 87)
    same("PCF 不同物理脚数", len(set(pcf.values())), 87)
    # 从 guard 顶层声明展开向量宽度，防止约束、物理线路、RTL 之间丢脚或方向漂移。
    ports = {}
    header = rtl.one(r"module\s+guard\s*#\s*\(.*?\)\s*\((.*?)\)\s*;")
    for group in re.split(r",\s*(?=(?:input|output|inout)\b)", header.strip()):
        m = re.fullmatch(r"(input|output|inout)\s+wire\s+(?:\[(\d+):0\]\s*)?([\w,\s]+)", group)
        require(m, f"guard.v 顶层端口无法解析 {group}")
        for name in m[3].split(","):
            for bit in range(int(m[2]) + 1) if m[2] else (None,):
                ident = name.strip() if bit is None else f"{name.strip()}[{bit}]"
                require(ident not in ports, f"RTL 重复端口 {ident}")
                ports[ident] = m[1]
    same("guard.v 和 PCF 端口差集", sorted(set(ports) ^ set(pcf)), [])
    chip = base.part("U850", "iCE40HX4K-TQ144")
    same("base/U850 封装", len(chip.pins), 144)
    # 逻辑功能到外部网络的约定，不依赖 FPGA 球位分组；联合改名不能绕过检查。
    expected = {
        "clk": ("GUARD_CLK", "input"), "sck": ("FLASH_SCK", "input"),
        "sel_n": ("GUARD_CS_N", "input"), "mosi": ("FLASH_MOSI", "input"),
        "miso": ("FLASH_MISO", "output"),
    }
    for kind, signals in (
        ("input", """reset_ok:RESET_OK stop_ok:LOCAL_STOP_OK arm:ARM_REQ main_good:MAIN_GOOD
         fault_n:PWR_FAULT_N root_n:ROOT_SENSE_N pd_ok:PD_SENSE card_health:HEALTH
         id_ok:ID_FAULT_N f3_ok:F3_FAULT_N f5_ok:F5_FAULT_N event_local:LOCAL_EVENT"""),
        ("output", """enable3:F3_ON enable5:F5_ON release_card:RESET_REQ permit_out:GUARD_PERMIT
         sync_local:TIME_SYNC trig_local:TIME_TRIG"""),
        ("input", "*detect_n:DET_N *selected:AUX_SEL *aux_fault_n:AUX_FAULT_N *aux_dry:AUX_DRY *main_dry:MAIN_DRY"),
        ("output", """*intake:IN_EN *export_main:OUT_EN *export_aux:AUX_EN *transmit:TX_EN
         *receive_n:RX_EN_N *connect_side:ISO"""),
        ("inout", "*run_pin:RUN_OK *health_pin:HEALTH_OK *sync_pin:SYNC *trig_pin:TRIG *event_pin:EVENT"),
    ):
        for item in signals.split():
            name, signal = item.split(":")
            if name.startswith("*"):
                for i, side in enumerate(SIDES):
                    expected[f"{name[1:]}[{i}]"] = (side + "_" + signal, kind)
            else:
                expected[name] = (signal, kind)
    same("PCF 与板级契约差集", sorted(set(expected) ^ set(pcf)), [])
    for name, pad in pcf.items():
        signal, kind = expected[name]
        label = f"guard.pcf {name} → base/U850.{pad}"
        same(label + " RTL 方向", ports[name], kind)
        role = "tri_state" if name == "miso" else "bidirectional" if kind == "inout" else kind
        same(label + " 原理图类型", chip.roles.get(str(pad)), role)
        if kind == "inout":
            side, suffix = signal.split("_", 1)
            internal = f"{side}_IO_{suffix}"
            base.mux(signal, internal, side + "_ISO", F)
            base.via(internal, G, "22k")
        elif name == "clk":
            internal = signal
        else:
            internal = "G_" + signal
            if name in ("mosi", "miso", "sck", "sel_n"):
                base.mux(signal, internal, "CDONE", F)
            elif kind == "input":
                base.buffer(signal, internal, G, F)
            else:
                base.buffer(internal, signal, "GUARD_OE_N", A)
        same(label, net(chip, pad), internal)
        same(label + " U850 单一引脚", [pin for ref, pin in base.contacts[internal] if ref == "U850"], [str(pad)])
    base.pins("U850", chip.value, {63: G, 64: G, 65: "CDONE", 66: "CRESET_N", 67: "CFG_DI",
              68: "CFG_DO", 70: "CFG_CLK", 71: "CFG_CS_N", 72: F, 108: "FP_VPP", 109: None})
    for pad, (name, rail) in chip.pins.items():
        if name == "VCC" or name.startswith(("GND", "VCCIO")):
            same(f"U850.{pad} {name}", rail, "FP1V2" if name == "VCC" else G if name.startswith("GND") else F)
    base.pins("Y820", "ASE-12.000MHZ", [F, G, "GUARD_CLK", F])
    base.pins("Q900", "NX138AK", "CDONE GND GUARD_OE_N")
    base.via("GUARD_OE_N", A, "10k")
    base.via("CDONE", G, "100k")
    base.pins("U820", "W25Q16JVSSIQ", "CFG_CS_N CFG_DO FP3V3 GND CFG_DI CFG_CLK FP3V3 FP3V3")
    base.pins("U31", "W25Q64JVSSIQ", "NOR_CS_N FLASH_MISO AON3V3 GND FLASH_MOSI FLASH_SCK AON3V3 AON3V3")
    flash.fn("new").ordered("nor=Output::new(p.nor,Level::High", "logic=Output::new(p.logic,Level::High",
                            "wdi=Output::new(p.wdi,Level::Low", "Spi::new_blocking::<1>(p.spi,p.sck,p.mosi,p.miso,config(NOR_HZ))")
    flash.fn("feed").ordered("self.wdi.toggle()")
    flash.fn("identify").ordered("0x9f", "[0xef,0x40,0x17]")
    flash.fn("logic").ordered("set_config(&config(LOGIC_HZ))", "self.logic.set_low()", "block_for(gap)",
                              "blocking_transfer_in_place(&mut frame)", "block_for(gap)", "self.logic.set_high()",
                              "block_for(gap)", "set_config(&config(NOR_HZ))")
    flash.fn("transfer").ordered("self.nor.set_low()", "self.spi.blocking_write(cmd)", "self.nor.set_high()")
    flash.fn("check_promotion").ordered("let c=GPIOC.indr().read()", "!c.idr(8)&&c.idr(9)&&GPIOD.indr().read().idr(11)",
                                        "s.safe(root)&&pins_clear()")
    require(0 < flash.const("LOGIC_HZ") <= 500_000, "守护 SPI 超过 500 kHz")
    same("FPGA 租期 / ms", number(rtl.one(r"integer\s+LEASE_TICKS\s*=\s*(\d+)")) / 12_000, 300)
    check_guard_code(src)


def check_guard_code(src):
    rtl, guard, app = src["rtl"], src["guard"], src["app"]
    same("RTL 默认电源配置", int(rtl.one(r"integer\s+FIT_POWER\s*=\s*(\d+)")), 0)
    same("综合参数", re.findall(r"chparam\s+-set\s+FIT_POWER\s+(\d+)\s+guard", src["synth"].text), ["0"])
    for output in ("intake", "export_main", "export_aux"):
        expr = compact(rtl.one(r"assign\s+" + output + r"\s*=\s*([^;]+);"))
        require(expr.startswith("FIT_POWER?") and expr.endswith(":4'b0"), f"{output} 禁用条件漂移")
    # 机制：RTL 端口经过同步器后，按位还原返回包。各信号在 Rust 中的目标位由译码式提取。
    fields = compact(rtl.one(r"\bmeta\s*<=\s*\{([^}]+)\}")).split(",")
    vectors = set(re.findall(r"set_io\s+(\w+)\[0\]", src["pcf"].text))
    samples = {}
    pos = 32
    for field in fields:
        width = 4 if field.lstrip("~") in vectors else 1
        pos -= width
        samples[field] = f"sampled[{pos}]" if width == 1 else f"sampled[{pos+3}:{pos}]"
    same("守护采样宽度", pos, 0)
    for key, signal in (("attached", "~detect_n"), ("parent", "selected"), ("aux_bad", "~aux_fault_n"),
                        ("aux_clear", "aux_dry"), ("main_clear", "main_dry")):
        same("RTL " + key, compact(rtl.one(r"\b" + key + r"\s*=\s*(sampled\[[^]]+\])")), samples[signal])
    status = compact(rtl.one(r"\bstatus\s*=\s*\{([^}]+)\}")).split(",")[::-1]
    rs_status = guard.fn("decode")
    for field, value in (("main_good", "bus_ok"), ("fault", "fault|trip"), ("stop_ok", samples["stop_ok"]),
                         ("card_healthy", samples["card_health"]), ("permitted", "permit_out"),
                         ("running", "running"), ("root", "root"), ("leased", "leased")):
        mask = number(rs_status.one(r"\b" + field + r":\s*s\s*&\s*(\w+)\s*!=\s*0"))
        same(f"guard.v status 中 {field} 对应的 {value} 数量", status.count(value), 1)
        same(f"guard.rs Feedback.{field}", mask, 1 << status.index(value))
    reply = compact(rtl.one(r"\breply\s*=\s*\{([^}]+)\}")).split(",")
    same("守护回复头", reply[:2], ["8'h5a", "status"])
    same("守护回复尾", reply[10:], ["echo"])
    for name, signal in (("present", "attached"), ("parent", "parent"), ("aux_dry", "aux_clear"),
                         ("aux_fault", "aux_bad"), ("main_dry", "main_clear"), ("main_out", "export_main"),
                         ("healthy", "health_read"), ("run_in", "run_read")):
        same("guard.v reply 中 " + signal + " 数量", reply.count(signal), 1)
        byte, half = divmod(reply.index(signal) - 2, 2)
        rs_status.ordered(f"{name}:data[{byte+2}]" + ("&15," if half else ">>4,"))
    rs_status.ordered("data[0]!=0x5a", "data[6]!=expected", "let s=data[1]")
    control = compact(guard.fn("encode").one(r"let\s+control\s*=\s*([^;]+);"))
    masks = {key: int(shift or 0) for key, shift in re.findall(r"u8::from\(self\.(\w+)\)(?:<<(\d+))?", control)}
    same("Rust 控制字各位", masks, dict(f3v3=0, release=2, run=3, permit=4, clear=5))
    guard.fn("encode").ordered("[0xa5,control,self.main_out|(self.aux_out<<4),self.listen|(self.tree<<4),"
                               "self.main_in|(self.tx<<4),seq,!seq,0]", "frame[7]=checksum(&frame[..7])")
    for field, limits in {"new_ctl": "55:48", "new_out": "43:40", "new_aux": "47:44",
                          "new_tree": "39:36", "new_listen": "35:32", "new_tx": "31:28",
                          "new_in": "27:24", "seq": "23:16"}.items():
        same("guard.v " + field, rtl.one(r"\b" + field + r"\s*=\s*request\[([\d:]+)\]"), limits)
    # 健康信号分别是本地卡健康、面向父口的健康、来自子口的健康，不可互换。
    for key, expr in {
        "root": "!" + samples["root_n"],
        "bus_ok": f'{samples["main_good"]}&&(!root||{samples["pd_ok"]})&&valid_role',
        "raw_bus": "main_good&&(root_n||pd_ok)",
        "raw_ok": "reset_ok&&stop_ok&&fault_n&&id_ok&&f3_ok&&f5_ok&&(&aux_fault_n)",
        "upstream_healthy": f'powered&&children_up&&(!ctl[2]||(card_health&&{samples["card_health"]}))',
        "release_card": f'enable3&&ctl[2]&&card_health&&{samples["card_health"]}',
        "permit_out": f'release_card&&running&&ctl[4]&&arm&&{samples["arm"]}&&permit_latched',
        "enable3": "ctl[0]&&powered", "enable5": "FIT_POWER&&ctl[1]&&powered",
        "run_read": "side_s[7:4]&parent&tree", "health_read": "side_s[3:0]&children",
        "transmit": "tx_cmd&~detect_n&{4{live}}", "receive_n": "~(listen_cmd&~detect_n&{4{live}})",
        "connect_side": "tree&~detect_n&{4{powered}}",
    }.items():
        same("guard.v " + key, compact(rtl.one(r"\b" + key + r"\s*=(?!=)\s*([^;]+);")), expr)
    rtl.ordered("side_m<={run_wire,health_wire}", "side_s<=side_m")
    for sig, direction, value in (("run", "down", "running"), ("health", "up", "upstream_healthy"),
                                  ("sync", "down", "sync_local"), ("trig", "down", "trig_local"),
                                  ("event", "up", "event_up")):
        rtl.ordered(f"guard_io {sig}_io({sig}_pin[i],{direction},{value},{sig}_wire[i])")
    src["features"].ordered("[features]", "default=[]", 'bench-io=["fixture-links"]')
    app.fn("transfer").ordered("if plan.main_in|plan.main_out|plan.aux_out!=0", "return Err(Status::Inhibited)",
                               "if !plan.permit", "self.gate.arm.set_low()", ".exchange(plan,")
    app.fn("guard").ordered('if !cfg!(feature="fixture-links")', "return self.transfer(Plan::default())",
                            'let verified=cfg!(feature="bench-io")&&!self.root&&c.eligible(&self.node)&&self.slot.id.is_some()',
                            "self.slot.step(&mut self.sequence,now,c.feedback.leased,c.feedback.card_healthy)",
                            "self.slot.apply(", "self.node.sample_gpio(", "if plan.permit", "!self.stop_ok.is_high()",
                            "!self.fault_n.is_high()", "!self.pair.live(now_ms())", "self.gate.arm.set_high()",
                            "self.transfer(plan)", "s.may_drive(false)")
    same("应用程序 ARM 置位点", len(re.findall(r"\.arm\.set_high\s*\(", app.text)), 1)
    src["bench"].fn("plan").ordered("!allow_io||!self.eligible(node)", "if !self.root",
                                    "p.release=p.f3v3&&slot.release&&self.feedback.card_healthy",
                                    "p.permit=p.release&&initialized&&node.permitted()")


def check_network(base, core):
    # HOST 经 P1 → P4 到 MCU，P3 独立连网卡。POWER 的 D+/D- 必须悬空。
    for row in "AB":
        for board_ref, plug, dp, dm in [("J1", "HOST", "HOST_DP", "HOST_DM"), ("J2", "PD", None, None)]:
            core.pins(board_ref, "ZDX-CFLS242JS05",
                      {row+"4": plug+"_VBUS", row+"9": plug+"_VBUS", row+"6": dp, row+"7": dm,
                       row+"5": plug + ("_CC1" if row == "A" else "_CC2")})
    core.pins("U1", "CH634X", {6: "HUB_FS_DP", 7: "HUB_FS_DM", 8: "NIC_DP", 9: "NIC_DM",
              10: "HUB_P3_TXP", 11: "HUB_P3_TXN", 13: "HUB_P3_RXP", 14: "HUB_P3_RXN",
              31: "NIC_OC_N", 32: "NIC_EN_N", 34: "FS_OE_N", 36: "SYS5", 41: "HOST_CC2", 42: "HOST_CC1",
              45: "HUB_EXCH_N", 46: "HUB_RESET_N", 49: "HUB_SMBDAT", 60: "HOST_DP", 61: "HOST_DM"})
    for strap in ("HUB_EXCH_N", "HUB_SMBDAT"):
        core.via(strap, G, "0R")
    core.pins("U5", "TPS3700DDCR", "HOST_VBUS_OK GND HOST_VBUS_UV HOST_VBUS_OV AON3V3 HOST_VBUS_OK")
    core.pins("U6", "SN74LVC1G17DBVR", "- HOST_VBUS_OK GND HUB_RESET_N HUB_3V3")
    core.pins("U4", "TS3USB221ARSER", "USB_DP USB_DM - - GND FS_OE_N HUB_FS_DM HUB_FS_DP GND HUB_3V3")
    core.via("FS_OE_N", "HUB_3V3", "47k")
    base.via("HOST_VBUS_OK", G, "100k")
    for pol in "PN":
        core.via("HUB_P3_TX"+pol, "NIC_RX"+pol, "100n", "C")
        core.via("HUB_P3_RX"+pol, "NIC_TX"+pol, "100n", "C")
    for pol in ("DP", "DM"):
        base.via("USB_"+pol, "FS_"+pol, "22R")
    core.pins("U2", "RTL8153B-VB-CG", {12: "NIC_TXN", 13: "NIC_TXP", 15: "NIC_RXN",
              16: "NIC_RXP", 17: "NIC_DM", 18: "NIC_DP", 21: "NIC_5V"})
    core.pins("U3", "TPS2552DBVR", "SYS5 GND NIC_EN_N NIC_OC_N NIC_ILIM NIC_5V")
    # 外部 MII 和管理时钟共享同一隔离条件。硬件接通能力不表示固件释放了交换机。
    base.pins("U119", "SN74LVC1G11DBVR", "SW_RST_REQ_N GND RESET_OK SW_RELEASE SW3V3 LOCAL_STOP_OK")
    base.via("SW_RELEASE", "SW_RESET_N", "47R")
    base.via("EN_PHY", G, "4k7")
    sw = base.pins("U50", "RTL8367S-CG", {79: "EN_PHY", 81: "SMI_SEL",
                   86: "SW_RESET_N", 87: "SW_SCK", 88: "SW_SDA"})
    for i, signal in enumerate("RXD3 RXD2 RXD1 RXD0 RX_DV RX_CLK TX_CLK TX_EN TXD0 TXD1 TXD2 TXD3".split(), 45):
        same(f"base/U50.{i} EXT2", net(sw, i), "GM_" + signal)
        base.mux("GM_" + signal, "MII_" + signal, "SW_RELEASE", "SW3V3")
    for a, b in (("SW_SCK", "SMI_CK"), ("SW_SDA", "SMI_DA")):
        base.mux(a, b, "SW_RELEASE", "SW3V3")
    # 从每一对 MDI 脚追到同一绕组两端及连接器，检查极性和端口归属。
    physical = ((91, 93, 97, 100), (103, 106, 109, 112), (117, 120, 123, 126),
                (2, 4, 7, 9), (22, 25, 28, 30), (1, 4, 6, 9))
    for i, pins in enumerate(physical):
        b = core if i == 5 else base
        t = b.part("T1" if i == 5 else f"T{i+1}", "H2424-R")
        phy = core.parts["U2"] if i == 5 else sw
        edge = SIDES[i] if i < 4 else "P4"
        for lane, pin in enumerate(pins):
            pair = "ABCD"[lane]
            for polarity, suffix in enumerate("PN"):
                signal = ("MDI_" if i == 5 else f"P{i}MDI") + pair + suffix
                same(f"{b.name}/{phy.ref}.{pin+polarity}", net(phy, pin+polarity), signal)
                near = [int(n) for n, (_, k) in t.pins.items() if k == signal]
                same(f"{b.name}/{t.ref} {signal} 对应绕组数", len(near), 1)
                far = 25 - near[0]
                require(1 <= far <= 12 and (far - 2) % 3 == polarity, f"{t.ref}.{far} 相位或中心抽头错误")
                same(f"{b.name}/{t.ref}.{far}", net(t, far), edge + "_" + pair + suffix)
                same(f"{b.name}/{t.ref} 线路中心抽头", net(t, far-1-polarity), edge+"_"+pair+"CT")
                same(f"{b.name}/{t.ref} PHY 中心抽头", net(t, near[0]+1+polarity), signal[:-1]+"CT")
    for i, side in enumerate(SIDES):
        n = side + "_"
        base.pins(f"U{150+i*30}", "THVD1452DR", [None, n+"UART_RX", n+"RX_EN_N", n+"TX_EN",
                  n+"UART_TX", G, G, None, n+"TXP", n+"TXN", n+"RXN", n+"RXP", A, A])
        base.via(n+"RXP", n+"RXN", "120R")
        for sig, bias in (("TX_EN", G), ("RX_EN_N", A), ("ISO", G), ("UART_RX", A), ("UART_TX", A)):
            base.via(n+sig, bias, "10k")


def check_safety(base, core):
    # STOP 物理环路、过流、PD 信号到公共底板。STOP_OK 与 PD_OK 不得互换。
    core.pins("SW1", "TS-1103S-C-K", "STOP_FEED STOP_LOOP GND GND")
    core.via("STOP_FEED", "PD_3V3", "1k")
    core.via("STOP_LOOP", G, "10k")
    core.pins("U7", "STUSB4500QTR", {1: "PD_CC1", 2: "PD_CC1", 4: "PD_CC2", 5: "PD_CC2",
              7: "SYS_SCL", 8: "SYS_SDA", 12: G, 13: G, 14: None, 16: "ST_SINK_N", 20: "ST_PDO2_N"})
    core.pins("U9", "TPS3700DDCR", "PD_WINDOW GND PD_VBUS_UV PD_VBUS_OV PD_3V3 PD_WINDOW")
    core.pins("U10", "LS2406ERQ23", {4: "EFUSE_EN", 6: "PD_VBUS", 8: "FUSED20", 9: "FUSE_FLT_N",
              14: "FUSED20", 16: "PD_VBUS"})
    core.pins("U12", "TPS3808G01DBVR", "ROOT_STABLE GND RUN_LATCH - ROOT_SENSE PD_3V3")
    core.pins("U13", "SN74HCS02PWR", """PD_CONTRACT ST_PDO2_N ST_SINK_N ROOT_BAD ROOT_STABLE GND
              GND ROOT_BAD LOCK_OFF PD_OK_DRV GND GND - PD_3V3""")
    core.pins("U14", "SN74HCS08PWR", """PD_POR_N PD_WINDOW INPUT_OK INPUT_OK PD_CONTRACT QUALIFIED
              GND SAFE STOP_LOOP FUSE_FLT_N HW_ALLOW QUALIFIED SAFE PD_3V3""")
    core.pins("U15", "SN74HCS74PWR", """PD_POR_N PD_3V3 START_RC PD_3V3 START_ONCE - GND
              LOCK_OFF RUN_LATCH PD_3V3 START_ONCE PD_3V3 HW_ALLOW PD_3V3""")
    core.pins("U16", "SN74LVC1G17DBVR", "- RUN_LATCH GND STOP_OK AON3V3")
    core.via("QUALIFIED", "START_RC", "47k")
    core.via("RUN_LATCH", "EFUSE_EN", "1k")
    core.via("ROOT20", "ROOT_SENSE", "432k")
    core.via("PD_OK_DRV", "PD_OK", "1k")
    core.via("ROOT_N", G, "0R")
    base.via("ROOT_N", B, "33k")
    base.via("STOP_OK", G, "47k")
    base.via("PD_OK", G, "100k")
    base.pins("U550", "SN74LVC1G17DBVR", "- ROOT_N GND ROOT_SENSE_N AON3V3")
    base.pins("U551", "SN74LVC1G17DBVR", "- PD_OK GND PD_SENSE AON3V3")
    base.pins("U552", "SN74LVC1G32DBVR", "STOP_OK ROOT_SENSE_N GND LOCAL_STOP_OK AON3V3")
    for ref, a, b, c, out in ((553, "RESET_OK", "LOCAL_STOP_OK", "PWR_FAULT_N", "BASE_OK"),
                             (554, "F3_ON", "HEALTH", "BASE_OK", "SLOT_READY"),
                             (555, "SLOT_READY", "RESET_REQ", "MAIN_GOOD", "RESET_N"),
                             (556, "RESET_N", "ARM_REQ", "GUARD_PERMIT", "PERMIT")):
        base.pins("U"+str(ref), "SN74LVC1G11DBVR", [a, G, b, out, A, c])
    base.path("SN74LVC2G17DBVR", "LOCAL_PG", "BUCK_OK", A)
    base.path("SN74LVC2G17DBVR", "PD_OK", "PD_CLEAN", A)
    base.pins("U327", "SN74LVC1G32DBVR", "EDGE_ARM PD_CLEAN GND ROLE_EXPORT AON3V3")
    for a, b, c, out in (("BUCK_OK", "PATH_OK_HW", A, "MAIN_GOOD"),
                        ("MAIN_GOOD", "ROLE_EXPORT", A, "EXPORT_READY"),
                        ("EXPORT_READY", "PWR_FAULT_N", A, "HS_CLEAR_N")):
        base.path("SN74LVC11APWR", a, b, c, out, A)
    for rail, letter in (("MAIN", "M"), ("AUX", "A")):
        base.path("SN74HCS74PWR", "HS_CLEAR_N", A, rail+"_REQ", A, letter+"_EXPORT", None, A)
    base.pins("U332", "TPS4H160BQPWPRQ1", {7: G, 8: G, 9: "PWR_FAULT_N", 10: "HS_CS_NORTH", 29: G})
    base.via("PWR_FAULT_N", A, "10k")
    for i, side in enumerate(SIDES):
        n = side + "_"
        base.via(n+"DET_RET", G, "0R")
        base.via(n+"DET_S", B, "47k")
        base.path("SN74HCS14PWR", n+"DET_S", n+"PRESENT", B)
        base.path("SN74LV14APWR", n+"PRESENT", n+"DET_N", A)
        base.via(n+"PRESENT", n+"VALID", "68k")
        base.via(n+"MP", n+"MV", "6k34")
        base.via(n+"APWR", n+"UV", "17k4")
        for ref, tap, wet, dry in ((310, "MV", "M_WET", "MAIN_DRY"), (311, "UV", "A_WET", "AUX_DRY")):
            base.pins(f"U{ref}", "LM339LVPWR", {3: B, 12: G, 4+2*i: "DRY_REF",
                      5+2*i: n+tap, (2, 1, 14, 13)[i]: n+wet})
            base.path("SN74LV14APWR", n+wet, n+dry, A)
        base.path("SN74HCS32PWR", n+"A_WET", n+"M_WET", n+"OCC", B)
        base.path("SN74HCS14PWR", n+"M_WET", n+"MD", B)
        base.path("SN74HCS08PWR", n+"VALID", n+"MD", n+"CAND", B)
        base.path("SN74HCS08PWR", n+"VALID", "EDGE_ARM", n+"CLR_N", B)
        base.pins(f"U{335+5*i}", "TPS3700DDCR", [n+"VALID", G, n+"UV", n+"OV", B, n+"VALID"])
        base.pins(f"U{336+5*i}", "TPS3808G33DBVR", [n+"DWELL", G, n+"CAND", None, B, B])
        base.pins("U318", "74HC4514PW", {(2, 3, 21, 22)[i]: n+"OCC", (9, 10, 7, 18)[i]: n+"STROBE"})
        base.path("SN74HCS74PWR", n+"CLR_N", n+"DWELL", n+"STROBE", B, n+"LAT", n+"LAT_N", B)
        base.buffer(n+"LAT", n+"AUX_SEL", G, A)
        base.buffer(n+"LAT_N", n+"CHILD", G, A)
        base.via(n+"LAT", n+"AEN", "33k")
        base.pins(f"U{334+5*i}", "TPS259470LRPWR", {1: n+"AEN", 5: n+"APWR", 6: "AON_IN"})
        for pin, role, master, out in (("IN_EN", "AUX_SEL", "EDGE_ARM", "M_TAKE"),
                                     ("OUT_EN", "CHILD", "M_EXPORT", "M_CMD"),
                                     ("AUX_EN", "CHILD", "A_EXPORT", "A_TX")):
            base.path("SN74LVC11APWR", n+pin, n+role, master, n+out, A)
            base.via(n+pin, G, "22k")
        base.pins(f"U{333+5*i}", "TPS2553DBVR-1", ["SYS5", G, n+"A_TX", n+"AUX_FAULT_N", n+"A_LIM", n+"A_SEND"])
        base.via(n+"M_CMD", n+"M_CTL", "4k7")
        p = (27, 25, 17, 15)[i]
        base.pins("U332", "TPS4H160BQPWPRQ1", {3+i: n+"M_CTL", p: n+"M_SEND", p+1: n+"M_SEND"})


def check_monitors(base, core, src):
    system = src["system"]
    # 地址来自实际的 INA226 A1 / A0 接线。以 100 µA/LSB 反算每种分流器的 CAL。
    root = system.fn("root_power").one(r"\.monitor\(\s*(\w+),\s*(\w+)\s*\)")
    edge = system.fn("port").one(r"\.monitor\(\s*(\w+)\s*\+\s*i\s+as\s+u8,\s*(\w+)\s*\)")
    unit = number(system.fn("monitor").one(r"let\s+microamps\s*=[^;]+?\bas\s+i16\)\s*\*\s*(\w+);"))
    same("电流 LSB / µA", unit, 100)
    system.fn("monitor").ordered("cal.to_be_bytes()", "self.transfer(addr,&[5,a,b]", "self.read_reg(addr,5)?!=cal")
    system.fn("service").ordered("node.observe_rail(self.slot,bus.port(self.slot))")
    src["node"].fn("get").ordered("(2..=5,1..=4)", "let i=2*(ep-2)+(property-1)/2", "self.rail(i as usize)",
                                  "r.mv.to_le_bytes()", "r.microamps.to_le_bytes()")
    straps = [G, A, "SYS_SDA", "SYS_SCL"]
    seen = {0x28, 0x41, 0x54}  # STUSB4500、PCA9536、BID1 和电流表在同一 SYS 总线上。
    for i in range(-1, 8):
        if i < 0:
            b, ref, address, cal, milliohms = core, "U17", number(root[0]), number(root[1]), 10
            core.pins("R140", "WSK2512R0100DEA", "FUSED20 KELVIN_P KELVIN_N ROOT20")
            for suffix in "PN":
                core.via("KELVIN_"+suffix, "SENSE_"+suffix, "4.7R")
            vbus, plus, minus = "ROOT20", "SENSE_P", "SENSE_N"
        else:
            port, aux = divmod(i, 2)
            b, ref, address, cal, milliohms = base, f"U{700+10*port+aux}", number(edge[0])+i, number(edge[1]), 20
            n = SIDES[port] + "_"
            near, far = (n+"APWR", n+"AUX") if aux else (n+"MP", n+"MAIN")
            vbus, plus, minus = far+"_VB", far+"_KP", far+"_KN"
            base.via(near, far, f"{milliohms}m")
            base.via(near, plus, "10R")
            base.via(far, minus, "10R")
            base.via(far, vbus, "100R")
        p = b.pins(ref, "INA226AIDGSR", {3: None, 4: "SYS_SDA", 5: "SYS_SCL", 6: A, 7: G,
                                          8: vbus, 9: minus, 10: plus})
        require(all(net(p, j) in straps for j in (1, 2)), f"{b.name}/{ref} INA226 地址脚悬空或非法")
        actual = 0x40 + 4 * straps.index(net(p, 1)) + straps.index(net(p, 2))
        same(f"{b.name}/{ref} 7 位地址", hex(actual), hex(address))
        require(actual not in seen, f"SYS 地址冲突 {actual:#04x}")
        seen.add(actual)
        same(f"{ref} 0.00512/(LSB×R) 对应 CAL", cal, 5_120_000 // (unit * milliohms))
    same("SYS 采样地址表", sorted(seen), [0x28, *range(0x40, 0x4a), 0x54])
    for b, n in ((base, 8), (core, 1)):
        same(f"{b.name} INA226 装配数", sum(not p.dnp and p.value == "INA226AIDGSR"
                                             for p in b.parts.values()), n)
    for signal in ("SYS_SCL", "SYS_SDA", "CARD_SCL", "CARD_SDA"):
        base.via(signal, A, "2k2")
    bid = base.pins("U32", "24AA32A-I/SN", "GND GND AON3V3 GND SYS_SDA SYS_SCL AON3V3 AON3V3")
    bid_addr = 0x50 + sum((net(bid, i+1) == A) << i for i in range(3))
    same("BID1 地址与双字节偏移", number(system.fn("identity").one(r"\.transfer\((\w+),\s*&\[0,\s*0\]")), bid_addr)
    core.pins("U18", "PCA9536DR", "LED_N_K LED_E_K LED_S_K GND LED_W_K SYS_SCL SYS_SDA AON3V3")
    for i, side in enumerate(SIDES):
        core.pins(f"D{i+1}", "APT1608SGC", [f"LED_{side}_K", f"LED_{side}_A"])
        core.via(A, f"LED_{side}_A", "680R")
    system.fn("led").ordered("transfer(0x41,&[1,15]", "transfer(0x41,&[3,0]", "transfer(0x41,&[1,(!on)&15]")


def check_io(base, io, src):
    slot, seq, node = src["slot"], src["io"], src["node"]
    for i, (supply, gate, fault, rail) in enumerate(((A, A, "ID_FAULT_N", "ID_3V3"),
             ("SW3V3", "F3_ON", "F3_FAULT_N", V), ("SYS5", "F5_ON", "F5_FAULT_N", "F_MAIN_5V"))):
        base.pins(f"U{500+i}", "TPS2553DBVR-1", [supply, G, gate, fault, rail+"_ILIM", rail])
        base.via(fault, A, "10k")
        if i:
            base.via(gate, G, "10k")
    for signal in ("RESET_N", "PERMIT", "HEALTH"):
        base.via(signal, G, "47k")
    for signal in ("SCL", "SDA"):
        base.mux("CARD_"+signal, "ID_CTL_"+signal, "ID_FAULT_N")
        base.via("ID_CTL_"+signal, "ID_3V3", "10k")
        io.mux("ID_CTL_"+signal, "IO_"+signal, "CARD_OK", "ID_3V3")
        io.via("IO_"+signal, V, "47k")
    for signal in ("SCK", "MOSI", "CS_N"):
        base.via("MCU_"+signal, "S_"+signal, "33R")
        base.mux("S_"+signal, "SPI_"+signal, "SLOT_READY")
    for signal in ("SPI_MISO", "SYNC", "TRIG", "EVENT", "FLEX0", "FLEX1"):
        local = {"SPI_MISO": "MCU_MISO", "SYNC": "TIME_SYNC", "TRIG": "TIME_TRIG"}.get(signal, "LOCAL_"+signal)
        base.mux(local, signal, "SLOT_READY")
        require(all(ref == "J7" or ref.startswith("TP") for ref, _ in io.contacts[signal]),
                f"io/{signal} 从保留测试点变成已连接功能，需要驱动复核")
    io.mux("IRQ_N", "IO_INT_N", "CARD_OK", "ID_3V3")
    io.pins("U1", "24LC02B-I/SN", "GND GND GND GND ID_CTL_SDA ID_CTL_SCL ID_WP ID_3V3")
    io.via("ID_WP", "ID_3V3", "10k")
    slot.fn("new").ordered("I2c::new_blocking::<0>(p.bus,p.scl,p.sda,", "blocking_write_read(0x50,&[0],&mut raw)",
                           "IoCard::parse(&raw)", "Some((p.spi,p.sck,p.mosi,p.latch))", "irq:Input::new(p.irq,Pull::None)")
    io.pins("U3", "TPS3809K33DBVR", "GND CARD_OK F_MAIN_3V3")
    io.via("CARD_OK", "HEALTH", "1k")
    for signal in ("CARD_OK", "RESET_N", "PERMIT"):
        io.via(signal, G, "47k")
    io.pins("U20", "SN74LVC1G08DBVR", "RESET_N CARD_OK GND LIVE_RST_N F_MAIN_3V3")
    io.pins("U21", "SN74LVC1G74DCUR", ["SPI_CS_N", V, "BLANK_N", G, None, "LIVE_RST_N", V, V])
    io.pins("U41", "SN74LVC1G10DBVR", ["CARD_OK", G, "RESET_N", "DRV_OE_N", V, "PERMIT"])
    for signal in ("DRV_OE_N", "BLANK_N", "IO_INT_N"):
        io.via(signal, V, "10k")
    same("IO8 启动寄存器", (seq.const("INPUT0"), seq.const("OUTPUT1")), (0, 3))
    minimum, timeout, refresh = (seq.const(x) for x in ("HEALTH_WINDOW_MS", "HEALTH_TIMEOUT_MS", "REFRESH_MS"))
    require(minimum >= 350 and timeout >= minimum + 2 * refresh and 0 < refresh <= 50,
            f"HEALTH 等待/截止/续约有误 {minimum}/{timeout}/{refresh} ms")
    seq.fn("step").ordered("now-start>=HEALTH_TIMEOUT_MS", "now-start<HEALTH_WINDOW_MS||!healthy",
                           "Phase::ResetReleased if healthy", "initialize(bus)", "self.phase=Phase::Ready")
    seq.fn("initialize").ordered("bus.shift([0;8])?", "[(OUTPUT1,0),(6,255),(4,0),(7,0)]", "write_checked(bus,reg,value)")
    seq.fn("write_checked").ordered("bus.write(ADDRESS,reg,v)?", "bus.read(ADDRESS,reg)?!=v")
    slot.fn("sample").ordered("self.read(io::ADDRESS,io::INPUT0)?")
    slot.fn("apply").ordered("guide>>60!=0", "io::write_checked(self,io::OUTPUT1,sinks)?", "self.shift(guide.to_be_bytes())?")
    slot.fn("shift").ordered("frame[0]&0xf0!=0", "Output::new(cs,Level::Low", "Spi::new_blocking_txonly::<1>(spi,sck,mosi,cfg)",
                             "cs.set_low()", "spi.blocking_write(&frame)", "cs.set_high()")
    # 沿串行链逐级遍历，不假设 U 的参考编号就是移位先后。
    chain = [p for p in io.parts.values() if p.value == "SN74LV595APWR" and not p.dnp]
    same("IO8 移位寄存器数", len(chain), 8)
    serial = "SPI_MOSI"
    for bank in range(8):
        matches = [p for p in chain if net(p, 14) == serial]
        same(f"移位级 {bank} SER={serial} 可达器件数", len(matches), 1)
        p = matches[0]
        chain.remove(p)
        io.pins(p.ref, p.value, {8: G, 10: "LIVE_RST_N", 11: "SPI_SCK", 12: "SPI_CS_N", 13: "BLANK_N", 16: V})
        for bit, pad in enumerate((15, 1, 2, 3, 4, 5, 6, 7)):
            index = bank * 8 + bit
            signal = f"LED{index}"
            same(f"io/{p.ref}.{pad} 移位位 {index}", net(p, pad), signal if index < 60 else None)
            if index < 60:
                io.via(signal, signal+"_A", "1k")
                io.pins(f"D{100+bank*10+bit}", "AMBER", [G, signal+"_A"])
        serial = net(p, 9)
        same(f"io/{p.ref}.9 仅末级 QH' 悬空", serial is None, bank == 7)
    tca = io.pins("U40", "TCA9539PWR", {1: "IO_INT_N", 2: G, 3: "LIVE_RST_N", 12: G,
                  21: G, 22: "IO_SCL", 23: "IO_SDA", 24: V})
    addr = 0x74 + 2 * (net(tca, 2) == V) + (net(tca, 21) == V)
    same("IO8 TCA9539 地址", seq.const("ADDRESS"), addr)
    io.pins("J10", "PROBE-8", [G, *(f"D{i}" for i in range(8)), G])
    for i in range(8):
        pad, sense, cmd, sink, gate = [s + str(i) for s in ("D", "SENSE", "CMD", "SINK", "GATE")]
        io.pins("U40", tca.value, {4+i: f"READ{i}", 13+i: cmd})
        io.path("SN74LVC2G17DBVR", sense, f"READ{i}", V)
        io.buffer(cmd, gate, "DRV_OE_N", V)
        io.pins(f"Q{210+10*i}", "NX138AK", [gate, G, sink])
        for a, b, value in ((pad, sense, "1k"), (sense, G, "330k"), (pad, sink, "470R"),
                            (gate, G, "10k"), (cmd, G, "47k")):
            io.via(a, b, value)
    node.fn("sink_mask").ordered("if !self.permitted()", "p.mode==Mode::OpenDrain&&!p.high", "mask|(1<<i)")
    node.fn("get").ordered("(256..=263,1|2)", "(value>>(ep-256))&1", "(264,1)", "self.guide.to_le_bytes()")
    node.fn("set").ordered("if ep==264", "u64::from_le_bytes(", "guide>>60!=0", "2=>Mode::OpenDrain",
                           "self.pins[(ep-256)as usize]", "p.high=*level!=0")


def check_power_budget(src):
    from budget.power_tree import PowerModelConfig
    budget = PowerModelConfig.g1()
    rails = budget.rails
    require(rails is not None, "G1 缺少逐边电源模型")
    limits = src["power"]
    for field, value in (
        ("MAX_MAIN_MA", budget.max_edge_current_a), ("MIN_MAIN_MV", budget.min_node_voltage_v),
        ("AUX_PROBE_MA", rails.aux_per_child_a), ("MIN_AUX_MV", rails.aux_min_v),
    ):
        same("设备电源限值 " + field, limits.const(field), value * 1000)
    limits.fn("window").ordered("Rail::Main=>(MAX_MAIN_MA,MIN_MAIN_MV,21_000)",
                                "Rail::Aux=>(AUX_PROBE_MA,MIN_AUX_MV,5_200)")
    limits.fn("offer").ordered("window(r.rail)", "r.peak_ma>max_ma.min(available_ma)",
                               "!(minimum..=maximum).contains(&r.min_mv)")
    limits.fn("advance").ordered("(next.min_mv..=window(next.rail).2).contains(&next.measured_mv)")


def audit(circuits, src):
    base, core, io = (Board(circuits[k]) for k in ("base", "core", "io"))
    check_connectors(base, core, io)
    check_mcu(base, src)
    check_network(base, core)
    check_safety(base, core)
    check_power_budget(src)
    check_guard(base, src)
    check_monitors(base, core, src)
    check_io(base, io, src)


def self_test(circuits, src):
    """只交换内存副本的实际网络，保留文字标签。每轮重新生成通路索引。"""
    cases = [
        ("base", "U1", 39, 40), ("base", "J1", 13, 14), ("base", "J4", 20, 22),
        ("base", "U850", 26, 33), ("base", "U908", 2, 5), ("base", "T2", 2, 3),
        ("core", "J8", 9, 27), ("core", "U4", 7, 8), ("core", "U17", 9, 10),
        ("base", "U720", 1, 2), ("base", "U556", 4, 6), ("io", "J7", 17, 18),
        ("io", "U40", 13, 14), ("io", "U42", 7, 9), ("io", "U150", 15, 1),
    ]
    def reject(label):
        try:
            audit(circuits, src)
        except Mismatch as error:
            print(f"  拦截 {label} → {error}")
            return
        raise Mismatch("负测未拦截 " + label)

    for name, ref, a, b in cases:
        pins = circuits[name].parts[ref].pins
        a, b = str(a), str(b)
        left, right = pins[a], pins[b]
        require(left[1] != right[1], f"负测 {ref} 没有改变电气连接")
        try:
            pins[a], pins[b] = (left[0], right[1]), (right[0], left[1])
            reject(f"{name}/{ref}.{a} ↔ .{b}")
        finally:
            pins[a], pins[b] = left, right
    edits = [
        ("pcf", "set_io arm 28 set_io main_good 29", "set_io arm 29\nset_io main_good 28"),
        ("rtl", "pd_ok,card_health,id_ok", "pd_ok,id_ok,card_health"),
        ("app", "p.PA12, p.PA11", "p.PA11, p.PA12"),
        ("ports", "isr!(USART7, 2)", "isr!(USART7, 3)"),
        ("system", "0x42 + i as u8", "0x43 + i as u8"),
        ("power", "MAX_MAIN_MA: u16 = 700", "MAX_MAIN_MA: u16 = 1000"),
        ("power", "MIN_AUX_MV: u16 = 4_000", "MIN_AUX_MV: u16 = 3_300"),
        ("slot", "guide.to_be_bytes()", "guide.to_le_bytes()"),
    ]
    for name, old, new in edits:
        f = src[name]
        original = f.text
        try:
            pattern = r"\s*".join(map(re.escape, re.findall(r"\w+|[^\w\s]", old)))
            f.text, count = re.subn(pattern, new, original)
            same(f"负测 {name} 注入次数", count, 1)
            reject(f"{name} {old} → {' '.join(new.split())}")
        finally:
            f.text = original
    audit(circuits, src)
    print(f"PASS 负测 {len(cases)+len(edits)} 项，恢复后再次通过。未写入板图或源文件。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true", help="额外执行仅在内存中改线的反例")
    args = parser.parse_args()
    try:
        circuits = {k: circuit(k) for k in ("base", "core", "io")}
        src = sources()
        audit(circuits, src)
        if args.self_test:
            self_test(circuits, src)
    except (AssertionError, ValueError, LookupError, OSError) as error:
        print(f"FAIL 接口检查  {type(error).__name__} {error}", file=sys.stderr)
        return 1
    print("PASS 电气与源码静态检查  " + "  ".join(f"{k} {len(c.parts)} 器件" for k, c in circuits.items()))
    print("  CH32 100 脚、4 路 UART、USB FS、SPI1 双片选、U850 87 个 PCF 信号及守护反馈")
    print("  E28 × 4、JR28、F24、独立 STOP/PD、9 路 INA226、8 路开漏和 60 个灯位")
    print("  默认固件仅根板 USB 管理与升级，fixture-links 开放双板管理，bench-io 另允许受控本地 IO8。")
    print("  MII/SMI 和五口交换机、跨板电源控制、卡 5 V、SPI3 读回、同步触发均未由当前固件启用。")
    print("  未验证制板数据、实物接触、时序或电气性能。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

