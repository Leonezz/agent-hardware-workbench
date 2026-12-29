//! Emit only the requested JSON window, computing the complete object's CRC
//! as we go. A large descriptor never consumes a contiguous RAM allocation.
use crate::node::{Card, Node, Reply};
use core::fmt::{self, Write};
use g1_wire::{Crc32, LAST, MORE, Status, ota::BOARD_ID};

struct Window {
    pos: u32,
    start: u32,
    end: u32,
    data: [u8; 236],
    crc: Crc32,
}
impl fmt::Write for Window {
    fn write_str(&mut self, s: &str) -> fmt::Result {
        let next = self
            .pos
            .checked_add(u32::try_from(s.len()).map_err(|_| fmt::Error)?)
            .ok_or(fmt::Error)?;
        let a = self.pos.max(self.start);
        let b = next.min(self.end);
        if a < b {
            self.data[(a - self.start) as usize..(b - self.start) as usize]
                .copy_from_slice(&s.as_bytes()[(a - self.pos) as usize..(b - self.pos) as usize]);
        }
        self.crc.update(s.as_bytes());
        self.pos = next;
        Ok(())
    }
}
impl Window {
    fn uid(&mut self, uid: &[u8; 16]) -> fmt::Result {
        for b in uid {
            write!(self, "{b:02x}")?;
        }
        Ok(())
    }
    fn object(&mut self, node: &Node, discovery: bool) -> fmt::Result {
        let id = node.identity();
        write!(
            self,
            r#"{{"schema":[1,0],"session":{},"topology_rev":{},"#,
            id.session(),
            id.topology_rev()
        )?;
        if discovery {
            self.write_str(r#""nodes":[{"#)?;
        }
        write!(
            self,
            r#""addr":{},"binding":{},"base_uid":""#,
            id.addr(),
            id.binding()
        )?;
        self.uid(id.uid())?;
        if discovery {
            write!(self, r#"","seq_floor":{}}}"#, node.seq_floor())?;
            if let Some(dir) = node.directory() {
                for e in dir.children() {
                    write!(
                        self,
                        r#",{{"addr":{},"binding":{},"base_uid":""#,
                        e.addr, e.binding
                    )?;
                    self.uid(&e.uid)?;
                    write!(self, r#"","seq_floor":{}}}"#, e.seq_floor)?;
                }
            }
            self.write_str(r#"],"links":["#)?;
            if let Some(dir) = node.directory() {
                for (i, e) in dir.children().enumerate() {
                    if i != 0 {
                        self.write_char(',')?;
                    }
                    write!(
                        self,
                        r#"{{"a":{},"side":"{}","b":{},"active":true}}"#,
                        e.parent,
                        e.side.name(),
                        e.addr
                    )?;
                }
                for e in dir.extras() {
                    write!(
                        self,
                        r#",{{"a":{},"side":"{}","b":{},"active":false}}"#,
                        e.from,
                        e.side.name(),
                        e.to
                    )?;
                }
            }
            return self.write_str("]}");
        }
        self.write_str(r#"","card_uid":"#)?;
        if let Some(uid) = node.card_uid() {
            self.write_char('"')?;
            self.uid(uid)?;
            self.write_char('"')?;
        } else {
            self.write_str("null")?;
        }
        self.write_str(r#","slot_uid":"#)?;
        if let Some(uid) = node.slot_uid() {
            self.write_char('"')?;
            self.uid(uid)?;
            self.write_char('"')?;
        } else {
            self.write_str("null")?;
        }
        write!(
            self,
            r#","slot_profile":{},"bench_io":{},"id_source":"{}","caps_rev":{},"board_id":{},"firmware":{},"card":"{}","ota":{},"endpoints":["#,
            node.slot_profile(),
            node.bench_io(),
            node.id_source(),
            node.caps_rev(),
            BOARD_ID,
            node.version(),
            node.card().code(),
            node.supports_update()
        )?;
        self.write_str(r#"{"id":0,"name":"device","class":"base","available":true,"properties":[],"commands":[]},"#)?;
        self.write_str(r#"{"id":1,"name":"board","class":"base","available":true,"properties":[{"id":1,"name":"state","type":"u8","access":"r","source":"controller"},{"id":2,"name":"fault_bits","type":"u32","access":"r","source":"controller"}],"commands":[{"id":1,"name":"identify","duration_ms":[1,5000]},{"id":2,"name":"renew"}"#)?;
        if node.identity().addr() == 1 && node.id_source() == "bid1" && node.supports_update() {
            self.write_str(r#",{"id":3,"name":"clear_fault"}"#)?;
        }
        if node.bench_io() && node.identity().addr() == 1 {
            self.write_str(r#",{"id":4,"name":"authorize_fixture"}"#)?;
        }
        self.write_str("]}")?;
        for (i, side) in ["N", "E", "S", "W"].iter().enumerate() {
            write!(
                self,
                r#",{{"id":{},"name":"edge.{}","class":"link","available":{},"properties":[{{"id":1,"name":"main_mv","type":"u16","access":"r","source":"measured"}},{{"id":2,"name":"main_ua","type":"i32","access":"r","source":"measured"}},{{"id":3,"name":"aux_mv","type":"u16","access":"r","source":"measured"}},{{"id":4,"name":"aux_ua","type":"i32","access":"r","source":"measured"}}],"commands":[]}}"#,
                i + 2,
                side,
                node.rail(2 * i).is_some() && node.rail(2 * i + 1).is_some()
            )?;
        }
        write!(
            self,
            r#",{{"id":6,"name":"power","class":"power","available":{},"properties":[{{"id":1,"name":"input_mv","type":"u16","access":"r","source":"measured"}},{{"id":2,"name":"input_ma","type":"u16","access":"r","source":"measured"}}],"commands":[]}}"#,
            node.power_available()
        )?;
        self.write_str(r#",{"id":7,"name":"clock","class":"clock","available":true,"properties":[{"id":1,"name":"tick_us","type":"u64","access":"r","source":"controller"}],"commands":[]},{"id":8,"name":"slot","class":"slot","available":true,"properties":[{"id":1,"name":"profile","type":"u16","access":"r","source":"controller"}],"commands":[]}"#)?;
        match node.card(){
            Card::Light=>self.write_str(r#",{"id":256,"name":"light.0","class":"sensor.light","available":true,"properties":[{"id":1,"name":"illuminance","type":"u32","unit":"mlx","access":"r","source":"measured"},{"id":2,"name":"integration","type":"u16","unit":"ms","access":"rw","min":10,"max":100,"step":10,"source":"register"}],"commands":[]}"#)?,
            Card::Gpio=>{for pin in 0..8{
                write!(self,r#",{{"id":{},"name":"D{}","class":"gpio","available":true,"properties":[{{"id":1,"name":"mode","type":"u8","access":"rw","source":"register"}},{{"id":2,"name":"level","type":"u8","access":"rw","source":"measured"}}],"commands":[],"drive":"open_drain","one":"release","zero":"sink","lease_ms":300,"on_stop":"high_z"}}"#,pin+256,pin)?;
            }
            self.write_str(r#",{"id":264,"name":"guide","class":"led","available":true,"properties":[{"id":1,"name":"mask","type":"u64","access":"rw","source":"register","bits":60}],"commands":[],"on_stop":"off"}"#)?;
            },
            _=>{}
        }
        self.write_str("]}")
    }
}

pub(crate) fn respond(node: &Node, request: &[u8], discovery: bool) -> Result<Reply, Status> {
    if request.len() != 10 {
        return Err(Status::BadFormat);
    }
    let revision = u32::from_le_bytes(request[..4].try_into().map_err(|_| Status::BadFormat)?);
    let offset = u32::from_le_bytes(request[4..8].try_into().map_err(|_| Status::BadFormat)?);
    let limit = u16::from_le_bytes([request[8], request[9]]);
    let current = if discovery {
        node.identity().topology_rev()
    } else {
        node.caps_rev()
    };
    if revision != 0 && revision != current {
        return Err(Status::Stale);
    }
    if limit == 0 || (revision == 0 && offset != 0) {
        return Err(Status::Range);
    }
    let mut win = Window {
        start: offset,
        end: offset.saturating_add(u32::from(limit).min(236)),
        data: [0; 236],
        pos: 0,
        crc: Crc32::new(),
    };
    win.object(node, discovery).map_err(|_| Status::Fault)?;
    if offset >= win.pos {
        return Err(Status::Range);
    }
    let end = win.end.min(win.pos);
    let mut reply = Reply::new(6, 1);
    reply.flags = if end == win.pos { LAST } else { MORE };
    for field in [current, offset, win.pos, win.crc.finish()] {
        reply.push(&field.to_le_bytes())?;
    }
    reply.push(&win.data[..(end - offset) as usize])?;
    Ok(reply)
}
