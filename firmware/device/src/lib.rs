//! Hardware-independent state machines for the G1 module controller.
#![no_std]
#![forbid(unsafe_code)]

#[cfg(all(feature = "sim", target_os = "none"))]
compile_error!("sim is a host-only fixture and cannot be linked into board firmware");
#[cfg(feature = "sim")]
extern crate std;

pub mod bench;
mod descriptor;
pub mod guard;
pub mod identity;
pub mod io;
pub mod network;
pub mod node;
pub mod pair;
pub mod power;
#[cfg(feature = "sim")]
pub mod sim;
pub mod stream;
pub mod update;
