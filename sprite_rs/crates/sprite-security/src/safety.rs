//! Double-Esc KillSwitch & InputArbiter (adapted from `freefall/clients/core/src/safety.rs`).

pub const EVENT_TAG: i64 = 0x05C7_D1FE;

#[derive(Debug, Clone)]
pub struct KillSwitch {
    window_s: f64,
    last_escape: Option<f64>,
    reason: Option<String>,
}

impl Default for KillSwitch {
    fn default() -> Self {
        Self::new()
    }
}

impl KillSwitch {
    pub fn new() -> Self {
        Self {
            window_s: 1.0,
            last_escape: None,
            reason: None,
        }
    }

    pub fn stopped(&self) -> bool {
        self.reason.is_some()
    }

    pub fn reason(&self) -> Option<&str> {
        self.reason.as_deref()
    }

    pub fn on_escape(&mut self, t: f64) -> bool {
        if let Some(last) = self.last_escape {
            if t >= last && (t - last) <= self.window_s {
                self.trigger("Esc pressed twice");
                self.last_escape = None;
                return true;
            }
        }
        self.last_escape = Some(t);
        false
    }

    pub fn trigger(&mut self, why: &str) {
        if self.reason.is_none() {
            self.reason = Some(why.to_string());
        }
    }

    pub fn reset(&mut self) {
        self.reason = None;
        self.last_escape = None;
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum UserEventKind {
    KeyDown { escape: bool },
    MouseDown,
    Scroll,
    MouseMove,
}

#[derive(Debug, Clone, Copy)]
pub struct UserEvent {
    pub kind: UserEventKind,
    pub tag: i64,
    pub t: f64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Decision {
    Ignore,
    Interrupt,
    KillAll,
}

#[derive(Debug, Clone, Default)]
pub struct InputArbiter {
    pub kill: KillSwitch,
    moves: Vec<f64>,
}

impl InputArbiter {
    pub fn new() -> Self {
        Self {
            kill: KillSwitch::new(),
            moves: Vec::new(),
        }
    }

    pub fn observe(&mut self, e: UserEvent, agent_busy: bool) -> Decision {
        if e.tag == EVENT_TAG {
            return Decision::Ignore;
        }
        if let UserEventKind::KeyDown { escape: true } = e.kind {
            if self.kill.on_escape(e.t) {
                return Decision::KillAll;
            }
            return if agent_busy { Decision::Interrupt } else { Decision::Ignore };
        }
        if !agent_busy {
            return Decision::Ignore;
        }
        match e.kind {
            UserEventKind::KeyDown { .. } | UserEventKind::MouseDown | UserEventKind::Scroll => Decision::Interrupt,
            UserEventKind::MouseMove => {
                self.moves.retain(|t| e.t - t <= 0.25);
                self.moves.push(e.t);
                if self.moves.len() >= 3 {
                    Decision::Interrupt
                } else {
                    Decision::Ignore
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn double_esc_kills_but_agent_tagged_events_ignored() {
        let mut arb = InputArbiter::new();
        assert_eq!(arb.observe(UserEvent { kind: UserEventKind::KeyDown { escape: true }, tag: EVENT_TAG, t: 1.0 }, true), Decision::Ignore);
        assert_eq!(arb.observe(UserEvent { kind: UserEventKind::KeyDown { escape: true }, tag: 0, t: 1.0 }, true), Decision::Interrupt);
        assert_eq!(arb.observe(UserEvent { kind: UserEventKind::KeyDown { escape: true }, tag: 0, t: 1.4 }, true), Decision::KillAll);
        assert!(arb.kill.stopped());
        arb.kill.reset();
        assert!(!arb.kill.stopped());
    }
}
