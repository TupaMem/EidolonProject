//! AOSP's own checks of the crypto traits (its boringssl/src/tests.rs),
//! over the OpenSSL that goes into the binary.
use kmr_crypto_boring::*;

#[test]
fn eq() {
    kmr_tests::test_eq(eq::BoringEq);
}
#[test]
fn rng() {
    kmr_tests::test_rng(&mut rng::BoringRng);
}
#[test]
fn hkdf() {
    kmr_tests::test_hkdf(hmac::BoringHmac);
}
#[test]
fn hmac() {
    kmr_tests::test_hmac(hmac::BoringHmac);
}
#[test]
fn aes_cmac() {
    kmr_tests::test_aes_cmac(AesCmac);
}
#[test]
fn ckdf() {
    kmr_tests::test_ckdf(AesCmac);
}
#[test]
fn aes_gcm() {
    kmr_tests::test_aes_gcm(aes::BoringAes);
}
#[test]
fn des() {
    kmr_tests::test_des(des::BoringDes);
}
#[test]
fn sha256() {
    kmr_tests::test_sha256(sha256::BoringSha256);
}
