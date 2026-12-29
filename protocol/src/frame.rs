use super::{crc32, le16, le32};

pub const HEADER_LEN: usize = 32;
pub const MAX_BODY: usize = 256;
pub const MAX_RAW: usize = HEADER_LEN + MAX_BODY + 4;
pub const MAX_WIRE: usize = 2 * MAX_RAW + 2;
pub const MORE: u8 = 1;
pub const GAP: u8 = 2;
pub const LAST: u8 = 4;
const FLAG: u8 = 0x7e;
const ESCAPE: u8 = 0x7d;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum WireError {
    Length,
    Capacity,
    Magic,
    Version,
    Kind,
    Flags,
    Hops,
    Crc,
    Escape,
    Timeout,
    Value,
}
impl core::fmt::Display for WireError {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        write!(f, "NB v1: {self:?}")
    }
}
impl core::error::Error for WireError {}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u8)]
pub enum Kind {
    Link = 1,
    Request,
    Response,
    Event,
    Data,
    Credit,
    Notify,
    Mgmt,
}
impl TryFrom<u8> for Kind {
    type Error = WireError;
    fn try_from(v: u8) -> Result<Self, Self::Error> {
        use Kind::*;
        match v {
            1 => Ok(Link),
            2 => Ok(Request),
            3 => Ok(Response),
            4 => Ok(Event),
            5 => Ok(Data),
            6 => Ok(Credit),
            7 => Ok(Notify),
            8 => Ok(Mgmt),
            _ => Err(WireError::Kind),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Header {
    pub kind: Kind,
    pub flags: u8,
    pub hops: u8,
    pub src: u16,
    pub dst: u16,
    pub session: u32,
    pub topology_rev: u32,
    pub binding: u32,
    pub seq: u32,
    pub endpoint: u16,
    pub opcode: u16,
}

impl Header {
    fn validate(&self) -> Result<(), WireError> {
        if !(1..=4).contains(&self.hops) || (self.kind == Kind::Link && self.hops != 1) {
            return Err(WireError::Hops);
        }
        if self.flags & !(MORE | GAP | LAST) != 0 || self.flags & (MORE | LAST) == (MORE | LAST) {
            return Err(WireError::Flags);
        }
        Ok(())
    }
}

/// The body is owned, so a decoded frame can be queued while the decoder is reused.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Frame {
    pub header: Header,
    len: u16,
    body: [u8; MAX_BODY],
}

impl Frame {
    pub fn new(header: Header, body: &[u8]) -> Result<Self, WireError> {
        header.validate()?;
        let mut data = [0; MAX_BODY];
        data.get_mut(..body.len())
            .ok_or(WireError::Length)?
            .copy_from_slice(body);
        Ok(Self {
            header,
            len: body.len() as u16,
            body: data,
        })
    }
    pub fn body(&self) -> &[u8] {
        &self.body[..usize::from(self.len)]
    }
    pub fn decode_raw(buf: &[u8]) -> Result<Self, WireError> {
        if !(HEADER_LEN + 4..=MAX_RAW).contains(&buf.len()) {
            return Err(WireError::Length);
        }
        if buf[..2] != *b"NB" {
            return Err(WireError::Magic);
        }
        if buf[2] != 1 {
            return Err(WireError::Version);
        }
        let end = HEADER_LEN + usize::from(le16(&buf[6..]));
        if end + 4 != buf.len() {
            return Err(WireError::Length);
        }
        if crc32(&buf[..end]) != le32(&buf[end..]) {
            return Err(WireError::Crc);
        }
        let header = Header {
            kind: buf[3].try_into()?,
            flags: buf[4],
            hops: buf[5],
            src: le16(&buf[8..]),
            dst: le16(&buf[10..]),
            session: le32(&buf[12..]),
            topology_rev: le32(&buf[16..]),
            binding: le32(&buf[20..]),
            seq: le32(&buf[24..]),
            endpoint: le16(&buf[28..]),
            opcode: le16(&buf[30..]),
        };
        Self::new(header, &buf[HEADER_LEN..end])
    }
    pub fn encode_raw(&self, buf: &mut [u8]) -> Result<usize, WireError> {
        let h = self.header;
        h.validate()?;
        let end = HEADER_LEN + usize::from(self.len);
        let out = buf.get_mut(..end + 4).ok_or(WireError::Capacity)?;
        out[..6].copy_from_slice(&[b'N', b'B', 1, h.kind as u8, h.flags, h.hops]);
        for (i, f) in [
            (6, self.len),
            (8, h.src),
            (10, h.dst),
            (28, h.endpoint),
            (30, h.opcode),
        ] {
            out[i..i + 2].copy_from_slice(&f.to_le_bytes());
        }
        for (i, f) in [
            (12, h.session),
            (16, h.topology_rev),
            (20, h.binding),
            (24, h.seq),
        ] {
            out[i..i + 4].copy_from_slice(&f.to_le_bytes());
        }
        out[HEADER_LEN..end].copy_from_slice(self.body());
        let crc = crc32(&out[..end]);
        out[end..].copy_from_slice(&crc.to_le_bytes());
        Ok(end + 4)
    }
    pub fn encode(&self, buf: &mut [u8]) -> Result<usize, WireError> {
        let mut raw = [0; MAX_RAW];
        let n = self.encode_raw(&mut raw)?;
        let count = n
            + 2
            + raw[..n]
                .iter()
                .filter(|b| matches!(**b, FLAG | ESCAPE))
                .count();
        let out = buf.get_mut(..count).ok_or(WireError::Capacity)?;
        out[0] = FLAG;
        let mut write = 1;
        for &v in &raw[..n] {
            if matches!(v, FLAG | ESCAPE) {
                out[write] = ESCAPE;
                out[write + 1] = v ^ 0x20;
                write += 2;
            } else {
                out[write] = v;
                write += 1;
            }
        }
        out[write] = FLAG;
        Ok(count)
    }
}

/// A decoder belongs to exactly one byte stream. An error discards the damaged
/// frame and ignores bytes until the next flag, never returning partial frames.
pub struct Decoder {
    data: [u8; MAX_RAW],
    len: usize,
    synced: bool,
    escape: bool,
}

impl Default for Decoder {
    fn default() -> Self {
        Self::new()
    }
}
impl Decoder {
    pub const fn new() -> Self {
        Self {
            data: [0; MAX_RAW],
            len: 0,
            synced: false,
            escape: false,
        }
    }
    pub fn reset(&mut self) {
        self.len = 0;
        self.escape = false;
        self.synced = false;
    }
    pub fn timeout(&mut self) -> Result<(), WireError> {
        let partial = self.len != 0 || self.escape;
        self.reset();
        if partial {
            Err(WireError::Timeout)
        } else {
            Ok(())
        }
    }
    pub fn push(&mut self, byte: u8) -> Result<Option<Frame>, WireError> {
        if byte == FLAG {
            let n = self.len;
            self.synced = true;
            self.len = 0;
            if core::mem::take(&mut self.escape) {
                return Err(WireError::Escape);
            }
            if n == 0 {
                return Ok(None);
            }
            return Frame::decode_raw(&self.data[..n]).map(Some);
        }
        if !self.synced {
            return Ok(None);
        }
        let value = if self.escape {
            self.escape = false;
            if !matches!(byte, 0x5e | 0x5d) {
                self.reset();
                return Err(WireError::Escape);
            }
            byte ^ 0x20
        } else if byte == ESCAPE {
            self.escape = true;
            return Ok(None);
        } else {
            byte
        };
        if self.len == self.data.len() {
            self.reset();
            return Err(WireError::Length);
        }
        self.data[self.len] = value;
        self.len += 1;
        Ok(None)
    }
}
