use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tokio::sync::broadcast;
use uuid::Uuid;

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "UPPERCASE")]
pub enum OrbState {
    #[default]
    Idle,
    Listening,
    Thinking,
    Speaking,
    Executing,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SpriteEvent {
    pub id: String,
    pub event_type: String,
    pub orb_state: OrbState,
    pub message: String,
    pub data: Value,
    pub timestamp: DateTime<Utc>,
}

impl SpriteEvent {
    pub fn new(event_type: impl Into<String>, orb_state: OrbState, message: impl Into<String>, data: Value) -> Self {
        Self {
            id: Uuid::new_v4().to_string(),
            event_type: event_type.into(),
            orb_state,
            message: message.into(),
            data,
            timestamp: Utc::now(),
        }
    }
}

#[derive(Clone)]
pub struct EventBus {
    tx: broadcast::Sender<SpriteEvent>,
}

impl EventBus {
    pub fn new(capacity: usize) -> Self {
        let (tx, _rx) = broadcast::channel(capacity.max(16));
        Self { tx }
    }

    pub fn publish(&self, event: SpriteEvent) {
        let _ = self.tx.send(event);
    }

    pub fn subscribe(&self) -> broadcast::Receiver<SpriteEvent> {
        self.tx.subscribe()
    }
}

impl Default for EventBus {
    fn default() -> Self {
        Self::new(128)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn event_bus_broadcasts() {
        let bus = EventBus::new(16);
        let mut rx = bus.subscribe();
        bus.publish(SpriteEvent::new("test", OrbState::Thinking, "working", serde_json::json!({"n": 1})));
        let got = rx.recv().await.expect("event received");
        assert_eq!(got.event_type, "test");
        assert_eq!(got.orb_state, OrbState::Thinking);
    }
}
