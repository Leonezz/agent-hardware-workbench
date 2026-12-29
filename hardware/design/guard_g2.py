"""G2 guard hardware and Tang Dynasty pin source. From hardware/ run

    python3 -B -m design.guard_g2 --check
    python3 -B -m design.guard_g2 --write

Anlogic DS400 v4.5.9, June 2023, §4.4 pp.90-92 (PDF pp.95-97) is the
shared EF2L15/45 LG144 pin table. Package drawing §4.9.4, p.106.
SHA256 e95db5f86a1d297b15192a09ef98fb8f01a0ffc3da11b1ed650cd7bbc4f14c8c.
DS401 v1.3, Feb 2025, p.3, EF2L15LG144B row (C5143720):
https://atta.szlcsc.com/upload/public/pdf/source/20250318/9D1FA6B5641BEB67CE12C480629946D3.pdf
DS401 advertises 113 user IO. Don't infer a free IO count from the 114
IO-labelled rows in DS400. Dedicated configuration functions stay reserved.
"""
import argparse
import csv
import io
from itertools import product
from pathlib import Path

from .common import C06, DBV, PW14, PW20, SCHEM, block, protected_switch, test, u_pins, v244
from .interface import Circuit, SIDES

A = IO = 'AON3V3'
G = 'GND'
S6 = 'Package_TO_SOT_SMD:SOT-23-6'
DS400 = 'https://atta.szlcsc.com/upload/public/pdf/source/20240719/FDFD16A107E56F8FD9F1824888F6618E.pdf'
TARGET = Path(__file__).resolve().parents[1] / 'logic/g2'

# Permanent package data in physical pad order, six pins per line. The CSV
# also retains mux options not used by the guard. Never sort by pad *name*.
PADS = """
IO_BE1N_0,D1 IO_BE1P_0,D0 IO_BE2N_0 IO_BE2P_0 IO_BE3N_GCLKIOB_1_0 IO_BE3P_GCLKIOB_0_0
VCCIO0 GND IO_BE4P_0 IO_BE4N_0 IO_BE5P_0,D2 IO_BE5N_0,D3
IO_BE6P_0 IO_BE6N_0 IO_B1_0 VCCIO0 IO_B2_0,DPCLKIO_3 GND
IO_BE7P_GCLKIOB_2_0 IO_BE7N_GCLKIOB_3_0 IO_BE8P_0,DPCLKIO_4 IO_BE8N_0 IO_BE9P_0 IO_BE9N_0
IO_BE10P_0 IO_BE10N_0 IO_BE11P_GCLKIOB_4_0,D4 IO_BE11N_GCLKIOB_5_0,D5 GND VCCIO0
IO_B3_0 IO_BE12P_0 IO_BE12N_0 IO_BE13P_0,D6 IO_BE13N_0,D7 VCCAUX
VCCIO1 IO_R1P_1 IO_R1N_1 IO_R2P_1 IO_R2N_1 IO_R3P_1
IO_R3N_1 IO_R4N_1 IO_R4P_1 GND IO_R5P_1 IO_R5N_1
IO_R6N_GCLKIOR_1_1,LVDSTX_1N IO_R6P_GCLKIOR_0_1,LVDSTX_1P VCCIO1 IO_R7P_1 GND IO_R7N_1,DPCLKIO_5
IO_R8N_GCLKIOR_3_1,LVDSTX_1N IO_R8P_GCLKIOR_2_1,LVDSTX_1P IO_R9P_1,DPCLKIO_6 IO_R9N_1 IO_R10P_1,LVDSRX_1P IO_R10N_1,LVDSRX_1N
IO_R11P_1 IO_R11N_1 GND GND IO_R12N_1 VCCIO1
IO_R12P_1 IO_R13P_1,SCLK IO_R13N_1 IO_R14N_1 IO_R14P_1 VCCAUX
IO_TE1N_2,GPIO4 IO_TE1P_2,GPIO3 IO_TE2N_2,GPIO13 IO_TE2P_2,GPIO12 IO_TE3N_2,GPIO11 IO_TE3P_2,GPIO10
VCCIO2 GND IO_TE4N_2 IO_TE4P_2 IO_TE5N_2,GPIO9,DPCLKIO_7,ADC1_CH3 IO_TE5P_2,GPIO8,ADC1_CH2
IO_TE6N_2 IO_TE6P_2 IO_TE7N_GCLKIOT_3_2 VCCIO2 IO_TE7P_GCLKIOT_2_2 GND
IO_TE8N_GCLKIOT_1_2 IO_TE8P_GCLKIOT_0_2 IO_T1_2 IO_T2_2,GPIO7,ADC1_CH1 IO_T3_2,GPIO6,DPCLKIO_8,ADC1_CH0 IO_T4_2,GPIO5,ADC0_VREF
IO_TE9N_2,GPIO1,ADC1_VREF IO_TE9P_2,GPIO0,ADC1_CH4 IO_TE10N_2 IO_TE10P_2 GND VCCIO2
IO_T5_2 IO_TE11P_2 IO_TE11N_2 IO_TE12P_2 IO_TE12N_2 VCCAUX
IO_L1_3,DONE IO_L3_3,INITN IO_L1N_3,ADC0_CH5 IO_L1P_3,ADC0_CH0 IO_L2N_3 IO_L2P_3
IO_L3P_3,ADC0_CH6 GND IO_L3N_3,ADC0_CH7 NC IO_L2_3,PROGRAMN IO_L4_3,JTAGEN
IO_L4N_3,DPCLKIO_1 IO_L4P_3 VCCIO3 GND IO_L5N_GCLKIOL_1_3,ADC0_CH1,LVDSRX_0N IO_L5P_GCLKIOL_0_3,ADC0_CH2,LVDSRX_0P
IO_L6N_GCLKIOL_3_3,ADC0_CH3,LVDSTX_0N IO_L6P_GCLKIOL_2_3,ADC0_CH4,LVDSTX_0P VCCIO3 IO_L7_3,TMS IO_L6_3,TCK IO_L7P_3,DPCLKIO_2,LVDSTX_0P
IO_L7N_3,LVDSTX_0N GND VCCIO3 IO_L8_3,TDI IO_L5_3,TDO IO_L8N_3
IO_L8P_3 IO_L9P_3 IO_L9N_3 IO_L10N_3 IO_L10P_3 VCCAUX
""".split()

# DS400 Tables 2-9-5, 2-9-6: these pins pull up during configuration even
# with HSWAPEN=1. Table 3-1-10 note 3 excludes ADC pads from live insertion.
FIXED_PULLUP = {73,74,75,76,77,78,83,84,94,95,96,97,98}
CONFIG_DATA = {1,2,11,12,27,28,34,35,68}
NO_HOTPLUG = {112,111,115,117,125,126,127,128,83,84,94,95,96,97,98}
CONFIG = {
    109: ('DONE',     'EF_DONE',    'open_collector'),
    110: ('INITN',    'EF_INIT_N',  'open_collector'),
    119: ('PROGRAMN', 'EF_PROG_N',  'input'),
    120: ('JTAGEN',   'EF_JTAG_EN', 'input'),
    130: ('TMS',      'EF_TMS',     'input'),
    131: ('TCK',      'EF_TCK',     'input'),
    136: ('TDI',      'EF_TDI',     'input'),
    137: ('TDO',      'EF_TDO',     'tri_state'),
}
# Local, covered, unpowered-fixture access only. No live cable, no 5 V,
# no reference above VCCAUX, and no drive until AON is established. None
# of these is active in guard_g2. Requalify source impedance for ADC use.
EXPANSION = {95:'ADC1_CH0', 94:'ADC1_CH1', 84:'ADC1_CH2', 83:'ADC1_CH3',
             98:'ADC1_CH4', 97:'ADC1_VREF', 143:'DBG0', 35:'DBG1'}

# Side order in every vector is N=0, E=1, S=2, W=3. With U850 on B.Cu,
# banks 0,1,2,3 physically face W,N,E,S respectively. All are at 3.3 V.
PINBANK = {
    'W': [1,2,11,12,27,28,34,     9,10,13,14,15,17,       3,4,5,6,19],
    'N': [38,39,40,41,42,43,44,   45,47,48,49,50,52,      54,55,56,57,58],
    'E': [73,74,75,76,77,78,81,   82,85,86,87,89,91,      99,100,103,104,105],
    'S': [111,112,115,117,125,127,128, 113,114,121,122,132,133, 138,139,140,141,142],
}
SIDE_SIGNALS = [
    ('detect_n','DET_N','I'), ('selected','AUX_SEL','I'), ('aux_fault_n','AUX_FAULT_N','I'),
    ('aux_dry','AUX_DRY','I'), ('main_dry','MAIN_DRY','I'), ('role_ok','ROLE_OK','I'),
    ('main_fault_n','MAIN_FAULT_N','I'), ('rx_kill','RX_KILL','O'),
    ('export_main','OUT_EN','O'), ('export_aux','AUX_EN','O'), ('transmit','TX_EN','O'),
    ('receive_n','RX_EN_N','O'), ('connect_side','ISO','O'),
    ('run_pin','IO_RUN_OK','Z'), ('health_pin','IO_HEALTH_OK','Z'), ('sync_pin','IO_SYNC','Z'),
    ('trig_pin','IO_TRIG','Z'), ('event_pin','IO_EVENT','Z'),
]
COMMON = [
    (126,'clk','GUARD_CLK','D'),
    (20,'sck','FLASH_SCK','S'), (21,'sel_n','GUARD_CS_N','S'),
    (22,'mosi','FLASH_MOSI','S'), (23,'miso','FLASH_MISO','S'),
    (24,'reset_ok','RESET_OK','I'), (25,'stop_ok','LOCAL_STOP_OK','I'),
    (26,'arm','ARM_REQ','I'), (31,'main_good','MAIN_GOOD','I'),
    (32,'root_n','ROOT_SENSE_N','I'), (33,'pd_ok','PD_SENSE','I'),
    (59,'fault_n','PWR_FAULT_N','I'), (60,'card_health','HEALTH','I'),
    (61,'id_ok','ID_FAULT_N','I'), (62,'f3_ok','F3_FAULT_N','I'),
    (65,'f5_ok','F5_FAULT_N','I'), (67,'event_local','LOCAL_EVENT','I'),
    (69,'enable3','F3_ON','O'), (70,'enable5','F5_ON','O'), (71,'release_card','RESET_REQ','O'),
    (92,'permit_out','GUARD_PERMIT','O'), (93,'sync_local','TIME_SYNC','O'),
    (106,'trig_local','TIME_TRIG','O'), (107,'guard_ready_n','GUARD_READY_N','O'),
]


def pinmap():
    """Physical pin, RTL bit, external net, path. READY_N drives glue directly."""
    entries = COMMON.copy()
    for i, side in enumerate(SIDES):
        assert len(PINBANK[side]) == len(SIDE_SIGNALS)
        for pin, (port, net, kind) in zip(PINBANK[side], SIDE_SIGNALS):
            entries.append((pin, f'{port}[{i}]', side+'_'+net, kind))
    assert len(PADS) == 144 and len(entries) == 96
    assert all(len(set(column)) == len(entries) for column in list(zip(*entries))[:3])
    for pin, port, _, kind in entries:
        assert PADS[pin-1].startswith('IO_') and pin not in CONFIG and pin not in EXPANSION
        if pin in FIXED_PULLUP | CONFIG_DATA:
            assert kind == 'I', (pin, port)
        if pin in NO_HOTPLUG:
            assert kind in ('I','D'), (pin, port)
        if port == 'clk':
            assert 'GCLKIOL_0_3' in PADS[pin-1]
    return sorted(entries)


def package():
    """Map every physical lead to short symbol name, actual PCB net and ERC type."""
    pins = {}
    for n, name in enumerate(PADS, 1):
        label = name.split(',')[0].split('_GCLK')[0]
        if name.startswith('VCC'):
            # AON enters through the common supply tree. Its source is
            # explicitly modelled there, not via a fictitious power flag.
            pins[n] = (label, A, 'passive')
        elif name == 'GND':
            pins[n] = (label, G, 'passive')
        elif n in CONFIG:
            assert CONFIG[n][0] in name.split(',')
            pins[n] = CONFIG[n]
        elif n in EXPANSION:
            assert name.startswith('IO_') and (EXPANSION[n].startswith('DBG') or EXPANSION[n] in name.split(','))
            pins[n] = (label, 'EF_'+EXPANSION[n], 'bidirectional')
        else:
            pins[n] = (label, None, 'passive')
    for pin, port, net, kind in pinmap():
        role = {'I':'input','O':'output','S':'input','D':'input','Z':'bidirectional'}[kind]
        if port == 'miso':
            role = 'tri_state'
        if kind in 'IOS' and port != 'guard_ready_n':
            net = 'G_'+net
        pins[pin] = (pins[pin][0], net, role)
    assert {n for n, (_,net,_) in pins.items() if net is None} == {68,96,118}
    assert {n for n, (_,net,_) in pins.items() if net == A} == {
        7,16,30,36,37,51,66,72,79,88,102,108,123,129,135,144}
    assert {n for n, (_,net,_) in pins.items() if net == G} == {
        8,18,29,46,53,63,64,80,90,101,116,124,134}
    return pins


def supply(c):
    # DS400 Table 3-1-5: all 4 VCCIO banks and all VCCAUX share AON3V3.
    # VCCIO2 also feeds internal memory. VCCIO3 sets the JTAG level. No
    # external core bias. Verify <100 mV p-p at VCCAUX under switch load.
    # TPS3808 has an open-drain RESET. CT open gives 12..28 ms above
    # threshold, meeting the 10 ms POR interval in DS400 §3.1.6.
    put, r, cap = block(c, 800, 'Guard sequence', 'B')
    put('U','TPS3808G33DBVR',S6,79,48,
        u_pins('RESET_N GND MR_N CT SENSE VDD',['EF_PROG_N',G,A,None,A,A]),
        url=SCHEM+'tps3808.pdf',note='AON3V3 supervisor, 3.07 V nominal, CT open. Probe may pull PROGRAMN low.')
    cap(81.2,48,A,rot=90)
    for i,net in enumerate(('EF_PROG_N','EF_INIT_N','EF_DONE','GUARD_READY_N')):
        r('4k7' if i != 3 else '2k2',77+i*1.4,51,net,A,rot=90)

    # Slow open-drain edges require Schmitt inputs. Gate diagnostic SPI
    # independently of BASE_OK. The fixture grounds MR_N before JTAG,
    # inhibiting the buffers and forcing the MCU to reset its stale ARM.
    put('U','SN74HCS11PWR',PW14,86.5,40,
        u_pins('1A 1B 2A 2B 2C 2Y GND 3Y 3A 3B 3C 1Y 1C VCC',
               ['EF_PROG_N','EF_INIT_N','EF_CFG_OK','EF_USER_OK','RESET_OK','EF_SPI_ON',G,
                'EF_HW_OK','EF_SPI_ON','BASE_OK','MR_N','EF_CFG_OK','EF_DONE',A]),
        url=SCHEM+'sn74hcs11.pdf',note='CFG=PROGRAMN & INITN & DONE. SPI=CFG & USER & RESET_OK. HW=SPI & BASE_OK & MR_N.')
    cap(89.4,43.5,A)
    put('U','SN74LVC1G14DBVR',DBV,85.8,45.7,
        u_pins('NC A GND Y VCC',[None,'GUARD_READY_N',G,'EF_USER_OK',A]),
        url=SCHEM+'sn74lvc1g14.pdf',note='User logic must actively sink READY_N. DONE alone cannot enable outputs.')
    cap(88,45.7,A,rot=90)
    # SN74LVC1G98 Table 7-1: Y=!(C ? A : B). With B=0, C=PROGRAMN
    # masks the 2 V HCS stage during supply ramp within LVC operating limits.
    put('U','SN74LVC1G98DBVR',S6,85.8,49.5,
        u_pins('B GND A Y VCC C',[G,G,'EF_HW_OK','GUARD_OE_N',A,'EF_PROG_N']),
        url=SCHEM+'sn74lvc1g98.pdf',note='Schmitt NAND. PROGRAMN low forces GUARD_OE_N high independently of the HCS stage.')
    cap(88,49.5,A,rot=90)
    r('4k7',83.4,49.5,'GUARD_OE_N',A,rot=90)
    r('10k',83.4,45.7,'EF_SPI_ON',G,rot=90)
    r('10k',89.4,45.7,'EF_HW_OK',G,rot=90)

    put, r, cap = block(c, 820, 'Guard boot', 'B')
    put('Y','ASE-12.000MHZ','Oscillator:Oscillator_SMD_Abracon_ASE-4Pin_3.2x2.5mm',71,47.7,
        u_pins('OE GND OUT VDD',[A,G,'EF_CLK_SRC',A]),height=1.2,
        note='3.3 V LVCMOS. Local 12 MHz clock into P126 GCLKIOL_0_3. No external clock before AON.')
    cap(68.6,48.3,A,rot=90)
    r('33R',73.4,47.1,'EF_CLK_SRC','GUARD_CLK',rot=90)

    # DS400 §§2.9.1, 2.9.3, 2.9.7. Internal MSPI x1, programming by
    # JTAG. VREF is sense-only. Probe holds MR_N low until config is
    # stable. Probe tristates with target off, NEVER supplies the board.
    r('2k2',75.3,46.9,'EF_JTAG_EN',A,rot=90)
    for i,net in enumerate(('EF_TMS','EF_TCK','EF_TDI')):
        r('10k',62.2+i*1.6,46.9,net,A,rot=90)
    r('33R',66.8,49.5,'EF_TCK_PAD','EF_TCK',rot=90)
    r('33R',63.1,49.5,'EF_TDO','EF_TDO_PAD',rot=90)
    for i,net in enumerate((A,G,'EF_TMS','EF_TCK_PAD','EF_TDI','EF_TDO_PAD',
                            'MR_N','EF_PROG_N','EF_INIT_N','EF_DONE',G)):
        test(c, 'TP'+str(820+i), 60+2*i, 53, net, 'Guard boot')
    for i,(pin,name) in enumerate(EXPANSION.items()):
        x,y = (88,31+1.9*i) if i < 6 else ((58,43) if pin == 143 else (58,23))
        pad = 'TP_'+name
        r('1k',x,y,'EF_'+name,pad,
          note='Reserved service pad. Connect only with power off. ADC disabled. No 5 V or over-rail drive.')
        test(c, 'TP'+str(831+i), x+(2.2 if i < 6 else -2.2), y, pad, 'Guard boot')


def populate(c):
    supply(c)
    pins = package()
    _, _, cap = block(c, 850, 'Guard decoupling', 'B')
    for n,(name,net,_) in pins.items():
        if net != A:
            continue
        edge,j = divmod(n-1,36)
        d = (j-17.5)*.5
        dx,dy = [(-12.8,-d),(d,-12.8),(12.8,d),(-d,12.8)][edge]
        x,y = 72+dx,33.6+dy
        cap(x,y,A,rot=(edge%2)*90,note=f'U850 pin {n} {name}. Minimize return loop.')
        if name == 'VCCAUX':
            cap(x+1.6*(edge%2),y+1.6*(1-edge%2),A,'4u7 10V',fp=C06,rot=(edge%2)*90)
    c.add('U850','EF2L15LG144B','Package_QFP:LQFP-144_20x20mm_P0.5mm',72,33.6,
          {n:(name,net) for n,(name,net,_) in pins.items()},
          roles={n:role for n,(_,_,role) in pins.items()},pg='Hardware guard',
          height=1.6,side='B',lcsc='C5143720',url=DS400+'#page=95',
          note='Anlogic SALELF 2, single supply, 4 Mbit internal MSPI x1. Reserve PROGRAMN/INITN/DONE and JTAG. TD HSWAPEN=1.')

    put, r, cap = block(c, 900, 'Guard isolation', 'F')
    # Seven monitors plus one local input per side, then one octet of
    # local controls. Six side commands plus up to two local commands.
    # Grouping by destination avoids control chains crossing unrelated sides.
    signals = pinmap()
    groups = {
        'I': [('W',(67,34.4),[31]), ('N',(67,25.6),[59]), ('E',(82,34.4),[62]),
              ('S',(71.2,41.8),[67]), (None,(59.4,34.4),[24,25,26,32,33,60,61,65])],
        'O': [('W',(59.4,25.6),[]), ('N',(75,25.8),[69,70]),
              ('E',(82.8,25.6),[71,92]), ('S',(79,42),[93,106])],
    }
    for kind, bundles in groups.items():
        used = []
        for side,(x,y),extra in bundles:
            group = [(n,net) for n,_,net,k in signals
                     if k == kind and (n in extra or (side and n in PINBANK[side]))]
            assert 0 < len(group) <= 8
            used.extend(n for n,_ in group)
            inputs = [net if kind == 'I' else 'G_'+net for _,net in group]
            outputs = ['G_'+net if kind == 'I' else net for _,net in group]
            oe = G if kind == 'I' else 'GUARD_OE_N'
            put('U','SN74LVC244APWR',PW20,x,y,
                v244(inputs+[G]*(8-len(group)),outputs+[None]*(8-len(group)),oe,A),
                url=SCHEM+'sn74lvc244a.pdf',
                note=('AON input buffer with Ioff.' if kind == 'I' else
                      'Ioff. Both banks high impedance until configuration, ready and independent hardware interlocks agree.'))
            cap(x+3,y-4,A)
            if kind == 'O':
                for j,(pin,net) in enumerate(group):
                    # Defined 244 inputs in both the blank and configured device.
                    # 250 uA * 2.2k < 0.8 V (IOBE) or 29k minimum pullup (IOBB).
                    r('2k2 1%',x+(-4.7 if j < 4 else 4.7),y-2.25+1.5*(j%4),
                      'G_'+net,A if net.endswith('_RX_EN_N') else G)
        assert sorted(used) == [n for n,p,_,k in signals if k == kind and p != 'guard_ready_n']

    for j,net in enumerate(('TIME_SYNC','TIME_TRIG')):
        r('47k',55+j*2,27,net,G,rot=90)

    # Keep the MCU isolation switch on the same sheet as the enable path
    # and JTAG access. This is the user SPI bus, never a configuration bus.
    put, r, cap = block(c, 840, 'Guard boot')
    put('U','TMUX1511PWR',PW14,49,32,
        protected_switch([('EF_SPI_ON',net,'G_'+net) for _,_,net,k in signals if k == 'S'],A),
        url=SCHEM+'tmux1511.pdf',note='MCU SPI to configured user logic only. The recovery NOR has its own chip select.')
    cap(52,29,A)
    for j,net in enumerate(('G_GUARD_CS_N','G_FLASH_SCK','G_FLASH_MOSI','G_FLASH_MISO')):
        r('10k' if not j else '47k',49+2*j,35,net,A if not j else G)


def artifacts():
    # ADC and SDC syntax: Anlogic TD User Guide V4.2, Appendix 10.
    # https://justanotherelectronicsblog.com/wp-content/uploads/2018/11/TD_User_Guide_V4.2_english.pdf
    signals = {pin:(port,net,kind) for pin,port,net,kind in pinmap()}
    table = io.StringIO()
    writer = csv.writer(table, lineterminator='\n')
    writer.writerow(('pin','ds400_page','bank','type','pad_and_mux','pcb_net','electrical','rtl_port',
                     'board_net','path','fixed_config_pullup','no_hotplug'))
    for n,(_,actual,role) in package().items():
        port,net,kind = signals.get(n,('','',''))
        pad = PADS[n-1]
        # DS400 labels P144 VCCAUX as bank 3, and uses a dash for the
        # other three VCCAUX leads. Preserve that distinction in the audit.
        bank = '' if n in (36,72,108) else (n-1)//36
        io_type = ('IOBB' if bank in (0,2) else 'IOBE') if pad.startswith('IO_') else ''
        writer.writerow((n,90+(n>52)+(n>102),bank,io_type,pad,actual,role,port,net,kind,
                         int(n in FIXED_PULLUP | CONFIG_DATA | CONFIG.keys()),int(n in NO_HOTPLUG)))
    adc = ('# Generated by design.guard_g2 for EF2L15LG144B. Confirm assignments with TD before release.\n'
           '# Feature settings in TD: internal MSPI x1, HSWAPEN=1. Keep ProgPin, InitPin, DonePin and JtagPin dedicated.\n'
           '# PULLTYPE below is for user mode. Fixture and reserve pads are deliberately absent.\n')
    for pin,(port,_,_) in signals.items():
        adc += f'set_pin_assignment {{{port}}} {{LOCATION=P{pin}; IOSTANDARD=LVCMOS33; PULLTYPE=NONE;}}\n'
    sdc = ('# 12 MHz Y820 on U850 P126. Review asynchronous SPI, CDC and board delays in TD before release.\n'
           'create_clock -name clk -period 83.333 [get_ports {clk}]\n')
    return {'ef2_pins.csv':table.getvalue(), 'guard_g2.adc':adc, 'guard_g2.sdc':sdc}


def check_hardware():
    """Check package wiring and the external interlock, independently of RTL."""
    c = Circuit('base')
    populate(c)

    def net(ref,pad):
        return c.parts[ref].pins[str(pad)][1]

    def leads(ref):
        return tuple(net(ref,p) for p in range(1,len(c.parts[ref].pins)+1))

    assert leads('U800') == ('EF_PROG_N',G,A,None,A,A)
    assert leads('Y820') == (A,G,'EF_CLK_SRC',A)
    assert leads('R820') == ('EF_CLK_SRC','GUARD_CLK')
    assert leads('R825') == ('EF_TCK_PAD','EF_TCK')
    assert leads('R826') == ('EF_TDO','EF_TDO_PAD')
    assert [net(f'TP{n}',1) for n in range(820,831)] == [
        A,G,'EF_TMS','EF_TCK_PAD','EF_TDI','EF_TDO_PAD','MR_N','EF_PROG_N','EF_INIT_N','EF_DONE',G]
    assert [net('U850',p) for p in (109,110,119,120,130,131,136,137)] == [
        'EF_DONE','EF_INIT_N','EF_PROG_N','EF_JTAG_EN','EF_TMS','EF_TCK','EF_TDI','EF_TDO']
    resistors = {leads(ref):part.value for ref,part in c.parts.items() if ref.startswith('R')}
    for signal in ('EF_PROG_N','EF_INIT_N','EF_DONE','GUARD_READY_N','EF_JTAG_EN','GUARD_OE_N'):
        assert (signal,A) in resistors, signal

    # TI PW20 pin pairs, with independent active-low enables at 1 and 19.
    # Check the physical 244 inputs/outputs, including both unused channels.
    pairs = ((2,18),(4,16),(6,14),(8,12),(11,9),(13,7),(15,5),(17,3))
    links = []
    for n in range(900,909):
        ref = f'U{n}'
        assert net(ref,10) == G and net(ref,20) == A
        assert net(ref,1) == net(ref,19) == (G if n < 905 else 'GUARD_OE_N')
        links.extend((net(ref,i),net(ref,o)) for i,o in pairs)
    assert links.count((G,None)) == 2
    for pin,port,signal,path in pinmap():
        internal = net('U850',pin)
        if path == 'I':
            assert links.count((signal,internal)) == 1
        if path == 'O' and port != 'guard_ready_n':
            assert links.count((internal,signal)) == 1
            default = A if signal.endswith('_RX_EN_N') else G
            assert resistors[internal,default] == '2k2 1%'
    assert leads('U840') == ('EF_SPI_ON','FLASH_SCK','G_FLASH_SCK','EF_SPI_ON','GUARD_CS_N',
                             'G_GUARD_CS_N',G,'G_FLASH_MOSI','FLASH_MOSI','EF_SPI_ON',
                             'G_FLASH_MISO','FLASH_MISO','EF_SPI_ON',A)

    # Evaluate physical leads using TI SN74HCS11, SN74LVC1G14 and
    # SN74LVC1G98 Table 7-1 (ordered C,B,A). Digital steady states only.
    sources = ('EF_PROG_N','EF_INIT_N','EF_DONE','GUARD_READY_N','RESET_OK','BASE_OK','MR_N')
    for b in product((False,True),repeat=len(sources)):
        state = {**dict(zip(sources,b)),G:False,A:True}
        state[net('U802',4)] = not state[net('U802',2)]
        for out,*inputs in ((12,1,2,13),(6,3,4,5),(8,9,10,11)):
            state[net('U801',out)] = all(state[net('U801',p)] for p in inputs)
        index = sum(state[net('U803',p)] << bit for bit,p in enumerate((3,1,6)))
        state[net('U803',4)] = (1,1,0,0,1,0,1,0)[index]
        spi = b[0] and b[1] and b[2] and not b[3] and b[4]
        assert state['EF_SPI_ON'] == spi, b
        assert (not state['GUARD_OE_N']) == (spi and b[5] and b[6]), b


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check',action='store_true')
    mode.add_argument('--write',action='store_true')
    args = parser.parse_args()
    if not __debug__:
        parser.error('Re-run without -O to enable hardware checks')
    check_hardware()
    for filename,data in artifacts().items():
        path = TARGET / filename
        if args.write:
            path.write_text(data,encoding='utf-8')
        elif path.read_bytes() != data.encode():
            raise SystemExit(f'Stale G2 pin data: {path}')
    print('EF2L15LG144B: 144 leads, 96 assigned RTL bits, 8 configuration/JTAG leads, 128 gate states checked.')

