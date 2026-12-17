use base64::{engine::general_purpose::STANDARD, Engine};
use serde_json::{json, Value};
use sha2::{Digest, Sha512};
pub const DEFAULT_SPIN_COUNT: u32 = 100_000;
pub const MAX_SPIN_COUNT: u32 = 10_000_000;
pub fn hash_protection_password(password: &Value, spin_count: &Value) -> Result<Value, String> {
    let password = password.as_str().ok_or("password must be a string")?;
    let count = spin_count.as_i64().ok_or("spinCount must be an integer")?;
    if !(0..=MAX_SPIN_COUNT as i64).contains(&count) {
        return Err(format!("spinCount must be between 0 and {MAX_SPIN_COUNT}"));
    }
    let mut salt = [0u8; 16];
    use rand::TryRngCore;
    rand::rngs::OsRng
        .try_fill_bytes(&mut salt)
        .map_err(|e| e.to_string())?;
    let mut h = Sha512::new()
        .chain_update(salt)
        .chain_update(
            password
                .encode_utf16()
                .flat_map(u16::to_le_bytes)
                .collect::<Vec<_>>(),
        )
        .finalize();
    for i in 0..count as u32 {
        h = Sha512::new()
            .chain_update(h)
            .chain_update(i.to_le_bytes())
            .finalize()
    }
    Ok(
        json!({"hash":STANDARD.encode(h),"salt":STANDARD.encode(salt),"spinCount":count,"algorithmSid":14}),
    )
}
