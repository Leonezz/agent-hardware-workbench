//! G1 invariants independent of GPUI, transport, and firmware.
#![forbid(unsafe_code)]

mod control;
mod identity;
mod network;
pub mod placement;

pub use control::*;
pub use identity::*;
pub use network::*;
