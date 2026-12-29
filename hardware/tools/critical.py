"""G1 high-speed paths. Pad centres and lengths are checked on the actual board."""
import json
from pathlib import Path


def route_core(r):
    # Hub to NIC. TX and RX are always named as seen from the local chip.
    r('HUB_P3_TXP','U1.10',(24.4,42.1),(24.8,42.5),'C37.1')
    r('HUB_P3_TXN','U1.11',(24.8,41.96),(26,43.16),'C38.1')
    r('NIC_RXP','C37.2',(24.8,45.75),(26.8,47.75),'U2.16')
    r('NIC_RXN','C38.2',(26,46.49),(27.2,47.69),'U2.15')
    r('HUB_P3_RXP','U1.13',(25.6,42.28),(27.2,43.88),'C43.2')
    r('HUB_P3_RXN','U1.14',(26,42.2),(28.4,44.6),'C44.2')
    r('NIC_TXP','C43.1',(27.2,46.95),(28,47.75),'U2.13')
    r('NIC_TXN','C44.1','U2.12')
    r('NIC_DP','U1.8',(23.6,46.05),(26,48.45),'U2.18')
    r('NIC_DM','U1.9',(24,45.95),(26.4,48.35),'U2.17')
    r('HUB_FS_DP','U1.6',(22.8,42.6),(20.75,44.65),'U4.8')
    r('HUB_FS_DM','U1.7',(23.2,42.7),(21.25,44.65),'U4.7')
    r('NIC_RSET','U2.38',(28,55.26),(29.85,57.11),width=.12)

    # Upstream pair on row A. Route straight through the two ESD pads per lane.
    r('HUB_TX1P','C4.1',(17.3,36.3),(17.7,36.7),'U1.58')
    r('HUB_TX1N','C5.1',(17.3,37.5),(17.7,37.1),'U1.59')
    # Distribute the inside-leg adjustment over three small open turns.
    tx1=[]
    for y in (20.5,25.0,29.5):
        tx1.extend([(14.42,y),(14.64,y+.22),(14.82699,y+.22),(15.04699,y+.44),
                    (15.04699,y+.96),(14.82699,y+1.18),(14.64,y+1.18),(14.42,y+1.4)])
    r('HOST_TX1P','J1.A2',(21.75,18.83),(23,17.58),'D5.1','D5.10',
        (23,15.8),(22.54,15.34),(16.74,15.34),(14.42,17.66),*tx1,(14.42,35.7),(15.02,36.3),'C4.2')
    r('HOST_TX1N','J1.A3',(22.25,18.86),(23.5,17.61),'D5.2','D5.9',
        (23.5,15.71),(22.78,14.99),(16.59,14.99),(14.07,17.51),(14.07,35.85),'C5.2')
    r('HOST_RX2N','J1.A10',(25.75,18.82),(24.5,17.57),'D5.4','D5.7',
        (24.5,15.6),'In2.Cu',(24.5,17.42),(25.09,18.01),(25.09,23.88),
        (25.68,24.47),(25.68,26.65),(18.05,34.28),(18.05,34.7),'F.Cu','U1.53')
    r('HOST_RX2P','J1.A11',(26.25,18.82),(25,17.57),'D5.5','D5.6',
        (25,15.31452),(25.08,15.23452),'In2.Cu',(25.08,17.505),(25.44,17.865),
        (25.44,23.735),(26.05,24.345),(26.05,26.80),(18.92,33.93),(18.92,35.1),'F.Cu','U1.54')
    # Row B. The J1 shell lugs are plated and traverse all layers.
    r('HUB_TX2P','C6.1',(18.45,31.13),(20.8,33.48),'U1.51')
    r('HUB_TX2N','C7.1',(19.63,31.67),(21.2,33.24),'U1.50')
    r('HOST_TX2P','J1.B2',(26.25,23.23),(25,24.48),'D6.1','D6.10',
        (25,26.4),'In3.Cu',(25,26.18),(24.22,25.4),(20.30,25.4),(18.45,27.25),(18.45,29.20),'F.Cu','C6.2')
    r('HOST_TX2N','J1.B3',(25.75,23.23),(24.5,24.48),'D6.2','D6.9',
        (24.5,26.72),'In3.Cu',(24.5,26.18),(24.07,25.75),(22.5,25.75),(22.3,25.95),
        (22.3,26.076152),(22.1,26.276152),(21.62,26.276152),(21.42,26.076152),
        (21.42,25.95),(21.22,25.75),
        (20.45,25.75),(18.82,27.38),(18.82,28.39),(19.63,29.20),'F.Cu','C7.2')
    r('HOST_RX1P','J1.B11',(21.75,23.23),(23,24.48),'D6.5','D6.6',
        (23,26.42),'B.Cu',(19.65,26.42),(16.86,29.21),(16.86,31.3),(16.39,31.77),
        (16.39,32.37),(16.86,32.84),(16.86,35.5),'F.Cu','U1.55')
    r('HOST_RX1N','J1.B10',(22.25,23.23),(23.5,24.48),'D6.4','D6.7',
        (23.5,26.52),(23.85,26.87),'B.Cu',(19.76,26.87),(17.25,29.38),(17.25,34.92),
        (17.91,35.58),(17.91,35.9),'F.Cu','U1.56')

    for a,b,n in ((1,10,'HOST_DP'),(2,9,'HOST_DM'),(4,7,'HOST_CC1'),(5,6,'HOST_CC2')):
        r(n,'D7.'+str(a),'D7.'+str(b))
    # Source-side metering. Separate Kelvin pads and an independent narrow
    # voltage tap keep the measured shunt out of the high current copper.
    r('SENSE_P','U17.10',(48.0,39.5),(48.625,38.875),'C141.1',
        (49.14,38.685),'R141.2',width=.15)
    r('SENSE_N','U17.9',(48.25,40),(48.675,40.425),'C141.2',
        (49.14,40.615),'R142.2',width=.15)
    r('KELVIN_P','R141.1',(50.16,36.94),'R140.2',width=.15)
    r('KELVIN_N','R142.1',(50.16,42.4),(51.1,43.34),(53.86,43.34),
        (54.37,42.83),'R140.3',width=.15)
    r('ROOT20','U17.8',(48.085,40.50),'In2.Cu',(49.79,40.5),(50.86,41.57),'F.Cu',
        (50.975,41.685),'R140.4',width=.14)


def route_network(r):
    r('NIC_1V0','U2.14',(27.6,49.13),'B.Cu',(27.75,49.28),'C55.1',width=.16)
    # PHY-side pairs leave U2 without stubs. Both winding ends and every
    # centre tap follow the actual H2424-R pin order in the project library.
    for i,(start,last,land) in enumerate(((54,61.89,58.385),(52.8,60.69,62.195),
                                         (52.0,59.49,66.005),(50.8,58.29,69.815))):
        phi='ABCD'[i]
        for flag,pol in enumerate('PN'):
            net='MDI_'+phi+pol
            src,dst=[1,4,6,9][i]+flag,23-3*i-flag
            x=30.64+.165*flag+(.50 if i>=2 else 0)
            y=start-.4*flag
            h=last-.4*flag
            corner=land+.435+.4*flag
            top=62.95-.165*flag
            t=land+1.27*flag
            p=[(x,y),(x+h-y,h),(corner-(top-h),h),(corner,top),(corner,63.32),(t,63.755)]
            if not flag:
                # A single open trombone on the inside leg corrects two bends.
                a=44+2.2*i
                p[2:2]=[(a,h),(a+.19,h+.19),(a+.19,h+.364),(a+.38,h+.554),
                         (a+.98,h+.554),(a+1.17,h+.364),(a+1.17,h+.19),(a+1.36,h)]
            r(net,'U2.'+str(src),*p,'T1.'+str(dst))
    # Mezzanine. Keep each pair together through one JR28 column gap.
    # The edge gap is 0.16 mm along the trunk and 0.12 between the pins.
    pitch,throat=.30,.26
    fan=(1.27-pitch)/2
    root2=2**.5
    diag=root2*pitch
    # P folds back into the first row. Its two chamfers shorten the fold
    # by (2-sqrt(2)) times their sum. Balance this against the N diagonal
    # to the second row and the change of pitch at the end of the trunk.
    offset,turn,entry=.86,.46,.17
    h=87+(2-offset+(root2-1)*(offset+pitch)+(2-root2)*(turn+entry))/2
    for i,(x,tx) in enumerate(((58.385,54),(62.195,56),(66.005,60),(69.815,62))):
        for j,pol in enumerate('PN'):
            n='P4_'+'ABCD'[i]+pol
            u=x+1.27*j
            a=x+fan+pitch*j
            b=tx+offset+throat*j
            top=82.04+(diag-pitch)*j
            # Fan in through the two inner corners of the T1 lands.
            p=[(u,81.1),(a,81.1+fan),(a,top)]
            if i:
                y=81.9+1.2*i+pitch*j
                bottom=86.25+(diag-throat)*j
                p.extend([(a+top-y,y),(b+bottom-y,y),(b,bottom)])
            else:
                p.append((b,top+a-b))
            if j:
                p.append((b,89-offset-throat))
            else:
                p.extend([(b,h-turn),(b-turn,h),(tx+entry,h),(tx,h-entry)])
            r(n,'T1.'+str(2+i*3+j),*p,'J8.'+str(15+2*i+(2 if i>=2 else 0)+j))
    r('USB_DP','U4.1',(20.25,48.93),(17.45,51.73),(14.58,51.73),(13.55,52.76),
        (13.55,56.0),(36.55,79),(45.223,79),(50.86,84.637),(50.86,87.712265),(50.594,87.978265),
        (50.266,87.978265),(50,87.712265),'J8.11')
    r('USB_DM','U4.2',(20.75,48.98),(17.60,52.13),(14.76,52.13),(13.95,52.94),
        (13.95,55.83),(36.72,78.60),(45.50,78.6),(51.135,84.235),(51.135,87.865),'J8.12')
    # Type C 2.0 pins are mirrored. Join opposite contacts inside J1, before
    # a single flow-through ESD path per polarity. No unused branch to a header.
    r('HOST_DP','J1.B6',(24.25,21.51),(24.16,21.42),'In3.Cu',(23.32,20.58),
        'F.Cu',(23.75,20.15),'J1.A6')
    r('HOST_DM','J1.B7',(23.75,21.85),(23.32,21.42),'In2.Cu',(24.16,20.58),
        'F.Cu',(24.25,20.49),'J1.A7')
    r('HOST_DP','D7.1',(26.4,17.88),'In3.Cu',(26.02,17.88),(23.32,20.58))
    r('HOST_DM','D7.2',(26.9,17.77),(27.045,17.915),'In3.Cu',(24.38,20.58),(24.16,20.58))
    r('HOST_DP','D7.10',(26.4,15.5),'B.Cu',(26.4,14.65),(25.45,13.7),
        (24.12,13.7),(23.88,13.94),(23.88,14.26),(23.64,14.5),(23.09,14.5),(22.85,14.26),(22.85,13.94),(22.61,13.7),
        (21.74,13.7),(21.5,13.94),(21.5,14.26),(21.26,14.5),(20.71,14.5),(20.47,14.26),(20.47,13.94),(20.23,13.7),
        (19.6,13.7),(15.58,17.72),(15.58,36.25),(16.83,37.5),(18.12,37.5),'F.Cu','U1.60')
    r('HOST_DM','D7.9',(26.9,15.66),(27.1,15.46),'B.Cu',(27.1,14.8),(25.59,13.29),(19.45,13.29),
        (15.18,17.56),(15.18,36.41),(16.67,37.9),(18.85,37.9),'F.Cu','U1.61')


def seed(board, k, vec, idof, name, emit=None, *, thermal=None):
    """Emit protected copper, or pass each expected item to the read-only auditor."""
    if emit is None:
        emit = board.Add

    def finish(t,net,*parts):
        info=board.FindNet(net)
        if not info:raise ValueError(net)
        t.SetNet(info)
        t.SetUuidDirect(k.KIID(idof(name,'seed',net,*parts)))
        t.SetLocked(True)
        emit(t)

    def via(net,p,thermal=False,diameter=450000,drill=200000):
        v=k.PCB_VIA(board)
        v.SetPosition(vec(*p));v.SetWidth(diameter);v.SetDrill(drill)
        v.SetLayerPair(k.F_Cu,k.B_Cu)
        if thermal:
            v.SetFillingMode(k.FILLING_MODE_FILLED)
            v.SetCappingMode(k.CAPPING_MODE_CAPPED)
        finish(v,net,'via',*p)

    def route(net,*path,width=.14,layer=k.F_Cu):
        prev=None
        for spot in path:
            if isinstance(spot,str):
                if spot.endswith('.Cu'):
                    via(net,prev,net=='NIC_1V0')
                    layer=board.GetLayerID(spot)
                    continue
                ref,num=spot.split('.')
                pad=board.FindFootprintByReference(ref).FindPadByNumber(num)
                if pad.GetNetname()!=net or not pad.IsOnLayer(layer):raise ValueError((spot,net))
                pos=pad.GetPosition()
                spot=(round(pos.x/1e6,6),round(pos.y/1e6,6))
            if prev is not None:
                # Rounding both ends of a 45-degree trombone to KiCad's
                # nanometre grid can yield a 1 nm difference between axes.
                dx,dy=[abs(round(u*1e6)-round(v*1e6)) for u,v in zip(spot,prev)]
                if (dx and dy and abs(dx-dy)>1) or (not dx and not dy):
                    raise ValueError(('check edited placement and escape',net,prev,spot))
                t=k.PCB_TRACK(board)
                t.SetStart(vec(*prev));t.SetEnd(vec(*spot))
                w = width
                if name == 'core' and layer in (k.F_Cu,k.B_Cu):
                    # Trial 3313E surface geometry. Inner SuperSpeed runs stay
                    # at 0.14 mm. Both legs change together, only at launches.
                    if net in ('USB_DP','USB_DM','HUB_FS_DP','HUB_FS_DM'):
                        w=.165
                    elif net.startswith(('HOST_TX','HUB_P3_','HUB_TX2')) or (
                            net.startswith('HOST_RX') and layer == k.B_Cu):
                        w=.160
                    elif net.startswith(('NIC_TX','NIC_RX','HUB_TX1','HOST_RX')) or (
                            net in ('NIC_DP','NIC_DM','HOST_DP','HOST_DM')):
                        w=.150
                t.SetLayer(layer);t.SetWidth(round(w*1e6))
                finish(t,net,layer,prev,spot)
            prev=spot

    if name=='base':
        # Physical escape points are saved alongside the netlist rather than
        # rerunning the path search. Guard against reusing a launch after a part moves.
        routes=json.loads((Path(__file__).resolve().parents[1]/'design'/'base_routes.json').read_text())
        def pad(id):
            ref,no=id.split('.')
            return board.FindFootprintByReference(ref).FindPadByNumber(no)
        for net,ids in [('FS_DP',('U1.71','R19.1')),('FS_DM',('U1.70','R20.1'))]:
            p=routes['launch'][net]
            if any(vec(*pos)!=pad(a).GetPosition() for pos,a in zip((p[0],p[-1]),ids)):
                raise ValueError(('USB launch moved',ids))
            route(net,ids[0],*p[1:-1],ids[1])
        for ref,p in routes['fan'].items():
            land=pad(ref)
            n=land.GetNetname()
            if n not in routes['inner'] or vec(*p[0])!=land.GetPosition():
                raise ValueError(('escape moved',ref,n))
            if p[0]!=p[-1]:route(n,ref,*p[1:])
            via(n,p[-1],ref in routes['capped'])
        for net,(level,path) in routes['inner'].items():
            # Level 5 in the routing ledger denotes the lower signal layer
            # next to the second uninterrupted GND plane.
            if level==5:
                level=board.GetCopperLayerCount()-3
            route(net,*path,layer=board.GetLayerID('In%d.Cu'%level))
        for ref,points in (routes['thermal'] if thermal is None else thermal).items():
            for point in points:via(pad(ref).GetNetname(),point,True)
        for point in routes['stitch']:via('GND',point)
        # The transition and CT returns by the switch use the smaller
        # 0.35 / 0.15 drill family. Cap every hole that enters a land.
        for x,y,capped in routes['return_stitch']:
            via('GND',(x,y),capped,350000,150000)
        # Reach a real ground barrel from each CT bypass. A nearby but
        # electrically unrelated hole does not count as a ground return.
        barrels=routes['stitch']+[item[:2] for item in routes['return_stitch']]
        for ref,(width,path) in routes['ct_return'].items():
            land=pad(ref)
            if (land.GetNetname()!='GND' or not land.IsOnLayer(k.B_Cu) or
                    not land.GetEffectivePolygon(k.B_Cu).Contains(vec(*path[-1])) or path[0] not in barrels):
                raise ValueError(('CT return moved',ref))
            route('GND',*path,layer=k.B_Cu,width=width)
        # The CT barrel is close to T5.15. Retain the specified epoxy fill
        # and copper cap when regenerating this escape.
        via('P4MDIDCT',(49.35,59.20),True,350000,150000)
        route('P4MDIDCT',(49.35,59.20),(48.90,59.20))
        route('P4MDIDCT',(48.97,59.58),(49.35,59.20),layer=k.B_Cu)
        return
    route_core(route)
    route_network(route)
    # Return-path stitching around the three matched double transitions.
    for p in ((24.1,14.9),(17.75,33.9),(25.9,15.27),(19.92,33.6),(26,27.5),
              (19.04,29.38),(23.60,27.52),(22.4,24.92),(16.16,35.1),(17.21,36.9)):
        via('GND',p)
    for p in ((22.83,21.08),(24.65,21),(17.27,35.9),(18.12,38.32),(24.04,26.32),(25.8,17.28),(27.45,18.61),(18.85,38.7)):via('GND',p)
    via('GND',(22.93,27.4),True)
    via('GND',(64.85,73.4),True)
    # U1 and U2 via-in-pad fields. U7 has reverse-side resistors under its north half.
    for x,y,n in ((24,37.5,2),(27,52.2,1)):
        for i in range(-n,n+1):
            for j in range(-n,n+1):
                via('GND',(round(x+i*1.1,2),round(y+j*1.1,2)),True)
    for x in (44.1,45.1,46.1):via('GND',(x,30.92),True)

