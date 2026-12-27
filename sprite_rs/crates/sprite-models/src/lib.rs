//! `sprite-models` — native Windows DPAPI vault reader + multi-provider HTTP 429 failover router.

pub mod router;
pub mod vault;

pub use router::{ModelReply, ModelRouter, ServiceStatus};
pub use vault::VaultReader;
