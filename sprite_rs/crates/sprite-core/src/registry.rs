use std::collections::BTreeMap;
use std::sync::{Arc, RwLock};

/// Thread-safe generic component registry (adapted from OpenJarvis `RegistryBase<T>`).
#[derive(Clone)]
pub struct TypedRegistry<T> {
    inner: Arc<RwLock<BTreeMap<String, T>>>,
}

impl<T: Clone> TypedRegistry<T> {
    pub fn new() -> Self {
        Self {
            inner: Arc::new(RwLock::new(BTreeMap::new())),
        }
    }

    pub fn register(&self, key: impl Into<String>, value: T) {
        if let Ok(mut map) = self.inner.write() {
            map.insert(key.into().trim().to_ascii_lowercase(), value);
        }
    }

    pub fn get(&self, key: &str) -> Option<T> {
        let map = self.inner.read().ok()?;
        map.get(&key.trim().to_ascii_lowercase()).cloned()
    }

    pub fn contains(&self, key: &str) -> bool {
        self.inner
            .read()
            .map(|m| m.contains_key(&key.trim().to_ascii_lowercase()))
            .unwrap_or(false)
    }

    pub fn keys(&self) -> Vec<String> {
        self.inner
            .read()
            .map(|m| m.keys().cloned().collect())
            .unwrap_or_default()
    }

    pub fn len(&self) -> usize {
        self.inner.read().map(|m| m.len()).unwrap_or(0)
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

impl<T: Clone> Default for TypedRegistry<T> {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn registry_round_trip() {
        let reg = TypedRegistry::new();
        reg.register("Ollama", 42_u32);
        assert!(reg.contains("ollama"));
        assert_eq!(reg.get("OLLAMA"), Some(42));
        assert_eq!(reg.len(), 1);
    }
}
