//! Signed G1UP release files. Secrets are supplied only to offline packaging.
//! Neither a serial port nor a firmware package is an authority for a key.
use crate::{Error, Result};
use ed25519_dalek::{Signature, Signer, SigningKey, VerifyingKey};
use g1_wire::ota::{BOARD_ID, MANIFEST_LEN, MAX_IMAGE, Manifest};
use sha2::{Digest, Sha256};
use std::{fs::File, io::Read, path::Path, sync::Arc};

pub const MAX_PACKAGE: usize = MAX_IMAGE + MANIFEST_LEN;

#[derive(Clone, Copy)]
pub struct TrustAnchor(VerifyingKey);

impl TrustAnchor {
    pub fn new(bytes: [u8; 32]) -> Result<Self> {
        let key = VerifyingKey::from_bytes(&bytes).map_err(|_| Error::Update("公钥编码错误"))?;
        if key.is_weak() {
            return Err(Error::Update("拒绝弱公钥"));
        }
        Ok(Self(key))
    }
    pub fn from_file(path: impl AsRef<Path>) -> Result<Self> {
        Self::new(read_key(path)?)
    }
    pub fn bytes(self) -> [u8; 32] {
        self.0.to_bytes()
    }
}

/// Read one *regular* file through a bounded reader, including if the file
/// changes between metadata inspection and the read.
pub fn read_bounded(path: impl AsRef<Path>, limit: usize) -> Result<Vec<u8>> {
    let path = path.as_ref();
    if !path.is_file() {
        return Err(Error::Update("需要可读取的普通文件"));
    }
    let file = File::open(path).map_err(Error::File)?;
    let meta = file.metadata().map_err(Error::File)?;
    if !meta.is_file() || meta.len() > limit as u64 {
        return Err(Error::Update("文件超过大小上限或不是普通文件"));
    }
    let mut out = Vec::with_capacity(meta.len() as usize);
    file.take(limit as u64 + 1)
        .read_to_end(&mut out)
        .map_err(Error::File)?;
    if out.len() > limit {
        return Err(Error::Update("文件超过大小上限"));
    }
    Ok(out)
}

pub fn read_key(path: impl AsRef<Path>) -> Result<[u8; 32]> {
    let file = zeroize::Zeroizing::new(read_bounded(path, 66)?);
    if let Ok(raw) = file.as_slice().try_into() {
        return Ok(raw);
    }
    let trimmed = file.trim_ascii_end();
    if trimmed.len() != 64 || !trimmed.iter().all(u8::is_ascii_hexdigit) {
        return Err(Error::Update("密钥需要 32 个原始字节或 64 位十六进制文本"));
    }
    let mut out = [0; 32];
    for (byte, pair) in out.iter_mut().zip(trimmed.as_chunks::<2>().0) {
        *byte = u8::from_str_radix(std::str::from_utf8(pair).expect("ASCII checked"), 16)
            .expect("hex checked");
    }
    Ok(out)
}

pub fn hex(bytes: &[u8]) -> String {
    use std::fmt::Write;
    let mut text = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        write!(text, "{b:02x}").expect("string formatting");
    }
    text
}

/// Produces one immutable package with a signed target, version and image hash.
pub fn sign(key: &SigningKey, version: u32, image: &[u8]) -> Result<Vec<u8>> {
    if version == 0 || image.is_empty() || image.len() > MAX_IMAGE {
        return Err(Error::Update("版本或映像长度超限"));
    }
    let mut manifest = Manifest::new(
        BOARD_ID,
        version,
        image.len() as u32,
        Sha256::digest(image).into(),
        [0; 64],
    );
    manifest.signature = key.sign(&manifest.signing_bytes()).to_bytes();
    let mut bytes = Vec::with_capacity(MANIFEST_LEN + image.len());
    bytes.extend_from_slice(&manifest.encode());
    bytes.extend_from_slice(image);
    Ok(bytes)
}

/// Only a successful signature, length, digest and target check can create a release.
#[derive(Clone)]
pub struct VerifiedRelease {
    manifest: Manifest,
    image: Arc<[u8]>,
}
impl VerifiedRelease {
    pub fn load(path: impl AsRef<Path>, trusted: TrustAnchor) -> Result<Self> {
        Self::verify(&read_bounded(path, MAX_PACKAGE)?, trusted)
    }
    pub fn verify(bytes: &[u8], trusted: TrustAnchor) -> Result<Self> {
        if !(MANIFEST_LEN + 1..=MAX_PACKAGE).contains(&bytes.len()) {
            return Err(Error::Update("G1UP 文件长度超限或映像为空"));
        }
        let (header, image) = bytes.split_at(MANIFEST_LEN);
        let manifest = Manifest::decode(header)?;
        if manifest.board_id != BOARD_ID
            || manifest.version == 0
            || manifest.image_len as usize != image.len()
        {
            return Err(Error::Update("硬件、版本或映像长度错误"));
        }
        trusted
            .0
            .verify_strict(
                &manifest.signing_bytes(),
                &Signature::from_bytes(&manifest.signature),
            )
            .map_err(|_| Error::Update("签名不属于受信发布者，或元数据已损坏"))?;
        let digest: [u8; 32] = Sha256::digest(image).into();
        if digest != manifest.sha256 {
            return Err(Error::Update("映像摘要与签名清单不符"));
        }
        Ok(Self {
            manifest,
            image: image.into(),
        })
    }
    pub fn manifest(&self) -> Manifest {
        self.manifest
    }
    pub(crate) fn image(&self) -> &[u8] {
        &self.image
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn authenticated_release_is_exact_length_and_binds_content_and_metadata() {
        let signer = SigningKey::from_bytes(&[27; 32]);
        let anchor = TrustAnchor::new(signer.verifying_key().to_bytes()).unwrap();
        let good = sign(&signer, 2, &[0x25; 1024]).unwrap();
        let v = VerifiedRelease::verify(&good, anchor).unwrap();
        assert_eq!(v.image().len(), 1024);
        for at in [0, 5, 8, 13, 16, 56, 111, 112, good.len() - 1] {
            let mut bytes = good.clone();
            bytes[at] ^= 1;
            assert!(VerifiedRelease::verify(&bytes, anchor).is_err());
        }
        assert!(VerifiedRelease::verify(&good[..good.len() - 1], anchor).is_err());
        let mut extra = good.clone();
        extra.push(0);
        assert!(VerifiedRelease::verify(&extra, anchor).is_err());
        let other = SigningKey::from_bytes(&[28; 32]);
        assert!(
            VerifiedRelease::verify(
                &good,
                TrustAnchor::new(other.verifying_key().to_bytes()).unwrap()
            )
            .is_err()
        );
        assert!(TrustAnchor::new([0; 32]).is_err());
        assert!(sign(&signer, 0, &[1]).is_err());
        assert!(sign(&signer, 1, &[]).is_err());
        assert!(sign(&signer, 1, &vec![0; MAX_IMAGE + 1]).is_err());
    }
}
