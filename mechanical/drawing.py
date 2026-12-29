#!/usr/bin/env python3
"""A3 dimension drawings for G1. All plotted units are millimetres.
Use the supplied STEP assemblies for geometry. These are layout and fit studies.
"""
from pathlib import Path
import argparse
import json
import math
import os
import csv
from reportlab.pdfgen import canvas
from reportlab.lib.units import mm
from reportlab.lib.colors import HexColor
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfbase.cidfonts import UnicodeCIDFont

HERE=Path(__file__).resolve().parent
OUT=HERE/"output"
D=json.loads((HERE/"interface.json").read_text())
G,H,P,J,E,C,I=[D[k] for k in ("grid","housing","pcbs","slots","edge","core","io")]
BB=I["breadboard"]
W=G["body"];HGT=G["height"];Pitch=G["pitch"];MID=W/2
Rev=D["revision"]
SHEET=(420,297)
INK="#1d3238";DARK="#344f56";MUTED="#566b70";HAIR="#bdcbcc"
BLUE="#066b74";RED="#a23e18";BLUE2="#d8eeee";TEAL="#197f80"
AMBER="#dda052";BEIGE="#f9ebd9";FOG="#eff4f4";SOFT="#f7f9f9"
GRAY="#d5dedf";WHITE="#ffffff"
CN="CN"
f0=Path(os.environ.get("G1_CJK_FONT","/System/Library/Fonts/Supplemental/Arial Unicode.ttf"))
if f0.is_file():pdfmetrics.registerFont(TTFont(CN,str(f0)))
else:CN="STSong-Light";pdfmetrics.registerFont(UnicodeCIDFont(CN))
ROM="Helvetica";BOLD="Helvetica-Bold";MONO="Courier"
def color(h):return HexColor(h)
def yplot(y):return (SHEET[1]-y)*mm
def line(x0,y0,x1,y1,stroke=INK,w=.22,dashes=None):
    c.setLineWidth(w*mm);c.setStrokeColor(color(stroke))
    c.setDash([a*mm for a in dashes] if dashes else [])
    c.line(x0*mm,yplot(y0),x1*mm,yplot(y1));c.setDash([])
def rect(x,y,width,height,fill=None,stroke=INK,w=.20,r=0):
    c.setLineWidth(w*mm)
    if fill:c.setFillColor(color(fill))
    if stroke:c.setStrokeColor(color(stroke))
    c.roundRect(x*mm,yplot(y+height),width*mm,height*mm,r*mm,
                stroke=int(bool(stroke)),fill=int(bool(fill)))
def poly(pts,fill,stroke=None,w=.2):
    c.setLineWidth(w*mm)
    if fill:c.setFillColor(color(fill))
    if stroke:c.setStrokeColor(color(stroke))
    path=c.beginPath()
    for n,(x,y) in enumerate(pts):
        if n:path.lineTo(x*mm,yplot(y))
        else:path.moveTo(x*mm,yplot(y))
    path.close();c.drawPath(path,stroke=int(bool(stroke)),fill=int(bool(fill)))
def dot(x,y,r,fill=None,stroke=INK,w=.2):
    if fill:c.setFillColor(color(fill))
    if stroke:c.setStrokeColor(color(stroke))
    c.setLineWidth(w*mm)
    c.circle(x*mm,yplot(y),r*mm,stroke=int(bool(stroke)),fill=int(bool(fill)))
def register(x,y,r=1.5):
    line(x-r,y,x+r,y,BLUE,.12);line(x,y-r,x,y+r,BLUE,.12)
def width(s,size,font):return pdfmetrics.stringWidth(str(s),font,size*mm)/mm
def tx(x,y,s,size=3,ink=INK,font=CN,align="left",angle=0,fit=None):
    s=str(s)
    if fit is not None and width(s,size,font)>fit:
        size=size*fit/width(s,size,font)
    c.saveState();c.translate(x*mm,yplot(y));c.rotate(angle);c.setFillColor(color(ink))
    c.setFont(font,size*mm)
    {"left":c.drawString,"right":c.drawRightString,"mid":c.drawCentredString}[align](0,0,s)
    c.restoreState()
def link(x,y,label,href):
    tx(x,y,label,3,BLUE,BOLD)
    w=width(label,3,BOLD)
    line(x,y+.85,x+w,y+.85,BLUE,.15)
    c.linkURL(href,(x*mm,yplot(y+1.2),(x+w)*mm,yplot(y-4)),relative=0,thickness=0)
def dim(x1,x2,y,obs,label,paint=BLUE):
    s=1 if obs>y else -1
    for a in (x1,x2):line(a,obs,a,y-1.9*s,paint,.15)
    line(x1,y,x2,y,paint,.18)
    for x,d in [(x1,1),(x2,-1)]:
        poly([(x,y),(x+2.45*d,y-.42),(x+2.45*d,y+.42)],paint)
    tx((x1+x2)/2,y-1.45,label,2.83,paint,BOLD,"mid")
def vdim(y1,y2,x,obs,label,paint=BLUE):
    s=1 if obs>x else -1
    for a in (y1,y2):line(obs,a,x-1.9*s,a,paint,.15)
    line(x,y1,x,y2,paint,.18)
    for y,d in [(y1,1),(y2,-1)]:
        poly([(x,y),(x-.42,y+2.45*d),(x+.42,y+2.45*d)],paint)
    tx(x-1.5,(y1+y2)/2,label,2.83,paint,BOLD,"mid",90)
def pin(x,y,label):
    dot(x,y,2.7,BLUE,None);tx(x,y+1.04,label,2.77,WHITE,BOLD,"mid")
def panel(x,y,w,subtitle):
    line(x,y,x+w,y,INK,.32)
    tx(x,y+6,subtitle,3.4,BLUE,CN,fit=w)
def notes(x,y,w,entries,lead=6.4,sz=3.02):
    for i,t in enumerate(entries):
        tx(x,y+lead*i,t,sz,INK,fit=w)
def table(x,y,widths,labels,entries,h=8.1):
    total=sum(widths)
    rect(x,y,total,h,BLUE2,None)
    for i,row in enumerate([labels]+entries):
        if i and i%2==0:rect(x,y+i*h,total,h,SOFT,None)
        pos=x
        for j,(t,space) in enumerate(zip(row,widths)):
            tx(pos+2,y+(i+.65)*h,t,2.92,BLUE if not i else INK,CN,fit=space-3.6)
            pos+=space
        line(x,y+(i+1)*h,x+total,y+(i+1)*h,HAIR,.13)
def ribbon(x,y,w,heading,message):
    rect(x,y,w,13,BEIGE,None,.1,1.2)
    tx(x+3,y+5.4,heading,3.18,RED)
    tx(x+3,y+10,message,2.77,INK,fit=w-6)
def header(num,title,sub):
    c.setLineCap(1);c.setLineJoin(1)
    c.bookmarkPage("p"+str(num));c.addOutlineEntry(title,"p"+str(num))
    tx(16,12.6,"G1",5.1,INK,BOLD)
    tx(26,12.2,"MODULAR  BENCH     /     MECHANICAL  STUDY",2.70,MUTED,BOLD)
    tx(404,12.2,"G1  -  M0%d       /       A3     +     mm"%num,2.77,BLUE,BOLD,"right")
    line(16,16.6,404,16.6,INK,.49)
    tx(16,27.5,title,6.30,INK)
    tx(404,26.5,sub,3.05,MUTED,CN,"right",fit=229)
    line(16,32.5,404,32.5,HAIR,.17)
def end(num):
    line(16,279,404,279,INK,.42)
    tx(16,286.1,"G1-01     /     FIT  STUDY",2.73,BLUE,BOLD)
    tx(68,286.1,"试装评审图    ·    名义尺寸    ·    禁止带电拼拆    ·    量产前须经实物验证",2.97,MUTED)
    tx(376,286.1,"mechanical / interface.json",2.57,MUTED,MONO,"right")
    tx(404,286.1,f"{num:02d}   /   05",2.84,INK,BOLD,"right")
    c.showPage()
def head(x,y):
    dot(x,y,2.7,GRAY,DARK,.18);dot(x,y,.86,DARK,None)
def top(x,y,kind):
    rect(x,y,W,W,SOFT,DARK,.36,G["outer_corner_r"])
    for u,v in P["mounts"]:head(x+u,y+v)
    for u,v,side in [(x+53,y+4.7,"N"),(x+102,y+54,"E"),(x+53,y+103,"S"),(x+4,y+54,"W")]:
        tx(u,v,side,2.27,MUTED,BOLD,"mid")
    tx(x+15.35,y+95.1,"G1    /    "+("CORE" if kind=="CORE" else "I/O"),3.06,INK,BOLD)
    tx(x+90,y+95.1,"01" if kind=="CORE" else "02",3.06,INK,BOLD,"right")
    if kind=="CORE":
        usb=C["usb"]
        for field,mark in [("host","HOST"),("power","PD IN")]:
            u,v=usb[field];w,h=usb["aperture"]
            rect(x+u-w/2,y+v-h/2,w,h,GRAY,DARK,.2,h*.49)
            w,h,_=usb["body"];rect(x+u-w/2,y+v-h/2,w,h,DARK,INK,.15,h*.49)
            line(x+u-3.3,y+v,x+u+3.3,y+v,WHITE,.4)
            tx(x+u,y+v+8.0,mark,2.28,DARK,BOLD,"mid")
        u,v=C["stop"]["center"]
        dot(x+u,y+v,C["stop"]["aperture_d"]/2,None,DARK,.15)
        dot(x+u,y+v,C["stop"]["cap_d"]/2,"#ec7947",RED,.14)
        rect(x+u-1.75,y+v-1.75,3.5,3.5,WHITE,None)
        tx(x+u,y+v+11,"STOP",2.32,RED,BOLD,"mid")
        dot(x+53,y+57,11,None,HAIR,.23)
        rect(x+49,y+53,8,8,None,BLUE,.26,1.7)
        for a in ("N","S","W","E"):
            u,v=C["status"][a];dot(x+u,y+v,1.27,BLUE2,BLUE,.19)
        for a in (51.65,54.35):
            for b in (55.65,58.35):dot(x+a,y+b,.59,BLUE,None)
        line(x+15,y+82,x+91,y+82,HAIR,.18)
    else:
        u,v=I["header"]["center"]
        w,h=I["header"]["aperture"]
        rect(x+u-w/2,y+v-h/2,w,h,GRAY,INK,.18,.63)
        for i in range(10):
            px=x+u+(i-4.5)*2.54
            rect(px-.65,y+v-.65,1.3,1.3,DARK,None)
        tx(x+u,y+v+7.9,"G   D0  D1  D2  D3  D4  D5  D6  D7   G",1.47,INK,BOLD,"mid",fit=29)
        b=I["guide_leds"]
        for j in range(30):
            for yy in b["rows_y"]:dot(x+b["first_x"]+b["pitch"]*j,y+yy,.68,AMBER,RED,.09)
        u,v=BB["center"];w,h,_=BB["size"]
        rect(x+u-w/2,y+v-h/2,w,h,WHITE,MUTED,.16,1.4)
        rect(x+u-38,y+v-1.1,76,2.2,FOG,HAIR,.13,.48)
        for s in (-1,1):
            for i in range(30):
                for j in range(5):
                    rect(x+u+(i-14.5)*2.54-.41,y+v+s*(j+1.5)*2.54-.41,.82,.82,MUTED,None)
            for j in range(2):
                for b in range(5):
                    for k in range(5):
                        dot(x+u+(b*6+k-14)*2.54,y+v+s*(8+j)*2.54,.39,MUTED,None)
            line(x+16,y+v+s*25.2,x+90,y+v+s*25.2,RED,.20)
            line(x+16,y+v+s*18.8,x+90,y+v+s*18.8,BLUE,.2)
def front(x,y):
    h=HGT-H["foot"];w=W
    rect(x,y,w,h,FOG,DARK,.25,.6)
    for yy in (2.,2.6):line(x,y+yy,x+w,y+yy,DARK,.2)
    for px in (9.5,96.5):rect(x+px-5.5,y+h,11,H["foot"],DARK,None)
    z=y+HGT-E["S"]["center"][2]
    rect(x+MID-33.2,z-5.6,66.4,11.2,GRAY,DARK,.19,2.8)
    for dx,dz,r in E["guides"]:dot(x+MID+dx,z-dz,(r+.34)/2,INK,None)
    for i in range(14):
        for dy in (-1,1):dot(x+40+i*2,z+dy,.73,AMBER,RED,.1)
def overview():
    header(1,"整机外形与桌面网格","俯视、前视  1 : 1    /    壳体左后角为 XY 原点，桌面为 Z0。方向字母仅用于识图。")
    x=33;y=63
    top(x,y,"CORE");top(x+Pitch,y,"IO")
    dim(x,x+W,y-9,y,"106.00")
    dim(x,x+Pitch,y-18,y,"108.00   PITCH")
    vdim(y,y+W,x-9,x,"106.00")
    for idx,xx in enumerate((x,x+Pitch)):
        tx(xx+53,y+114,"CORE     /     JR28" if idx==0 else "IO-8     /     F24",2.97,BLUE,BOLD,"mid")
        front(xx,195)
    dim(x,x+W+Pitch,238,195+HGT,"214.00   BODY")
    vdim(195,195+HGT,x-9,x,"32.50")
    panel(16,250,235,"A    /    测量基准")
    notes(16,263,235,["X 向右，Y 向前，Z 向上。STEP、STL 采用右手坐标 (X, −Y, Z)，所有厚度沿 Z。",
            "尺寸跨壳体外表面。定位销、边盒法兰与插线另计。图中顶部按 1U 面板对齐绘制。"],6.45)
    panel(268,44,136,"B    /    包络与加工基准")
    table(268,56,[54,82],["项目","标称尺寸或要求"],[
        ("1U 壳体","106 × 106 × 32.5，外角 R8.5"),
        ("网格节距 / 壳间隙","108 × 108  /  2.00"),
        ("单体含边口最大包络","109.65 × 109.65 × 32.50"),
        ("2 × 2 壳体占地","214 × 214，外围边口另计"),
        ("底壳 / 盖板","铝合金，壁 2.2，底 2.0，盖 2.0"),
        ("表面处理","细喷砂阳极氧化，石墨灰壳与银色盖"),
        ("脚垫 / 周边垫","四处 Ø11 × 0.8  /  名义压后 0.6"),
        ("拆装工具","1.5 内六角。留 Ø8 直入空间")],8.25)
    panel(268,143,136,"C    /    顶部接线与操作")
    table(268,155,[39,41,56],["位置","中心 X, Y","开口"],[
        ("HOST","24, 21","11.2 × 5.8"),
        ("PD IN","52, 21","11.2 × 5.8"),
        ("STOP","81, 21","Ø14.2，帽 Ø13"),
        ("J10","53, 10.5","27.8 × 5.2，入口倒角"),
        ("BB400","53, 57","84.8 × 55.1，底托一体"),
        ("列指示灯","X16.17 起","两排 30，节距 2.54")],8.27)
    ribbon(268,223,136,"同向平移装配","相邻壳缝取 2.00，装配公差按 1.70–2.30 筛查。只允许同向摆放。")
    tx(268,249,"打印比例校验",3.25,BLUE)
    line(268,260,368,260,INK,.36)
    for n in range(11):line(268+n*10,260,268+n*10,260-(4 if not n%5 else 2),INK,.25)
    tx(268,266,"0",2.8,INK,ROM);tx(368,266,"100 mm",2.8,INK,ROM,"right")
    end(1)
def board_page():
    header(2,"板卡、固定点与净空","基板俯视及叠层示意  1.5 : 1    /    所有焊盘编号均从上方读取，背面安装沿用相同的 XY 孔阵。")
    x=26;y=54;s=1.5
    def X(a):return x+a*s
    def Y(a):return y+a*s
    rect(x,y,W*s,W*s,None,HAIR,.2,G["outer_corner_r"]*s)
    x0,y0=P["xy"];w,d=P["size"]
    dim(X(x0),X(x0+w),y-9,Y(y0),"98.00")
    vdim(Y(y0),Y(y0+d),x-6,X(x0),"98.00")
    rect(X(x0),Y(y0),w*s,d*s,SOFT,INK,.36,P["corner_r"]*s)
    for k,(u,v) in enumerate(P["mounts"]):
        dot(X(u),Y(v),4*s,BEIGE,RED,.16)
        dot(X(u),Y(v),P["hole_d"]*s/2,WHITE,INK,.22)
        register(X(u),Y(v),2.8*s)
        tx(X(u+(5 if u<53 else -5)),Y(v)+1,"H"+str(k+1),2.67,RED,BOLD,"left" if u<53 else "right")
    vdim(Y(9.5),Y(96.5),x+W*s+6.5,X(96.5),"87.00")
    dim(X(9.5),X(96.5),Y(W)+8,Y(96.5),"87.00")
    for direction in "NESW":
        xlo,xhi=E["keepout_tangent"]
        transverse=direction in "NS"
        side0=4 if direction in "NW" else 94
        xx,yy,ww,dd=(xlo,side0,xhi-xlo,8) if transverse else (side0,xlo,8,xhi-xlo)
        rect(X(xx),Y(yy),ww*s,dd*s,GRAY,DARK,.16,.8)
        for row in ("pad1","pad15"):
            px,py=E[direction][row]
            for i in range(E["columns"]):
                u,v=(px+2*i,py) if transverse else (px,py+2*i)
                if i==0 and row=="pad1":rect(X(u)-1,Y(v)-1,2,2,RED,None)
                else:dot(X(u),Y(v),1.,BLUE,None)
                dot(X(u),Y(v),.50,WHITE,None)
        if transverse:
            tx(X(53),Y(11 if direction=="N" else 96),"E28  /  "+direction,2.24,DARK,BOLD,"mid")
        else:tx(X(11 if direction=="W" else 96)+.8,Y(53),"E28  /  "+direction,2.24,DARK,BOLD,"mid",90)
    for key in ("F24","JR28"):
        cfg=J[key];u,v=cfg["center"];w,d=cfg["keepout"]
        rect(X(u-w/2),Y(v-d/2),w*s,d*s,BLUE2,BLUE,.18,.6)
        for i in range(cfg["nx"]):
            for r in (0,1):
                a,b=cfg["pin1"]
                dot(X(a+2*i),Y(b+2*r),1.,RED if i==r==0 else BLUE,None)
                dot(X(a+2*i),Y(b+2*r),.50,WHITE,None)
        tx(X(53),Y(26 if key=="F24" else 81),key+"   /   "+cfg["variant"],2.71,BLUE,BOLD,"mid")
    tx(X(53),Y(49),"G1   /   BASE",4.1,INK,BOLD,"mid")
    tx(X(53),Y(55),"98 x 98    /    R4.5    /    t1.6",3.2,MUTED,ROM,"mid")
    tx(X(53),Y(62),"红色首脚     ·     淡橙区域禁布器件",3.0,MUTED,CN,"mid")
    panel(16,233,176,"A    /    安装孔及两套装配")
    notes(16,247,176,["板左后角 (4, 4)，两层同轮廓。4 × Ø2.90 非金属化孔，器件避让 R4。",
        "H1–H4 位于 (9.5 或 96.5, 9.5 或 96.5)，基板下表面距壳内底 2.60。",
        "底板同时保留 F24、JR28 焊盘，装机只焊一套成对插座。两板孔心重合。",
        "E28、F24、JR28 钻孔 0.80，焊盘 Ø1.35，参考方针宽 0.45。"],6.0)
    panel(211,44,193,"B    /    过固定柱剖面示意    ·    五金与板厚按名义值")
    a=227;z0=124
    Z=lambda h:z0-s*h
    rect(a,Z(29.9),106*s,29.1*s,GRAY,DARK,.22)
    rect(a+2.2*s,Z(29.9)-.3,101.6*s,27.1*s+.3,WHITE,None)
    for h,h2 in ((5.4,7.),(19.,20.6)):
        rect(a+4*s,Z(h2),98*s,(h2-h)*s,TEAL,INK,.16)
    for u in (9.5,96.5):
        xc=a+u*s
        rect(xc-5.5*s,Z(.8),11*s,.8*s,DARK,None)
        for h,h2 in ((2.8,5.4),(7.,19.),(20.6,30.5)):
            rect(xc-2.9*s,Z(h2),5.8*s,(h2-h)*s,GRAY,INK,.2)
        line(xc,Z(1.6),xc,Z(32.5),MUTED,.18,[2,1])
    for u in (0.,103.8):rect(a+u*s,Z(30.5),2.2*s,.60*s,DARK,None)
    rect(a,Z(32.50),106*s,2.*s,GRAY,INK,.22)
    for label,z in [("COVER   /   2.00",31.52),("9.90   MAX  BAY",25.35),("12.00   CARD  GAP",12.9)]:
        tx(a+53*s,Z(z)+1,label,2.56,DARK,BOLD,"mid")
    for z,t in ((19.8,"UPPER"),(6.2,"BASE")):tx(a+53*s,Z(z)+.70,t,1.99,WHITE,BOLD,"mid")
    vdim(Z(32.50),Z(0.),a-7,a,"32.50")
    line(a-2,z0,a+106*s+2,z0,INK,.36)
    table(211,135,[58,43,92],["叠层","Z 范围","装配约束"],[
        ("脚垫 / 底壁","0–2.80","桌面至壳脚 0.80，底厚 2.00"),
        ("基板 / 板底焊尾","5.40–7.00","焊尾取 0.90，至内底余 1.70"),
        ("E28 板端转接件","7.00–15.90","离上板底面 3.10，须再扣除背面器件"),
        ("F24 或 JR28","7.00–19.00","底件高 7.00，上件高 5.00，接合面 Z14"),
        ("上板","19.00–20.60","共形轮廓，厚 1.60"),
        ("IO 面包板底托","22.40–23.85","托底厚 1.45，下方上板正面净高 1.80"),
        ("周边垫 / 盖板","29.90–32.50","盖板底面 30.50，避开 LED 光柱和按钮"),
        ("面包板 / 按钮帽","23.85–32.35 / 至 32.35","面板均保留 0.15 下沉")],8.6)
    panel(211,225,193,"C    /    焊盘与器件禁布区")
    table(211,237,[40,59,47,47],["接口","中心 X, Y","1 脚 X, Y","保留区"],[
        ("F24   2×12","53, 18","42, 17","30 × 7"),
        ("JR28   2×14","53, 88","40, 87","34 × 7"),
        ("E28   2×14","按四边定义","见 M03","沿边 33…73，深 8")],8.2)
    end(2)

def edge_page():
    header(3,"E28 边盒与同向拼接","接触面按全局切向坐标展开  4 : 1    /    北、东为弹针，南、西为靶点。转动边盒实物观察时，针序可能看似相反。")
    x=22;y=61;s=4;w=66.4*s;h=11.2*s;cx=x+w/2;cy=y+h/2
    dim(x,x+w,y-10,y,"66.40   FLANGE")
    vdim(y,y+h,x-5,x,"11.20")
    rect(x,y,w,h,FOG,INK,.36,2.8*s)
    rect(cx-32*s,cy-4.6*s,64*s,9.2*s,None,MUTED,.16,2.2*s)
    rect(cx-15.4*s,cy-2.03*s,30.8*s,4.06*s,WHITE,MUTED,.25,.83*s)
    for dx in (-E["magnet_offset"],E["magnet_offset"]):
        dot(cx+dx*s,cy,3*s,BLUE2,BLUE,.2)
        tx(cx+dx*s,cy+1.1,"Ø6",3.72,BLUE,BOLD,"mid")
        tx(cx+dx*s,cy+16.56,"MAGNET",2.35,BLUE,BOLD,"mid")
    for t,dz,diam in E["guides"]:
        u,v=cx+t*s,cy-dz*s
        dot(u,v,(diam+.34)*s/2,GRAY,DARK,.27)
        register(u,v,8*s/4)
        tx(u,cy+15.5,f"Ø{diam+.34:.2f}",2.86,DARK,BOLD,"mid")
    for n in range(28):
        row,col=divmod(n,14);u=cx+(col-6.5)*s*2;v=cy+(2*row-1)*s
        fill=BLUE2 if n+1 in E["ground_pins"] else (BEIGE if n+1 in E["detect_pins"] else GRAY)
        dot(u,v,E["target_d"]*s/2,fill,INK,.16)
        tx(u,v+1.01,str(n+1),2.73,INK,BOLD,"mid")
    dim(cx-13*s,cx+13*s,cy-14,cy-8,"13  x  2.00   =   26.00")
    tx(cx,cy+15.42,"S    /    TARGET       +X",2.75,BLUE,BOLD,"mid")
    tx(22,116,"浅青为 GND，浅橙为 DET。靶 Ø1.55，针尖 Ø0.50。磁铁画在盖后，用色仅标示位置。",3.08,MUTED)
    panel(303,44,101,"A    /    各边起点")
    table(303,56,[18,26,28,29],["边","方向","1 脚","15 脚"],[
        (side,"+X" if side in "NS" else "+Y",", ".join(map(str,E[side]["pad1"])),", ".join(map(str,E[side]["pad15"]))) for side in "NESW"],8.2)
    notes(303,105.7,101,["1–14 高排 Z12.5，15–28 低排 Z10.5。","焊盘距 PCB 外缘分别 2 和 4。"],6.05)
    panel(16,129,186,"B    /    定位、导向与磁铁")
    table(16,141,[50,60,76],["项目","标称","装配要点"],[
        ("壳体开窗","64 × 9.20，R2.20","中心切向 53，Z11.50"),
        ("插入体 / 法兰","63.6 × 8.80 / 66.4 × 11.2","丙烯酸压敏胶厚 0.13，边框粘接"),
        ("导向销 1 / 2","Ø2.80 / Ø2.20，凸 3.15","中心切向 35.40 / 70.60"),
        ("导向孔 1 / 2","Ø3.14 / Ø2.54，深 2.20","N、S 两销 Z12.15、10.85"),
        ("防转键差","两孔高度差 1.30","E、W 上下次序颠倒，拒绝转向"),
        ("磁铁候选","每边 2 × Ø6 × 2.50","切向 27.50、78.50，弹针 N 极朝外，靶侧 S 极朝外"),
        ("壳唇与止挡","弹针侧 0.70，靶侧 0.50","弹针盒两端另设 Ø6.8 止挡，投影 1.50"),
        ("靶面 / 压合针尖投影","0.32 / 1.68","开路长度按针组另计")],8.1)
    ribbon(16,224,186,"首批磁吸件先做短样","实测吸力相对 28 针总反力、抗剪、跌落、弯曲、温漂与胶层蠕变。磁铁极性和胶粘工艺须经夹具验收。")
    notes(16,248,186,["止挡落在靶盒平面，限定 1.50 + 0.50 = 2.00 壳缝。按 X 先拼整行，再沿 Y 合拢。",
        "闭环中间单元不能直接拔起。先断电，再沿法向拉开一排，最后取出待修模块。",
        "相邻 PCB 焊盘使用相同的全局递增顺序。收发对调在电路中完成。"],6.4)
    panel(217,129,187,"C    /    弹针行程预算与时序")
    table(217,141,[37,42,30,38,40],["组别","自由投影","最小压缩","名义压缩","最大压缩"],[
        ("GND","2.58","0.50","0.90","1.30"),
        ("普通","2.42","0.34","0.74","1.14"),
        ("DET","2.28","0.20","0.60","1.00")],8.4)
    notes(217,185,187,["压缩量 = 弹针未压投影 + 靶面投影 − 壳缝。预留总行程 1.40。",
        "壳缝按 ±0.30，弹针与靶点各 ±0.05 绝对投影，极值叠加 ±0.40。",
        "地针最大压缩后余 0.10；导向孔最小轴向余量 0.15；导向领先至少 0.55。",
        "径向导向游隙 0.17，两侧触点位置误差各 0.10。针尖至靶边最小余量 0.155。"],6.4)
    ribbon(217,216,187,"接触顺序无法由当前尺寸保证","四个独立投影最坏相差 0.20。地针对普通针、普通针对 DET 的先后裕度分别为 −0.04 和 −0.06。")
    notes(217,240,187,["只允许断电拼拆。缩小投影差的同批离散度，并分别验证接触和断开的实际时序。",
        "E28 为专用组件的设计包络。弹簧、后部转接、磁件保持与高频通道尚未定型。",
        "试制前须在实际间隙、翘曲和角度极限下检查接触电阻、寿命、温升及信号完整性。"],6.4)
    end(3)

def control_page():
    header(4,"顶插接口与停止机构","局部剖面  6 : 1    /    仅表达装配包络。垫片压缩为位移假设，不代表力学、寿命或安全等级。")
    panel(16,44,187,"A    /    STOP 按钮    ·    常态半剖")
    panel(218,44,186,"B    /    USB-C    ·    沿长边的插合示意")
    s=6;mid=103;base=149
    Z=lambda z:base-(z-19)*s
    def piece(x,z0,w,z1,fill,stroke=INK):
        rect(mid+x*s,Z(z1),w*s,(z1-z0)*s,fill,stroke,.18)
    def mirror(a,z0,b,z1,fill,stroke=INK):
        piece(a,z0,b-a,z1,fill,stroke);piece(-b,z0,b-a,z1,fill,stroke)
    piece(-11.8,19,23.6,20.6,TEAL)
    piece(-6,20.6,12,23.61,DARK)
    mirror(3.57,23.61,5.26,23.9,GRAY)
    piece(-3.4,23.61,6.8,29.60,GRAY)
    mirror(7.1,30.5,11.8,32.5,GRAY)
    mirror(8.3,28.45,9.4,30.5,DARK)
    mirror(4.4,28.45,8.3,29.25,DARK)
    mirror(4,29.65,8,30.15,"#f4a37b")
    piece(-8,30.15,16,30.30,"#f4a37b")
    piece(-6.5,30.3,13,32.35,"#f4a37b")
    piece(-3.10,29.60,6.20,30.15,TEAL)
    dim(mid-6.5*s,mid+6.5*s,Z(32.5)-9,Z(32.35),"13.00   CAP")
    vdim(Z(29.6),Z(20.6),mid-77,mid-6*s,"9.00   H")
    tx(mid,Z(21.86),"12.00  /  BODY",2.92,WHITE,BOLD,"mid")
    tx(mid,Z(26.7),"Ø6.80",2.85,INK,BOLD,"mid")
    line(mid+7*s,Z(29.45),188,Z(29.45),RED,.24)
    tx(189,Z(29.45)+.9,"0.40",2.83,RED,BOLD)
    tx(mid,Z(19.55),"PCB",2.65,WHITE,BOLD,"mid")
    mid=311
    piece(-12,19,24,20.6,TEAL)
    piece(-6,20.6,12,22.7,DARK)
    mirror(5.6,30.5,12,32.5,GRAY)
    piece(-4.47,22.7,8.94,32.1,GRAY)
    piece(-4.17,25.60,8.34,32.1,WHITE)
    mirror(3.82,27.35,4.125,34.,DARK)
    piece(-3.345,25.60,6.69,31.80,GRAY)
    piece(-6.4,34.,12.8,34.7,FOG)
    tx(mid,Z(23.45),"8.94",2.8,INK,BOLD,"mid")
    tx(mid,Z(21.43),"12.00   /   BASE",2.78,WHITE,BOLD,"mid")
    vdim(Z(32.1),Z(20.6),mid+80,mid+6*s,"11.50")
    line(mid+4.125*s,Z(33.20),mid+9*s,Z(33.20),BLUE,.20)
    tx(mid+9.4*s,Z(33.20)+1,"1.50",2.95,BLUE,BOLD)
    tx(mid,Z(19.55),"PCB",2.65,WHITE,BOLD,"mid")
    tx(mid,Z(34.18),"OVERMOLD",2.70,MUTED,BOLD,"mid")
    for x in (16,218):line(x,156,x+186,156,HAIR,.18)
    notes(16,165,186,["固定壳高 3.30，推杆总高 9.00 ±0.20。盖下限位环 Ø18.8，最低点 Z28.45。",
        "按钮静止顶面 Z32.35，法兰底面 Z29.65，至固定台阶 Z29.25 共 0.40。",
        "名义按到底时，开关走 0.25，垫片吸收 0.15。柔性垫 Ø6.2，名义厚 0.55。",
        "限位环粘接在盖下。先放按钮及垫片，再装限位环，禁止让过压力经推杆直达板面。"],6.45)
    ribbon(16,194,187,"垫片必须按实高分档","开关及隔柱的 ±0.25 组合误差已超过 0.15 余程。先量间隙，再用垫片与薄垫调整至无预压状态。")
    notes(16,216,187,["0.30–0.80 是总垫高的筛选区间。单一柔性材料未必覆盖该范围。",
        "用硬垫补偿高度差，柔性层按实测力–位移曲线选择。检验释放、卡滞、侧按、极限载荷和疲劳返弹。",
        "检查 SW1 缺装与断线可被检测。此开关是工作停止按钮，未经安全认证。"],6.45)
    notes(218,165,186,["WTT 立式 24P。根部 12 × 5，口部 8.94 × 3.16，高 11.50 ±0.15。",
        "上板上表面 Z20.60，插座顶面 Z32.10。面板高出插座 0.40；两口中心距 28。",
        "按配合图金属外露 1.90 估算，包胶至面板余 1.50。Z 误差 0.30 后余 1.20。",
        "两个插头各留 18 × 12。使用量规检查最大包胶、护套、偏插、线缆弯矩与锚脚疲劳。"],6.45)
    panel(218,199,186,"C    /    IO 插线区")
    notes(218,212,186,["J10 为 1 × 10 直插母排，间距 2.54，X41.57 起。孔 Ø1.00，焊盘 Ø1.70。",
        "沿 X 依次为 GND、D0–D7、GND。排母高 11.00，顶面低于盖板 0.90。",
        "BB400 外形 84 × 54.3 × 8.5，每边名义余量 0.40。拆盖后经底托背面两处 Ø4.5 孔顶出。",
        "面包板由托底承力。导光孔指示列位置，实际电气连接依靠跳线。核实采购件凸耳、背胶和插拔力。"],6.35)
    panel(16,242,187,"D    /    供应商量图")
    link(16,255,"XKB    TS-1103S-C-K    /    A1","https://datasheet.lcsc.com/datasheet/pdf/951dfb9e3f970d388791a7fd4622da3e.pdf?productCode=C2940638")
    link(16,266,"WTT    ZDX-CFLS242JS05","https://szzhaodaxin.com/assets/addons/cms/downloads2/ZDX-CFLS242JS05.pdf")
    link(218,255,"BUSBOARD    BB400    /    LAYOUT","https://busboard.com/documents/datasheets/BPS-DAT-%28BB400%29-Datasheet.pdf#page=2")
    tx(218,266,"图中 USB、按钮、插座采用配合外形。触指、内部弹片及插接力以封样件为准。",2.87,MUTED,fit=186)
    end(4)

def signoff_page():
    header(5,"装配工序与首件检查","按断电、单件、整排的顺序装配。所有极限数字均为设计筛查值，试制前须按实测公差重新计算。")
    panel(16,44,186,"A    /    建议工序")
    ops=[
        ("底壳与脚垫","检查底面平整度、M2.5 盲孔与啮合深度。贴四个脚垫，确认 Z0 共面。"),
        ("装载共用底板","先焊 E28 转接座，再按 SKU 选装一套板间座。整板垂直放入，禁止预装侧盒。"),
        ("锁固下层隔柱","四个 M2.5 隔柱长 12，穿基板后螺纹啮合 3.30。对角逐次锁紧，避免夹弯。"),
        ("从侧面装入四个边盒","先检查磁铁极性与销高。沿各面法向平推，确认转接到位、胶层贴合，做拉力复检。"),
        ("对准上板","Core 装 JR28，IO 装 F24。垂直推入并检查卡合。四处装入 9.90 上柱，啮合 3.70。"),
        ("准备面盖","先装导光柱，Core 用绿色，IO 用琥珀色。装按钮、分档垫和限位环，确认 0.40 硬限位与无预压。"),
        ("合盖并锁紧","放周边垫，垂直合盖。先对齐 USB 或 J10，再装四个 M2.5 沉头螺钉，啮合 3.80。"),
        ("装入面包板","检查 84 × 54.3 插件及胶层实厚。压入后检查导光行对齐、排母插拔和工具可达。"),
        ("同向拼接","断电后成行合拢，再沿另一轴合并两排。反向拆卸。不得将定位销作为撬点。")]
    for i,(title,desc) in enumerate(ops):
        y=61+i*18.7
        pin(19.6,y-.6,str(i+1));tx(26.2,y,title,3.45,INK)
        tx(26.2,y+6.7,desc,2.85,MUTED,fit=174)
        if i<len(ops)-1:line(26.2,y+11.4,202,y+11.4,HAIR,.12)
    ribbon(16,232,186,"压装与切屑控制","螺纹以芯径表达，未建螺旋。先攻牙、去毛刺、清洗及检查涂层，再装电路。扭矩按材料与样件确定。")
    notes(16,256,186,["首件优先制作侧盒和面板小样。插线下压力、盖板挠度、底壳电气间隙及散热皆须实测。",
        "碰撞结果按名义刚体与有限插入姿态计算，不能替代连续运动、极端偏斜、疲劳或热变形试验。"],6.5)
    panel(218,44,186,"B    /    检查范围与判据")
    qa=json.loads((OUT/"verification.json").read_text())
    pcb=json.loads((OUT/"placement-check.json").read_text())
    assert qa["nominal_fit_ok"] and pcb["nominal_fit_ok"]
    core=pcb["CORE"];io=pcb["IO"]
    nbase=core["fitted"]["base"]["fitted_rows"]
    ncore=core["fitted"]["core"]["fitted_rows"]
    nio=io["fitted"]["io"]["fitted_rows"]
    fit=core["minimum_mm_and_reference"]
    nposes=len(qa["CORE"]["stop_stroke"]["samples"])
    table(218,56,[57,129],["对象","本轮名义检查"],[
        ("STEP 往返",f'Core {qa["CORE"]["solids"]}、IO {qa["IO"]["solids"]} 个实体。重新导入后实体数与有效性相符。'),
        ("试装用 STL",f'{len(qa["print_meshes"])} 个零件网格通过闭合、法向一致与正体积检查。'),
        ("两种板卡装配",f'基板每种 {nbase} 项，Core {ncore} 项，IO {nio} 项；按实装筛选，已含机械配合件。'),
        ("底部最紧间隙",f'{fit["base_to_floor"][1]} 至壳底 {fit["base_to_floor"][0]:.2f}，未扣除板翘和封装偏差。'),
        ("工具最紧间隙",f'直径 8 的工具轴线投影距 {fit["assembly_driver_from_above"][1]} 外包络余 {fit["assembly_driver_from_above"][0]:.2f}。'),
        ("装入顺序","按装配组进行轴向平移抽检。标称闭合状态未发现实体重叠。"),
        ("按压与限位",f'从静止到硬限位抽检 {nposes} 个位置。垫片厚度变化按名义行程重算。'),
        ("方向与拼接","16 种方向组合中 4 种匹配，另 12 种无法建立有效接合。"),
        ("两条接合轴","东西、南北各 28 对触点。弹针自由端与压合端分别核算。")],8.75)
    panel(218,154,186,"C    /    必须补做的实物试验")
    notes(218,168,186,["磁吸反力应覆盖 28 针总弹力、线缆拉力及制造偏差。下面只作夹具量程估算。",
        "单针若分别为 0.10 / 0.20 / 0.35 N，28 针合力分别为 2.80 / 5.60 / 9.80 N。",
        "在最大壳缝、最小插深和热稳态下测保持力。若不足，调整磁路或增设机械锁止。",
        "逐边确认插深、定位误差、针压、假接合、接触电阻与磨损。再做多节点电热及高速链路验证。"],6.35)
    panel(218,199,186,"D    /    文件与追溯")
    table(218,210,[73,113],["交付文件","使用说明"],[
        ("G1-CORE.step / G1-IO.step","装配实体、机电接口和主要包络。散件电子元件由电装表另验。"),
        ("parts/*.stl / assembly.csv","试装网格和明细。STL 默认毫米，保持总装坐标。"),
        ("verification.json","名义净空、接合极限、方向矩阵、装配姿态和回读结果。"),
        ("placement-check.json","按实装筛选后的电装表、器件对和机电干涉检查。"),
        ("G1-pair.blend / PNG","材质与印刷展示。灯态、触点色和跳线仅作外观示例。")],8.55)
    tx(218,269,"构建入口见 mechanical/rebuild.sh。尺寸源为 interface.json，工艺与公差批准前不得直接投产。",2.90,MUTED,fit=186)
    end(5)

def main():
    global c
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output",type=Path,default=OUT/"G1-mechanical.pdf")
    opts=ap.parse_args()
    c=canvas.Canvas(str(opts.output),pagesize=tuple(a*mm for a in SHEET),invariant=1,pageCompression=1)
    c.setTitle("G1 机械与装配评审图 / 1U")
    c.setAuthor("G1 Studio")
    for fn in (overview,board_page,edge_page,control_page,signoff_page):fn()
    c.save()
if __name__=="__main__":main()
