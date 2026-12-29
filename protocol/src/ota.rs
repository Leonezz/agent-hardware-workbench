//! Signed release envelope. The same 112-byte manifest is sent by OTA_BEGIN
//! and prepended to release files. The signature authenticates all metadata,
//! including the board, version, exact payload length and SHA-256.
use crate::{WireError, le32};

pub const BOARD_ID: u32 = u32::from_le_bytes(*b"G1V3");
pub const MAX_IMAGE: usize = 160 * 1024;
pub const CHUNK_SIZE: usize = 240;
pub const MANIFEST_LEN: usize = 112;
pub const PROGRESS_LEN: usize = 17;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Manifest {
    pub board_id: u32,
    pub version: u32,
    pub image_len: u32,
    pub sha256: [u8; 32],
    pub signature: [u8; 64],
}
impl Manifest {
    pub const fn new(
        board_id: u32,
        version: u32,
        image_len: u32,
        sha256: [u8; 32],
        signature: [u8; 64],
    ) -> Self {
        Self {
            board_id,
            version,
            image_len,
            sha256,
            signature,
        }
    }
    pub fn signing_bytes(&self) -> [u8; 48] {
        let mut out = [0; 48];
        out[..4].copy_from_slice(b"G1UP");
        out[4..8].copy_from_slice(&self.board_id.to_le_bytes());
        out[8..12].copy_from_slice(&self.version.to_le_bytes());
        out[12..16].copy_from_slice(&self.image_len.to_le_bytes());
        out[16..].copy_from_slice(&self.sha256);
        out
    }
    pub fn encode(&self) -> [u8; MANIFEST_LEN] {
        let mut out = [0; MANIFEST_LEN];
        out[..48].copy_from_slice(&self.signing_bytes());
        out[48..].copy_from_slice(&self.signature);
        out
    }
    pub fn decode(data: &[u8]) -> Result<Self, WireError> {
        if data.len() != MANIFEST_LEN {
            return Err(WireError::Length);
        }
        if &data[..4] != b"G1UP" {
            return Err(WireError::Magic);
        }
        let mut sha256 = [0; 32];
        let mut signature = [0; 64];
        sha256.copy_from_slice(&data[16..48]);
        signature.copy_from_slice(&data[48..]);
        Ok(Self::new(
            le32(&data[4..]),
            le32(&data[8..]),
            le32(&data[12..]),
            sha256,
            signature,
        ))
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u8)]
pub enum Phase {
    Idle = 0,
    Receiving = 1,
    Ready = 2,
    Trial = 3,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Progress {
    pub phase: Phase,
    pub next_offset: u32,
    pub running: u32,
    pub confirmed: u32,
    pub candidate: u32,
}

impl Progress {
    pub fn encode(&self) -> [u8; PROGRESS_LEN] {
        let mut out = [0; PROGRESS_LEN];
        out[0] = self.phase as u8;
        for (chunk, v) in out[1..].as_chunks_mut::<4>().0.iter_mut().zip([
            self.next_offset,
            self.running,
            self.confirmed,
            self.candidate,
        ]) {
            chunk.copy_from_slice(&v.to_le_bytes());
        }
        out
    }
    pub fn decode(data: &[u8]) -> Result<Self, WireError> {
        if data.len() != PROGRESS_LEN {
            return Err(WireError::Length);
        }
        let phase = match data[0] {
            0 => Phase::Idle,
            1 => Phase::Receiving,
            2 => Phase::Ready,
            3 => Phase::Trial,
            _ => return Err(WireError::Value),
        };
        Ok(Self {
            phase,
            next_offset: le32(&data[1..]),
            running: le32(&data[5..]),
            confirmed: le32(&data[9..]),
            candidate: le32(&data[13..]),
        })
    }
}
