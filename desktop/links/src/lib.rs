//! Physical USB serial and in-process firmware loopback adapters.
#![forbid(unsafe_code)]

mod bridge;
mod recovery;
mod usb;
pub use bridge::{Loopback, SimBridge};
pub use recovery::BootWatch;
pub use usb::UsbSerial;

use ed25519_dalek::SigningKey;
use g1_host::{
    Bench, Error, Result, Transport,
    release::{TrustAnchor, VerifiedRelease, sign},
};
use std::path::{Path, PathBuf};
use zeroize::Zeroizing;

#[derive(Clone, Debug)]
pub enum Channel {
    Simulation,
    Serial { path: PathBuf, baud: u32 },
}
impl Channel {
    pub fn simulated(&self) -> bool {
        matches!(self, Self::Simulation)
    }
    /// Reopen only the originally selected port. Recovery performs discovery
    /// and readback first, never a second boot request.
    pub fn reconnect(&self, bench: &mut Host) -> Result<()> {
        if let Self::Serial { path, baud } = self {
            recovery::reopen(bench, || Ok(Box::new(UsbSerial::open(path, *baud)?)))?;
        }
        Ok(())
    }
    pub fn label(&self) -> String {
        match self {
            Self::Simulation => "离线模拟".into(),
            Self::Serial { path, baud } => format!("{} · {baud} Bd", path.display()),
        }
    }
    pub fn connect(&self, public_key: Option<&Path>) -> Result<Connection> {
        let anchor = public_key.map(TrustAnchor::from_file).transpose()?;
        let (channel, packages): (Box<dyn Transport>, Packages) = match self {
            Self::Simulation => {
                let (anchor, local) = if let Some(anchor) = anchor {
                    (anchor, None)
                } else {
                    // A fresh ephemeral key signs *only* this process's mock releases.
                    let mut seed = Zeroizing::new([0u8; 32]);
                    getrandom::fill(&mut seed[..])
                        .map_err(|_| Error::Update("无法生成模拟签名密钥"))?;
                    let key = SigningKey::from_bytes(&seed);
                    (TrustAnchor::new(key.verifying_key().to_bytes())?, Some(key))
                };
                (
                    Box::new(Loopback::new(anchor.bytes())),
                    Packages {
                        anchor: Some(anchor),
                        local,
                    },
                )
            }
            Self::Serial { path, baud } => (
                Box::new(UsbSerial::open(path, *baud)?),
                Packages {
                    anchor,
                    local: None,
                },
            ),
        };
        Ok(Connection {
            channel: self.clone(),
            // The gateway's own forwarded request deadline is 1.1 seconds.
            bench: Bench::with_timeout(
                channel,
                std::time::Duration::from_millis(if self.simulated() { 450 } else { 1500 }),
            ),
            packages,
        })
    }
}

pub type Host = Bench<Box<dyn Transport>>;
pub struct Connection {
    // Keep the original adapter choice bound to the session. Reboot recovery
    // must never guess a new USB path or replace the simulated device state.
    channel: Channel,
    pub bench: Host,
    pub packages: Packages,
}
impl Connection {
    pub fn simulated(&self) -> bool {
        self.channel.simulated()
    }
}

/// An unprovisioned serial connection has no path to a demo signing key.
pub struct Packages {
    anchor: Option<TrustAnchor>,
    local: Option<SigningKey>,
}
impl Packages {
    pub fn anchor(&self) -> Option<TrustAnchor> {
        self.anchor
    }
    pub fn demo_enabled(&self) -> bool {
        self.local.is_some()
    }
    pub fn file(&self, path: impl AsRef<Path>) -> Result<VerifiedRelease> {
        VerifiedRelease::load(
            path,
            self.anchor
                .ok_or(Error::Update("需要独立提供受信发布公钥 --public-key"))?,
        )
    }
    pub fn demo(&self, version: u32) -> Result<VerifiedRelease> {
        let key = self
            .local
            .as_ref()
            .ok_or(Error::Update("仅默认离线模拟支持示例固件"))?;
        // Include all escaped byte values and a final partial chunk.
        let image: Vec<_> = (0..=255).cycle().take(32768).collect();
        let bytes = sign(key, version, &image)?;
        VerifiedRelease::verify(&bytes, self.anchor.expect("simulated public key"))
    }
}
