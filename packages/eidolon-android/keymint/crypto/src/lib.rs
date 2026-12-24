//! kmr-crypto-boring as AOSP's service expects to see it.
//!
//! AOSP compiles three parts of that crate under Soong alone, because they
//! call BoringSSL, which cargo does not have: AES-CMAC, ML-DSA and the
//! `implementation()` that puts everything together. The rest works over
//! OpenSSL as it is. Here are the missing ones:
//!
//! - AES-CMAC over OpenSSL. ISharedSecret derives its key with it, so
//!   keystore2 does not start without it.
//! - ML-DSA answers "unimplemented": post-quantum keys are new in KeyMint 5
//!   and no app may count on them.
//!
//! X25519 key agreement is also Soong's alone and is refused by the crate.
pub use upstream::*;

use kmr_common::{
    crypto::{self, aes::Key, AccumulatingOperation, OpaqueOr},
    explicit, km_err, Error,
};
use openssl::{error::ErrorStack, pkey::PKey, sign::Signer};
use upstream::{aes::BoringAes, des::BoringDes, ec::BoringEc, eq::BoringEq, hmac::BoringHmac, rsa::BoringRsa,
               sha256::BoringSha256};

pub fn implementation(
    rng: Box<dyn crypto::Rng>,
    clock: Box<dyn crypto::MonotonicClock>,
) -> crypto::Implementation {
    crypto::Implementation {
        rng,
        clock: Some(clock),
        compare: Box::new(BoringEq),
        aes: Box::new(BoringAes),
        des: Box::new(BoringDes),
        hmac: Box::new(BoringHmac),
        rsa: Box::<BoringRsa>::default(),
        ec: Box::<BoringEc>::default(),
        ckdf: Box::new(AesCmac),
        hkdf: Box::new(BoringHmac),
        sha256: Box::new(BoringSha256),
        mldsa: Box::new(crypto::NoOpMlDsa),
    }
}

pub struct AesCmac;

impl crypto::AesCmac for AesCmac {
    fn begin(&self, key: OpaqueOr<Key>) -> Result<Box<dyn AccumulatingOperation>, Error> {
        Ok(Box::new(AesCmacOperation { key: explicit!(key)?, data: Vec::new() }))
    }
}

/// The input is only the few hundred bytes of a key derivation, so it is
/// collected and signed at the end.
struct AesCmacOperation {
    key: Key,
    data: Vec<u8>,
}

impl AesCmacOperation {
    fn mac(&self) -> Result<Vec<u8>, ErrorStack> {
        let (cipher, key) = match &self.key {
            Key::Aes128(k) => (openssl::symm::Cipher::aes_128_cbc(), &k[..]),
            Key::Aes192(k) => (openssl::symm::Cipher::aes_192_cbc(), &k[..]),
            Key::Aes256(k) => (openssl::symm::Cipher::aes_256_cbc(), &k[..]),
        };
        let key = PKey::cmac(&cipher, key)?;
        Signer::new_without_digest(&key)?.sign_oneshot_to_vec(&self.data)
    }
}

impl AccumulatingOperation for AesCmacOperation {
    fn update(&mut self, data: &[u8]) -> Result<(), Error> {
        self.data.extend_from_slice(data);
        Ok(())
    }

    fn finish(self: Box<Self>) -> Result<Vec<u8>, Error> {
        self.mac().map_err(|e| km_err!(BoringSslError, "AES-CMAC: {}", e))
    }
}
