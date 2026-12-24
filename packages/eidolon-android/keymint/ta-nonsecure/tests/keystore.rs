//! What keystore2 asks of the service from its start to an app's first key,
//! without binder: boot info, the shared secret, an AES-GCM key, an attested
//! EC key.
use kmr_ta::KeyMintTa;
use kmr_wire::{keymint::*, *};
use openssl::{hash::MessageDigest, sign::Verifier, x509::X509};

macro_rules! ask {
    ($ta:expr, $name:ident, $req:expr) => {{
        let req = PerformOpReq::$name($req).into_vec().unwrap();
        let rsp = PerformOpResponse::from_slice(&$ta.process(&req)).unwrap();
        assert_eq!(rsp.error_code, 0, stringify!($name));
        match rsp.rsp {
            Some(PerformOpRsp::$name(r)) => r,
            _ => panic!("another answer than {}", stringify!($name)),
        }
    }};
}

fn started() -> KeyMintTa {
    let mut ta = kmr_ta_nonsecure::build_ta();
    ask!(ta, SetBootInfo, SetBootInfoRequest {
        verified_boot_key: vec![0; 32],
        device_boot_locked: false,
        verified_boot_state: VerifiedBootState::Unverified as i32,
        verified_boot_hash: vec![0; 32],
        boot_patchlevel: 20261201,
    });
    ask!(ta, SetAttestationIds, SetAttestationIdsRequest { ids: Default::default() });
    ask!(ta, SetHalInfo, SetHalInfoRequest { os_version: 17, os_patchlevel: 202612, vendor_patchlevel: 20261201 });
    let own = ask!(ta, SharedSecretGetSharedSecretParameters, GetSharedSecretParametersRequest {}).ret;
    let check = ask!(ta, SharedSecretComputeSharedSecret, ComputeSharedSecretRequest { params: vec![own] }).ret;
    assert_eq!(check.len(), 32);
    ta
}

fn run(ta: &mut KeyMintTa, blob: &[u8], purpose: KeyPurpose, params: Vec<KeyParam>, input: &[u8]) -> (Vec<u8>, Vec<KeyParam>) {
    let op = ask!(ta, DeviceBegin, BeginRequest { purpose, key_blob: blob.to_vec(), params, auth_token: None }).ret;
    let out = ask!(ta, OperationFinish, FinishRequest {
        op_handle: op.op_handle,
        input: Some(input.to_vec()),
        signature: None,
        auth_token: None,
        timestamp_token: None,
        confirmation_token: None,
    }).ret;
    (out, op.params)
}

#[test]
fn aes_gcm_key() {
    let mut ta = started();
    let key = ask!(ta, DeviceGenerateKey, GenerateKeyRequest {
        key_params: vec![
            KeyParam::Algorithm(Algorithm::Aes),
            KeyParam::KeySize(KeySizeInBits(256)),
            KeyParam::BlockMode(BlockMode::Gcm),
            KeyParam::Padding(PaddingMode::None),
            KeyParam::MinMacLength(128),
            KeyParam::Purpose(KeyPurpose::Encrypt),
            KeyParam::Purpose(KeyPurpose::Decrypt),
            KeyParam::NoAuthRequired,
        ],
        attestation_key: None,
    }).ret;
    let mut params =
        vec![KeyParam::BlockMode(BlockMode::Gcm), KeyParam::Padding(PaddingMode::None), KeyParam::MacLength(128)];
    let (secret, nonce) = run(&mut ta, &key.key_blob, KeyPurpose::Encrypt, params.clone(), b"an app's secret");
    params.extend(nonce);
    assert_eq!(run(&mut ta, &key.key_blob, KeyPurpose::Decrypt, params, &secret).0, b"an app's secret");
}

#[test]
fn attested_ec_key() {
    let mut ta = started();
    let key = ask!(ta, DeviceGenerateKey, GenerateKeyRequest {
        key_params: vec![
            KeyParam::Algorithm(Algorithm::Ec),
            KeyParam::EcCurve(EcCurve::P256),
            KeyParam::Digest(Digest::Sha256),
            KeyParam::Purpose(KeyPurpose::Sign),
            KeyParam::NoAuthRequired,
            KeyParam::AttestationChallenge(b"challenge".to_vec()),
            KeyParam::AttestationApplicationId(b"app".to_vec()),
            KeyParam::CertificateNotBefore(DateTime { ms_since_epoch: 0 }),
            KeyParam::CertificateNotAfter(DateTime { ms_since_epoch: 2524608000000 }),
        ],
        attestation_key: None,
    }).ret;
    let chain: Vec<X509> = key
        .certificate_chain
        .iter()
        .map(|c| X509::from_der(&c.encoded_certificate).unwrap())
        .collect();
    assert!(chain.len() > 1);
    assert!(chain[0].verify(&chain[1].public_key().unwrap()).unwrap());
    let (signature, _) =
        run(&mut ta, &key.key_blob, KeyPurpose::Sign, vec![KeyParam::Digest(Digest::Sha256)], b"signed");
    let public = chain[0].public_key().unwrap();
    let mut v = Verifier::new(MessageDigest::sha256(), &public).unwrap();
    assert!(v.verify_oneshot(&signature, b"signed").unwrap());
}
