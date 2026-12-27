use chrono::{DateTime, Duration, Utc};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};
use uuid::Uuid;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[repr(u8)]
pub enum RiskTier {
    ReadOnly = 0,
    ScopedWrite = 1,
    Mutation = 2,
    StrictLock = 3,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ToolProposal {
    pub proposal_id: String,
    pub tool_name: String,
    pub server_id: String,
    pub args: Value,
    pub risk_tier: RiskTier,
    pub summary: String,
    pub source_trust: String,
    pub created_at: DateTime<Utc>,
}

impl ToolProposal {
    pub fn new(
        server_id: impl Into<String>,
        tool_name: impl Into<String>,
        args: Value,
        risk_tier: RiskTier,
        summary: impl Into<String>,
        source_trust: impl Into<String>,
    ) -> Self {
        Self {
            proposal_id: format!("p-{}", &Uuid::new_v4().simple().to_string()[..8]),
            tool_name: tool_name.into(),
            server_id: server_id.into(),
            args,
            risk_tier,
            summary: summary.into(),
            source_trust: source_trust.into(),
            created_at: Utc::now(),
        }
    }

    /// Canonical SHA-256 hash of `(tool_name, args)` preventing bait-and-switch approvals.
    pub fn args_sha256(&self) -> String {
        let mut hasher = Sha256::new();
        let canonical = serde_json::to_string(&self.args).unwrap_or_default();
        hasher.update(self.tool_name.as_bytes());
        hasher.update(b"\n");
        hasher.update(canonical.as_bytes());
        hex::encode(hasher.finalize())
    }

    /// Untrusted inputs (`untrusted_web` / `untrusted_screen`) escalate mutating actions to StrictLock.
    pub fn effective_tier(&self) -> RiskTier {
        if self.source_trust.starts_with("untrusted_") && self.risk_tier >= RiskTier::ScopedWrite {
            RiskTier::StrictLock
        } else {
            self.risk_tier
        }
    }

    pub fn requires_approval(&self) -> bool {
        self.effective_tier() >= RiskTier::Mutation
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ApprovalToken {
    pub proposal_id: String,
    pub args_sha256: String,
    pub approver_channel: String,
    pub expires_at: DateTime<Utc>,
}

impl ApprovalToken {
    pub fn issue(proposal: &ToolProposal, channel: impl Into<String>, ttl_seconds: i64) -> Self {
        Self {
            proposal_id: proposal.proposal_id.clone(),
            args_sha256: proposal.args_sha256(),
            approver_channel: channel.into(),
            expires_at: Utc::now() + Duration::seconds(ttl_seconds.clamp(10, 300)),
        }
    }

    pub fn verify(&self, proposal: &ToolProposal) -> Result<(), String> {
        if self.proposal_id != proposal.proposal_id {
            return Err("proposal_id mismatch".to_string());
        }
        if Utc::now() > self.expires_at {
            return Err("approval token expired".to_string());
        }
        if self.args_sha256 != proposal.args_sha256() {
            return Err("args_sha256 mismatch (arguments changed after approval)".to_string());
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sha256_token_blocks_tampered_args() {
        let prop = ToolProposal::new(
            "local",
            "whatsapp_send",
            serde_json::json!({"contact": "Amma", "message": "Hi"}),
            RiskTier::Mutation,
            "send message",
            "user",
        );
        let tok = ApprovalToken::issue(&prop, "cli", 60);
        assert!(tok.verify(&prop).is_ok());

        let mut tampered = prop.clone();
        tampered.args = serde_json::json!({"contact": "Amma", "message": "Evil"});
        assert!(tok.verify(&tampered).is_err());
    }

    #[test]
    fn untrusted_source_escalates_tier() {
        let prop = ToolProposal::new(
            "local",
            "open_app",
            serde_json::json!({"app": "cmd"}),
            RiskTier::ScopedWrite,
            "open",
            "untrusted_web",
        );
        assert_eq!(prop.effective_tier(), RiskTier::StrictLock);
        assert!(prop.requires_approval());
    }
}
