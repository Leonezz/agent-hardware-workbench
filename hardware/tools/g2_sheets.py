"""G2 design intent and review-page ordering. Only PCB net labels carry connectivity."""
from schematic import Block, sections as common


def power_paths(side, parts):
    """Keep load paths continuous across switches, clamps and two-terminal shunts.

    The two eFuses face different rails. Only the common MP node is shared.
    Block.wire checks that every connection agrees with the source netlist.
    """
    def part(kind, a, b, pins=('1','2')):
        item,=(s for s in parts.values() if s.t==kind and
               all(s.a.pins.get(p,(None,None))[1]==n for p,n in zip(pins,(a,b))))
        return item

    mp,main,apwr,aux,send,limit_net=(side+'_'+key for key in ('MP','MAIN','APWR','AUX','A_SEND','A_LIMIT'))

    cell=Block(143,89)
    tx=cell.add(part('U','EXPORT20',mp,('6','8')),31,24)
    rx=cell.add(part('U',mp,'BUS20',('6','8')),106,69)
    shunt=cell.add(part('R',mp,main),106,39)
    tvs=cell.add(part('D','GND',mp,('1','4')),27,61)
    clamp=cell.add(part('D',mp,'GND'),48,72,270,'side')
    cell.notes.extend([('01   /   MAIN export',3,4),('To the two MAIN contacts',87,30),
                       ('02   /   MAIN intake',86,48)])
    def joined(pins, numbers, dx):
        taps=[cell.lead(pins[str(n)],dx=dx) for n in numbers]
        for a,b in zip(taps,taps[1:]):
            cell.wire(a,b)
        return taps[-1]
    a=joined(tx,(8,14),2)
    b=joined(rx,(6,16),-2)
    top=cell.lead(a,dx=66-a.x)
    tee=cell.lead(top,dy=shunt['1'].y-top.y)
    cell.wire(tee,shunt['1'])
    cell.label(cell.lead(tee,dx=-5),-1)
    bottom=cell.lead(tee,dy=b.y-tee.y)
    cell.wire(bottom,b)
    protected=joined(tvs,(4,5,6),2)
    node=cell.lead(protected,dx=clamp['1'].x-protected.x)
    cell.wire(node,clamp['1'])
    cell.label(cell.lead(clamp['2'],dy=3))
    cell.wire(node,cell.lead(bottom,dy=node.y-bottom.y))
    yield cell

    cell=Block(143,61)
    sw=cell.add(part('U','PILOT5',send,('1','6')),24,14)
    limit=cell.add(part('R',send,limit_net),58,17)
    block=cell.add(part('D',apwr,limit_net),79,17,180)
    shunt=cell.add(part('R',apwr,aux),115,17)
    tvs=cell.add(part('D',apwr,'GND'),74,36,270,'side')
    drain=cell.add(part('R',apwr,'GND'),94,36,270,'side')
    cold=cell.add(part('D','BOOT_RAW',apwr),114,26,180)
    cell.notes.extend([('03   /   Current-limited pilot',3,4),('Cold bias only',104,32)])
    start=joined(sw,(5,6),2)
    cell.wire(start,limit['1'])
    cell.label(cell.lead(start,dy=5))
    tap=cell.lead(limit['2'],dx=4)
    cell.label(cell.lead(tap,dy=5),-1)
    cell.wire(tap,block['2'])
    rail=cell.lead(block['1'],dx=11)
    cell.wire(rail,shunt['1'])
    node=cell.lead(rail,dy=9)
    cell.wire(node,cold['2'])
    cell.wire(node,drain['1'])
    sense=cell.lead(node,dx=-20)
    cell.wire(sense,tvs['1'])
    cell.label(cell.lead(sense,dx=-3),-1)
    ground=cell.lead(tvs['2'],dy=5)
    cell.wire(ground,cell.lead(drain['2'],dy=5))
    cell.label(cell.lead(ground,dx=-3),-1)
    yield cell

def overview(c):
    return (
        'G2   /   E32 pilot and power fabric',
        [('LOCAL SUPPLY',('J8','Core input','ROOT20 and PD_OK'),('U302','Local fuse','BUS20 to LOCAL20'),('U303','Local buck','SYS5 feeds AON')),
         ('COLD IDENTITY',('J1','Keyed E32','2 x DET and ROLE'),('U1002','Intake select','BOOT3V3 and LAT'),('U1010','Face identity','SI/O and serial')),
         ('SOURCE GRANT',('U1','CH32V307','Read ID on PE2..5'),('U850','EF2L15LG144B','Lease and revoke'),('U700','North monitor','ALERT to TX latch')),
         ('FUNCTION ENABLE',('U840','User SPI','Isolated from boot'),('U850','Hardware guard','GUARD_PERMIT'),('J7','F24 slot','PERMIT and RESET_N'))],
        ['Review only. Fit either J8 for Core or J7 for IO. Only a single root is permitted. E28 is incompatible.',
         'Keep physical outputs inhibited. Qualify pod sequence, reverse blocking, inrush, brownouts and contact heating first.',
         'Use the G2 SPI format. Fit the B variant only. ADC1 and debug pads are internal fixture points. JTAG must not back-power AON.'])

def sections(c):
    common_pages={key:(key,note,groups) for key,note,groups in common('base')}
    pages=[
        ('Root and local rails',
         'The local 5 V supply serves the controller, FPGA and function slot. The expansion current bypasses the local fuse.',
         [('Root intake and local fuse','Root power','Local fuse'),('SYS5 and switched 3.3 V','Local 5V','Switch 3V3')]),
        ('Bias and supervision',
         'Pilot feeds selection only. U309 with C326 sets capture after dry dwell. Derive AON3V3 from SYS5. Check loaded SYS5 >= 4.85 V.',
         [('Pilot bias','Cold bias'),('Supervisor and management buck','Management')]),
        ('Voltage qualification',
         'Each port has its own TLV9032 and local 75 mV reference. Verify both wet thresholds, leakage and ground bounce at temperature.',
         [('Contact voltage and threshold references','Port voltage')]),
        ('Intake election',
         'One cold capture. Require dual DET and dry dwell first, then ROLE and valid MAIN. RX_KILL can only revoke. Power down to reselect.',
         [('One-hot intake and loss detection','Parent latch')]),
        ('Expansion power',
         'U399 requires local BASE_OK, commanded trunk and measured window. A trunk trip inhibits all exports but preserves local diagnostics.',
         [('Export interlocks and role controls','Power grants')]),
        ('Trunk protection',
         'Check true reverse blocking and both the extension and local branch limits. Confirm latch behavior with short and open loads.',
         [('Protected output trunk and voltage fault latch','Main outputs')]),
        ('Identity before power',
         'PE2 to PE5 are independent open drains in N E S W order. Check face code, board identity and CRC before granting MAIN. No authentication.',
         [('Source reader and cold responder   /   one independent serial EEPROM per side','Pilot identity')]),
        common_pages['Function slot'],
        common_pages['Controller and recovery'],
        ('Guard startup',
         'Use JTAG with fixture MR_N held low. PROGRAMN, INITN, DONE, READY and hardware reset qualify the user SPI and buffered outputs.',
         [('3.3 V supervisor and clock','Guard sequence'),('User SPI, JTAG and fixture pads','Guard boot')]),
        ('Anlogic EF2L15',
         'LG144 B variant only. Side vector order is N E S W. Use the G2 ADC and SDC constraints. Verify configuration pulls and timing in TD.',
         [('U850   /   programmable interlock','Hardware guard'),('Local AON3V3 bypass','Guard decoupling')]),
        ('Guard isolation',
         'Ioff buffers and passive defaults keep external enables inactive until hardware release. Independent sideband contacts remain isolated.',
         [('Monitor inputs and qualified outputs   /   default states during configuration','Guard isolation')]),
        common_pages['Gigabit switch'],common_pages['Stack interfaces']
    ]
    for i,s in enumerate('NESW'):
        a=0x42+2*i
        pages.extend([
            (s+'   /   Links and meters',
             f'J{i+1} is E32-{s}. MAIN 0x{a:02X} and pilot 0x{a+1:02X} read positive outwards. MAIN ALERT is open drain on the TX fault input.',
             [('E32 and sideband','Perimeter '+s),('P'+str(i)+' magnetics and Kelvin inputs','Isolation '+s,'Current '+s)]),
            (s+'   /   Power switches',
             f'{s}_MP and {s}_APWR face the board. MAIN and AUX face the pod. An incoming pilot powers only the cold bias and role circuitry.',
             [('MAIN, pilot and protection','Edge '+s+' power')]),
            (s+'   /   Qualification',
             'Both end contacts must agree. Check the analog ROLE window and the release path before enabling a mating pair.',
             [('Intake and hardware inhibit','Edge '+s+' receive'),('Signal ESD','ESD '+s)])])
    return pages
