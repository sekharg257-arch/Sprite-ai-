//! `sprite-security` — secret redaction, prompt-injection scanning, taint tracking, SSRF guard,
//! RiskTier HITL approvals with SHA-256 args binding, and double-Esc KillSwitch.
//!
//! Synthesized from `OpenJarvis/rust/crates/openjarvis-security` + `freefall/clients/core/src/safety.rs`.

pub mod approval;
pub mod safety;
pub mod scanner;
pub mod ssrf;

pub use approval::{ApprovalToken, RiskTier, ToolProposal};
pub use safety::{Decision, InputArbiter, KillSwitch, UserEvent, UserEventKind, EVENT_TAG};
pub use scanner::{detect_injection, redact_secrets, TaintLevel};
pub use ssrf::validate_external_url;
