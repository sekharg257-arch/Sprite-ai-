//! `sprite-core` — shared types, config, EventBus, TypedRegistry, and RTX/RAM telemetry.
//!
//! Synthesized from `OpenJarvis/rust/crates/openjarvis-core`, `OpenUltron`, and `DeskDive`.

pub mod config;
pub mod error;
pub mod events;
pub mod hardware;
pub mod registry;

pub use config::{load_settings, SpriteSettings};
pub use error::{SpriteError, SpriteResult};
pub use events::{EventBus, OrbState, SpriteEvent};
pub use hardware::{read_telemetry, HardwareTelemetry, ProcessInfo};
pub use registry::TypedRegistry;
