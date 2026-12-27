use base64::Engine;
use std::path::{Path, PathBuf};
use zeroize::Zeroizing;

const DEV_PREFIX: &[u8] = b"DEV_ONLY:";

/// Reads Windows DPAPI `.dpapi` blobs created by Python `DpapiVault` directly in native Rust!
#[derive(Clone)]
pub struct VaultReader {
    vault_dir: PathBuf,
}

impl VaultReader {
    pub fn new(vault_dir: impl Into<PathBuf>) -> Self {
        Self {
            vault_dir: vault_dir.into(),
        }
    }

    pub fn get_secret(&self, key_name: &str) -> Option<Zeroizing<String>> {
        let clean = key_name.trim().to_ascii_uppercase();
        let path = self.vault_dir.join(format!("{clean}.dpapi"));
        if path.is_file() {
            if let Ok(bytes) = std::fs::read(&path) {
                if let Some(plain) = unprotect(&bytes) {
                    let s = plain.trim().to_string();
                    if !s.is_empty() {
                        return Some(Zeroizing::new(s));
                    }
                }
            }
        }
        std::env::var(&clean)
            .ok()
            .map(|v| v.trim().to_string())
            .filter(|v| !v.is_empty())
            .map(Zeroizing::new)
    }

    pub fn key_pool(&self, base_name: &str, aliases: &[&str]) -> Vec<Zeroizing<String>> {
        let mut names = vec![base_name.to_string()];
        for a in aliases {
            names.push((*a).to_string());
        }
        for i in 2..=9 {
            names.push(format!("{base_name}_{i}"));
        }
        let mut out: Vec<Zeroizing<String>> = Vec::new();
        for name in names {
            if let Some(raw) = self.get_secret(&name) {
                for part in raw.split(',') {
                    let trimmed = part.trim();
                    if !trimmed.is_empty() && !out.iter().any(|x| x.as_str() == trimmed) {
                        out.push(Zeroizing::new(trimmed.to_string()));
                    }
                }
            }
        }
        out
    }

    pub fn vault_dir(&self) -> &Path {
        &self.vault_dir
    }
}

fn unprotect(blob: &[u8]) -> Option<String> {
    if let Some(rest) = blob.strip_prefix(DEV_PREFIX) {
        let decoded = base64::engine::general_purpose::STANDARD.decode(rest).ok()?;
        return String::from_utf8(decoded).ok();
    }
    unprotect_dpapi_os(blob)
}

#[cfg(windows)]
fn unprotect_dpapi_os(blob: &[u8]) -> Option<String> {
    use windows_sys::Win32::Foundation::LocalFree;
    use windows_sys::Win32::Security::Cryptography::{CryptUnprotectData, CRYPT_INTEGER_BLOB};

    if blob.is_empty() {
        return None;
    }
    let in_blob = CRYPT_INTEGER_BLOB {
        cbData: blob.len() as u32,
        pbData: blob.as_ptr() as *mut u8,
    };
    let mut out_blob = CRYPT_INTEGER_BLOB {
        cbData: 0,
        pbData: std::ptr::null_mut(),
    };
    let ok = unsafe {
        CryptUnprotectData(
            &in_blob,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            0,
            &mut out_blob,
        )
    };
    if ok == 0 || out_blob.pbData.is_null() {
        return None;
    }
    let bytes = unsafe { std::slice::from_raw_parts(out_blob.pbData, out_blob.cbData as usize).to_vec() };
    unsafe {
        LocalFree(out_blob.pbData as _);
    }
    String::from_utf8(bytes).ok()
}

#[cfg(not(windows))]
fn unprotect_dpapi_os(_blob: &[u8]) -> Option<String> {
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_dev_only_blob_and_splits_pool() {
        let dir = std::env::temp_dir().join(format!("sprite_vault_test_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).expect("mkdir");
        let enc = base64::engine::general_purpose::STANDARD.encode("alpha, beta , alpha");
        std::fs::write(dir.join("TEST_POOL.dpapi"), format!("DEV_ONLY:{enc}")).expect("write");
        let vault = VaultReader::new(&dir);
        let pool = vault.key_pool("TEST_POOL", &[]);
        assert_eq!(pool.len(), 2);
        assert_eq!(pool[0].as_str(), "alpha");
        assert_eq!(pool[1].as_str(), "beta");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
