#!/usr/bin/env python3
"""E28 A3 review sheets. Sections are sampled from the same OCC solids as the STEP."""
import argparse
import json
from functools import cache
from pathlib import Path

from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

import drawing as d
from drawing import (tx, line, dot, rect, table, notes, panel, dim, vdim, INK, DARK,
                     BLUE, MUTED, HAIR, SOFT, RED, WHITE, BOLD)
import e28 as m

STEEL = '#859ba6'
GOLD = '#f2bd54'
COPPER = '#d48242'
PAD = '#b86431'
BOND = '#748d96'
SPRING = '#405c66'
BOX = '#d8e0e5'
SEAT = '#e2f0f0'
CORE = '#bed7d2'
GASKET = '#99cdca'
PALETTE = dict(sleeve=GOLD, piston='#ffda80', target=GOLD, spring=SPRING,
               board=CORE, socket=SEAT, nose=GASKET, button='#c7a759',
               conductor=COPPER, bond=BOND, solder=STEEL, pth=PAD)
PIN_COL = 2
U = dict((n, x) for n, x, _ in m.interface_points('N'))[PIN_COL]


def start(i, title, label):
    d.c.bookmarkPage('E28-%s' % i)
    d.c.addOutlineEntry('E28-%02d  %s' % (i, title), 'E28-%s' % i)
    rect(14, 12, 22, 10, BLUE, None, r=.75)
    tx(25, 19.3, 'E28', 5.2, WHITE, BOLD, 'mid')
    tx(41, 19.9, title, 6.4)
    tx(406, 15, 'G1    /    CONTACT ENGINEERING      %02d  —  04' % i, 3.2, BLUE, BOLD, 'right')
    tx(406, 21.1, label, 3.1, MUTED, align='right')
    line(14, 26, 406, 26, INK, .36)


def end(i):
    line(14, 277, 406, 277, INK, .3)
    tx(14, 283, 'G1   /   E28-01      •      A3   /   mm      •      %02d   /   04' % i, 3, BLUE, BOLD)
    tx(209, 283, '定制接触组件  /  仅限断电拼拆  /  未定型，禁止据此投产', 3.1, RED, align='mid')
    tx(406, 283, '100% 实际大小打印  /  尺寸以标注值及 STEP 为准', 2.9, MUTED, align='right')
    d.c.showPage()


def legend(x, y, entries):
    for key, label, space in entries:
        rect(x, y-2.7, 5, 3, PALETTE.get(key, key), MUTED, .12, .3)
        tx(x+7.3, y, label, 2.9, DARK, fit=space-9)
        x += space


def clip(x, y, w, h):
    d.c.saveState()
    p = d.c.beginPath()
    p.rect(x*mm, d.yplot(y+h), w*mm, h*mm)
    d.c.clipPath(p, stroke=0, fill=0)


@cache
def section(shape, plane='YZ', offset=0):
    """Face boundaries, including holes. Chord deflection ≤ 0.001 mm on curved edges."""
    origin = (offset,0,0) if plane=='YZ' else (0,offset,0)
    cut = m.cq.Workplane(plane,origin=origin).newObject([shape]).section().val()
    outlines = []
    for face in cut.Faces():
        wires = []
        for wire in [face.outerWire()] + face.innerWires():
            points = wire.sample(.001)[0]
            wires.append([(v.y if plane=='YZ' else v.x, v.z) for v in points])
        outlines.append(wires)
    if not outlines:
        raise ValueError(('Empty drawing section',plane,offset))
    return outlines


def plot(shape, X, Y, colour, plane='YZ', offset=0, stroke=DARK, width=.14, dash=False):
    for outlines in section(shape,plane,offset):
        p = d.c.beginPath()
        for pts in outlines:
            for i,(xx,yy) in enumerate(pts):
                (p.moveTo if i==0 else p.lineTo)(X(xx)*mm, d.yplot(Y(yy)))
            p.close()
        if colour:d.c.setFillColor(d.color(PALETTE.get(colour,colour)))
        d.c.setStrokeColor(d.color(stroke))
        d.c.setLineWidth(width*mm)
        d.c.setDash([.9*mm,.55*mm] if dash else [])
        d.c.drawPath(p,stroke=1,fill=bool(colour),fillMode=0)
        d.c.setDash([])


def contact(side, X, Y, rows=(0,1), show_jog=False):
    kind = m.E[side]['side']
    for part, solid in m.insulators().items():
        plot(solid,X,Y,part,offset=U)
    shell = m.installed(side)['cassette_'+kind]
    plot(shell,(X if side=='N' else lambda t:X(m.S-t)),Y,BOX,offset=m.MID+U)
    for row in rows:
        zz = lambda z:Y(z+m.Z[row])
        for name, shape in m.front('STD' if side=='N' else 'target').items():
            plot(shape,X,zz,name,width=.105)
        plot(m.bond(kind),X,zz,'bond')
        plot(m.rear_button(),X,zz,'button')
        if show_jog:
            # This slice, offset only along u, is deliberately dashed, keeping
            # the real centre section and the path behind it distinguishable.
            plot(m.conductor(row),X,Y,None,offset=(1-2*row)*m.SHIFT,stroke=PAD,width=.24,dash=True)
        plot(m.conductor(row),X,Y,'conductor')
        for name, shape in zip(('pth','solder'),m.via(False)[1:]):
            plot(shape,lambda q:X(q+m.ROW[row]),Y,name,width=.10)


def overview():
    start(1,'配对剖面与装配基准','A—A  /  取第 2 列，针 02 与 16  /  14∶1')
    legend(14,34,[('board','PCB 切片',34),('socket','刚性嵌件座',39),('nose','柔性前缘',37),
                  (BOX,'边盒绝缘体',39),('sleeve','镀层触头',35),('spring','压簧',26),
                  ('button','可压导电柱',40),('conductor','成形端子',36),
                  ('solder','理想焊料',35),('bond','绝缘灌封',33)])
    Y = lambda z:60+14*(15.90-z)
    xs = lambda v:196-14*v
    xn = lambda v:224+14*v
    for face,X in (('S',xs),('N',xn)):
        contact(face,X,Y,show_jog=True)
        a,b = sorted((X(3.1),X(10.1)))
        dim(a,b,48,59,'7.00')
        line(X(0),53,X(0),Y(6.4),BLUE,.16,[2,.7,.4,.7])
        tx(X(1.20),Y(6.4)+4,face+'  v = 0',2.8,BLUE,BOLD,'mid')
        tx(X(6.6),Y(14.75), 'J3    /    S    靶面' if face=='S' else 'J1    /    N    弹针',
           4,BLUE,align='mid')
        tx(X(6.6),Y(14.17),'32.0 × 7.0 × 8.9',3.1,MUTED,align='mid')
        tx(X(9.05),Y(7.47),'Z 7.00',2.7,BLUE,BOLD,'mid')
        for z in m.Z:
            line(X(-1.5),Y(z),X(8.7),Y(z),MUTED,.12,[3,.8,.5,.8])
        for a,b in ((4.,6.),(6.,8.)):
            lo,hi=sorted((X(a),X(b)))
            dim(lo,hi,228,Y(m.TAIL)-.5 if a==6 else Y(m.B0),'2.00')
        tx(X(6),237,'外排  01–14',2.9,BLUE,align='mid')
        tx(X(8),237,'内排  15–28',2.9,BLUE,align='mid')
    dim(xs(0),xn(0),48,58,'2.00')
    vdim(Y(15.9),Y(7),398,xn(10.10),'8.90')
    vdim(Y(12.50),Y(10.50),xn(9.60),xn(8.68),'2.00')
    vdim(Y(7),Y(5.4),21,xs(12),'1.60')
    vdim(Y(5.4),Y(4.50),xn(9.8),xn(8.26),'0.90')
    for z,n in zip(m.Z,('02','16')):
        tx(xs(9.4),Y(z)+1.1,n,3.4,DARK,BOLD,'mid')
        tx(xn(1.45),Y(z)-10.2,'Z %.2f'%z,2.7,DARK,BOLD,'mid')
    line(14,244,406,244,HAIR,.23)
    for x,title,rows in (
        (14,'A—A    剖切基准',[
          'X = 42.00，Z 自桌面向上，v 自各自壳面向板内增大。',
          '实填为中心剖面。棕色虚线另取 u ±0.45 的平行剖切。',
          '虚线交叉处不接触。相邻端子的实切截面见第 2 张。']),
        (147,'安装顺序    先下板，后入盒',[
          '焊接板座，检查引脚与焊料，固定底板和隔柱。',
          '边盒从壳外平推到法兰止口，压紧背部导电柱。',
          '固化周边固定层后，检查定位及每针四线电阻。']),
        (280,'方向    主体同向放置',[
          'N / E 为弹针，S / W 为靶面。两侧按同号直配。',
          'STEP 采用 X、−Y、Z。S 邻板相对 N 向后移 108。',
          '图中仅保留板边切片。导向、磁件与止挡在剖面外。'])):
        tx(x,251,title,3.53,BLUE)
        notes(x,258,125,rows,6.3,3.02)
    end(1)


def details():
    start(2,'导电路径与防短截面','B  /  C  /  D 均由实体切取  •  局部尺寸单位 mm')
    tx(14,34,'B    02 号弹针，沿中心线剖开    /    44∶1',3.7,BLUE)
    tx(406,34,'针头经肩部两侧滑触带连接套筒。压簧只用于提供轴向力。',3.15,MUTED,align='right')
    X = lambda v:142+44*v
    Y = lambda z:86-44*(z-m.Z[0])
    J = lambda z:Y(z+m.Z[0])
    clip(14,49,392,74)
    contact('S',lambda v:X(-m.SEAM-v),Y,(0,))
    contact('N',X,Y,(0,))
    line(14,J(0),406,J(0),MUTED,.13,[4,1,.6,1])
    d.c.restoreState()
    f = m.SEAT+m.stroke('STD')
    face = -m.SEAM+m.E['target_projection']
    dim(X(face),X(m.SLEEVE_FRONT),44,J(.26),'0.88')
    dim(X(f+m.PISTON_LEN),X(m.BACK),44,J(.392),'2.30')
    dim(X(m.REAR),X(m.PAD_FACE),44,J(.54),'1.60')
    tx(X(1.38),J(.03),'14  有效圈    /    线径 0.075    /    中径 0.62',3.04,BLUE,align='mid')
    for v,label in ((-2.38,'靶面'),(-1.26,'Ø0.50'),(-.10,'针杆'),(3.8,'压缩导电柱'),(5.41,'端子')):
        tx(X(v),J(-.116),label,3,INK,align='mid')
    vdim(J(.41),J(-.41),X(2.46),X(2.28),'0.82')
    line(X(f+.18),J(.68),X(f+.18),J(-.72),BLUE,.2,[2,.75])
    tx(X(f+.18),J(.75),'C',3.3,BLUE,BOLD,'mid')
    tx(X(f+.18),J(-.795),'C',3.3,BLUE,BOLD,'mid')
    for v,label in ((-.8,'套筒前端  −0.80'),(.46,'压簧座  +0.46'),(2.76,'底肩  +2.76'),
                    (3.80,'刚性面  +3.80'),(4.60,'压接盘  +4.60')):
        line(X(v),J(-.64),X(v),126,BLUE,.13)
        tx(X(v),131,label,2.93,BLUE,align='mid')
    panel(14,139,95,'C    双侧滑触带    /    60∶1')
    panel(117,139,150,'D    两列端子横剖    /    24∶1')
    panel(275,139,131,'E    孔壁与焊脚    /    34∶1')
    tx(14,153,'v = 0.28，沿针杆轴向看',3,MUTED)
    tx(117,153,'v = 6.00，上排竖脚与下排横脚最近处',3,MUTED)
    tx(275,153,'02 号圆焊盘，剖过外排孔轴线',3,MUTED)
    cx = lambda u:61.5+60*u
    cz = lambda z:196-60*z
    for name in ('sleeve','piston'):
        plot(m.front('STD')[name],cx,cz,name,'XZ',f+.18)
    for sign in (-1,1):
        dot(cx(sign*.41),cz(0),1.15,BLUE,WHITE,.18)
    line(cx(-.65),196,cx(.65),196,MUTED,.12,[2,.7])
    dim(cx(-.515),cx(.515),233,196,'1.03')
    notes(14,242,95,[
        '蓝点为两侧滑接区，触带外径 Ø0.82。',
        '肩径 Ø0.74，触带长 0.18、高 0.20。',
        '导孔 Ø0.56，孔口单边最小间隙 0.020。',
        '自由外径 Ø0.84，配合孔与触带各 ±0.005。',
        '单边预压 0.005…0.015。开槽及磨耗待验证。'],6.2,2.96)
    dx = lambda u:167+24*u
    dz = lambda z:206-24*(z-10.5)
    clip(117,155,150,110.4)
    for col in (0,2):
        for row,colour in ((0,COPPER),(1,GOLD)):
            plot(m.conductor(row),lambda u:dx(u+col),dz,colour,'XZ',m.ROW[0])
        line(dx(col),156,dx(col),265,BLUE,.12,[3,1,.4,.8])
    d.c.restoreState()
    dim(dx(-.225),dx(.225),194,dz(10.74),'0.45')
    dim(dx(.675),dx(1.325),194,dz(10.74),'0.65')
    dim(dx(.45),dx(2.45),176,162,'2.00')
    line(120,dz(9.1),261,dz(9.1),MUTED,.14,[1,.7])
    tx(118,237,'Z 9.10',2.8,BLUE,BOLD)
    tx(118,263.6,'Z 8.10',2.8,BLUE,BOLD)
    tx(118,207.1,'下排  −0.45',3.0,DARK)
    tx(118,181.2,'上排  +0.45',3.0,DARK)
    tx(117,270,'同列 / 邻列最小绝缘余量 0.34 / 0.54，端子在 Z 8.10 回到孔轴线。',3,BLUE,fit=150)
    ex = lambda v:340.5+34*v
    ez = lambda z:166+34*(m.B1-z)
    clip(275,163,131,92)
    plot(m.insulators()['board'],lambda v:ex(v-m.ROW[0]),ez,'board',offset=U)
    for name,shape in zip(('pth','solder'),m.via(False)[1:]):
        plot(shape,ex,ez,name)
    plot(m.conductor(0),lambda v:ex(v-m.ROW[0]),ez,'conductor')
    d.c.restoreState()
    dim(ex(-.675),ex(.675),162,ez(7),'1.35')
    dim(ex(-.4),ex(.4),183,ez(7),'0.80')
    vdim(ez(7),ez(5.4),393,ex(1.2),'1.60')
    vdim(ez(5.4),ez(4.5),393,ex(.33),'0.90')
    tx(279,196,'FR-4',3.4,DARK,BOLD)
    tx(279,207,'孔铜 0.025',3.0,DARK)
    tx(279,214,'面铜 0.035',3.0,DARK)
    tx(275,262,'方脚 0.45；针 01 用方焊盘，其余圆焊盘。',3.02,DARK)
    tx(275,269,'镀后孔 Ø0.80，余量按孔径和方脚对角线最坏值计算。',3,BLUE,fit=131)
    end(2)


def pinmap(report):
    start(3,'阵列、方向与接线','N 边沿全局 +X 展开  /  5∶1  /  非外侧镜像视图')
    E=m.E
    X=lambda u:210+5*u
    Y=lambda z:72-5*(z-E['N']['center'][2])
    rect(44,44,332,56,BOX,INK,.25,14)
    rect(51,50,318,44,SOFT,HAIR,.16,10)
    rect(133,61.85,154,20.3,WHITE,MUTED,.2,4.15)
    for x,zoff,dia in E['guides']:
        dot(X(x),Y(11.5+zoff),2.5*dia,GASKET,BLUE)
        tx(X(x),Y(11.5+zoff)+1,f'{dia:.1f}',2.9,BLUE,BOLD,'mid')
    for u in (-E['magnet_offset'],E['magnet_offset']):
        dot(X(u),72,2.5*E['stop_d'],SEAT,BLUE)
        dot(X(u),72,2.5*E['magnet_d'],CORE,BLUE,.12)
        tx(X(u),72.3,'N',6,BLUE,BOLD,'mid')
        tx(X(u),79,'磁极提案',2.8,BLUE,align='mid')
    for n,u,z in m.interface_points('N'):
        colour={'GND':BLUE,'STD':GOLD,'DET':RED}[m.group(n)]
        dot(X(u),Y(z),2.5*E['barrel_d'],BOX,DARK,.14)
        dot(X(u),Y(z),2.5*E['tip_d'],colour,INK,.1)
        tx(X(u),58.5 if n<=14 else 88.5,'%02d'%n,2.8,DARK,BOLD,'mid')
    dim(44,376,37,43,'66.40')
    vdim(44,100,389,377,'11.20')
    for a,b in ((46,54.5),(60,84.5),(90,98)):
        line(X(U),a,X(U),b,BLUE,.18,[1.5,.55,.4,.55])
    for yy in (43,103):tx(X(U),yy,'A',3.3,BLUE,BOLD,'mid')
    dim(X(-25.5),X(25.5),109,90,'51.00')
    tx(14,118,'定位与限位',3.4,BLUE)
    tx(40,118,'N / S 导向中心 u = −17.60、+17.60，Z = 12.15、10.85。E / W 两个 Z 互换。孔径比柱径大 0.34。限位台 Ø6.80，磁件 Ø6.00 × 2.50。',3.13,DARK,fit=365)
    tx(14,125,'极性提案',3.4,BLUE)
    tx(40,125,'N / E 两磁件均为北极向外，S / W 两磁件均为南极向外。同向同号相接，错向仍可能受吸力。防错靠导向柱，样件须验证斜推和误吸。',3.13,DARK,fit=365)
    names=m.electrical_names
    for row,(x,title) in enumerate(((14,'上排    Z 12.50    /    外排孔 v = 6.00'),
                                    (216,'下排    Z 10.50    /    内排孔 v = 8.00'))):
        panel(x,133,190,title)
        data=[]
        for n,u,z in m.interface_points('N'):
            if (n-1)//14!=row:continue
            g=m.group(n)
            a,b=[names(k)[n-1].removeprefix(k+'_') for k in 'NS']
            assert names('E')[n-1].removeprefix('E_')==a
            assert names('W')[n-1].removeprefix('W_')==b
            data.append([f'{n:02d}',f'{u:+.0f}',a,b,g,'%.2f'%report['budgets']['front']['groups'][g]['open_projection_mm']])
        table(x,143,[16,20,47,47,24,36],
              ['针号','u','N / E 弹针','S / W 靶面','类别','弹针自由凸伸'],data,7.55)
    tx(14,264,'N 和 S 沿全局 +X 递增，E 和 W 沿全局 +Y 递增。针 01…14 与 15…28 同一列相差 14。靶面统一凸伸 0.32。',3.05,BLUE)
    tx(14,271,'四个接口 J1…J4 按 N、E、S、W 排列。TX 与 RX、DET_S 与 DET_RET 在对端交换角色，P / N 极性保持。逐针全局坐标和具体网络见 contacts.csv。',3.05,DARK,fit=392)
    end(3)


def window(values, p=2):
    return ' / '.join(f'{v:.{p}f}' for v in values)


def budget(report):
    start(4,'公差、保持力与验证要求','最坏值线性叠加  /  除已锁定外形外均为待验证的设计分配')
    b=report['budgets']
    f,r=b['front'],b['rear']
    p=b['positive_margins_mm']
    panel(14,32,190,'01    端面弹针    /    最小、标称、最大')
    panel(216,32,190,'02    背部导电柱    /    每块板座独立承力')
    table(14,42,[24,19,66,81],['类型','数量','压缩量  mm','轴向力  N / 针'],
          [[key,g['count'],window(g['stroke_mm']),window(g['force_N'],3)]
           for key,g in f['groups'].items()],8.3)
    table(216,42,[57,75,58],['校核对象','设计值','限制因素'],[
        ['自由长 / 装配长',window((r['button_free_length_mm'],r['button_installed_length_mm'])),'压缩柱，端部固定'],
        ['压缩量  mm',window(r['stroke_mm']),'绝对偏差 ±0.26'],
        ['压缩率  %',window([100*v for v in r['squeeze_fraction']],1),'需测压缩永久变形']],8.3)
    notes(14,83,190,[
        '工作压缩 = 自由凸伸 + 靶面 0.32 − 拼缝 2.00。偏差 = ±(0.30 + 2 × 0.05)。',
        '止挡 1.50 + 0.50 = 2.00。包络含拼缝误差，止挡接触后不得再强行合拢。',
        '弹簧 G 假设 74 000 MPa，线径 d = 0.075，中径 D = 0.62，有效圈 n = 14。',
        f'k = Gd⁴ / (8D³n) = {f["spring_k_N_mm"]:.4f} N/mm，允许 ±15%。自由长 3.59，预压 0.55 ±0.05。',
        '推力上下界 = k 极值 ×（预压极值 + 行程极值） ±0.012 N，末项为摩擦假设。',
        f'28 针合力 {window(f["total_force_N"],3)} N，两个外侧磁吸点合计须覆盖上界。',
        f'全行程 1.40 时距并圈 {p["solid_height_margin_at_full_travel"]:.3f}，名义 Wahl 剪应力 {f["nominal_full_travel_Wahl_shear_MPa"]:.0f} MPa，需核材料疲劳。',
        '先后接触余量 = 两组凸伸差 − 4 × 0.05。地先接 −0.04，检测后接 −0.06。'
    ],6.92,3.16)
    notes(216,83,190,[
        '背柱根部固着于 Ø1.30 转接盘。自由前端 v = 2.62，边盒端面 v = 3.00。',
        '轴向位置误差 = 板定位 0.15 + 盘位 0.03 + 端面 0.05 = 0.23，另加柱长 0.03。',
        '原硬前缘仅有 0.10 间距，极限侵入 0.13。硬座后移到 v = 3.80，前部改软。',
        f'硬座最小距离 {p["hard_back_to_pod"]:.2f}。软前缘伸出误差 ±0.03，最坏压缩 {r["gasket_max_interference_mm"]:.2f} / 0.83 = {100*r["gasket_max_strain"]:.1f}%。',
        '背柱目标刚度 0.14…0.22 N/mm，单针反力范围 0.0168…0.1408 N。',
        f'上限 = 28 × 0.64 × 0.22 + 柔性前缘 1.00 = {r["max_reaction_at_board_and_cassette_N"]:.2f} N / 边，需实测软层力曲线。',
        '反力分别传入端子焊脚、板与隔柱，以及边盒灌封、法兰固定层和壳体。',
        f'背柱反力在本机闭合。软前缘按约 {r["gasket_projected_area_upper_bound_mm2"]:.0f} mm² 满面受压筛查，平均压力须 ≤{r["gasket_pressure_screen_kPa"]:.2f} kPa。'
    ],6.92,3.16)
    d.ribbon(14,139,190,'两对磁件合计保持力应达到 %.2f N'%f['minimum_two_pair_magnet_force_N'],
             '按 1.5 × 5.319 N，取磁面距 2.84 = 2.30 + 2 × (0.22 + 0.05)。吸力待实测。')
    d.ribbon(216,139,190,'单边盒未拼接时固定层拉脱试验至少 %.4f N'%r['minimum_unmated_retention_N'],
             '拼接拉脱按 2 ×（4.9424 N + 最小磁距实测峰值吸力）验证，另测斜拉与剥离。')
    panel(14,159,190,'03    绝缘与装配余量    /    几何筛查')
    panel(216,159,190,'04    放行前的样件试验    /    尚未执行')
    table(14,170,[43,107,40],['检查项','计算依据或上界条件','最小余量  mm'],[
        ['触点捕获','(1.53 − 0.51) / 2 − 导向 0.17 − 2 × 0.10',f'{p["face_capture_radial"]:.3f}'],
        ['相邻靶面','2.00 − 1.57 − 2 × 0.10',f'{p["target_gap"]:.3f}'],
        ['同列 / 邻列端子','0.45 / 0.65，各扣 2 × 0.05 位置与 0.01 宽差','0.34 / 0.54'],
        ['方脚入孔','0.78 / 2 − 0.46 / √2 − 同轴误差 0.04',f'{p["tail_fit_radial"]:.4f}'],
        ['背柱径向','等体积近似最大 Ø1.114，孔 Ø1.28，再扣偏移 0.04',f'{p["rear_bore_radial"]:.4f}'],
        ['背柱邻针','列距 2.00 − 面内错位 0.472 − 两端最大半径和',f'{p["rear_wrong_pin_gap"]:.3f}'],
        ['空壳落板','2.62 − 壁厚 2.20 − 壁 / 板各 0.15 − 2 × 0.03',f'{p["board_lowering_to_inner_wall"]:.3f}']
    ],8.2)
    notes(14,242,190,[
        '背柱面内错位 = √(0.25² + 0.15²) + 0.10 + 0.04 + 0.04 = 0.472。',
        f'最坏两圆重合面积 {r["barrel_button_min_geometric_overlap_mm2"]:.3f} mm²，仅表示几何重叠。实际接触斑和接触电阻需另测。',
        '导电柱采用轴向可压细丝束候选。剖面表示等效包络，须限制横向鼓胀与散丝。',
        '全行程检测针尖剩余凸出仅 0.030，端子入孔和空壳落板也须实测。'
    ],7.2,3.05)
    tests=[
        ('A    配合与力值','按最小 / 最大拼缝、导向游隙、偏角测各针力程，复测热老化后的保持力。',
         '磁距 2.44 名义、2.84 上界。测插拔、剥离、板座焊脚应变和背柱复位。'),
        ('B    连续性与耐流','逐针四线法测全链路，扫偏置、振动和循环寿命，监测瞬断及邻针绝缘。',
         '按实际载流路径验证 MAIN 并针分流、AUX、全部回流及单针失效温升。'),
        ('C    千兆链路','制备两块同叠层测试板。TDR 定位不连续，去嵌后测差分回损、插损、串扰。',
         '在四对并行、满载供电、不同拼接方向和寿命状态下跑长时流量并统计 CRC。'),
        ('D    物料与工艺','确认弹簧材料、滑触压力和镀层，验证弯曲内半径 0.20 及灌封同心度。',
         '样件切片复核焊料润湿和孔铜，检查柔性前缘蠕变、固定层剪切及磁极。')]
    for i,(label,t1,t2) in enumerate(tests):
        y=170+22.2*i
        tx(216,y+3,label,3.38,BLUE)
        notes(216,y+9.5,190,[t1,t2],6.2,3.06)
    tx(216,266,'试制候选，无现成料号。耐流、保持力、寿命及 1000BASE-T 通道均未验证。',3.2,RED,fit=190)
    end(4)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out',type=Path,default=m.HERE/'output/e28')
    out=parser.parse_args().out
    report=json.loads((out/'verification.json').read_text())
    assert report['step']['valid_readback'] and report['checked_board_pads']==112
    assert m.rounded(m.budgets())==report['budgets']
    d.c=canvas.Canvas(str(out/'G1-E28.pdf'),pagesize=(420*mm,297*mm),
                      pageCompression=1,invariant=1)
    d.c.setTitle('G1 / E28  —  接触组件与公差校核')
    d.c.setAuthor('G1 / Mechanical')
    overview()
    details()
    pinmap(report)
    budget(report)
    d.c.save()
    print('Wrote 4 A3 E28 review sheets')


if __name__=='__main__':
    main()

