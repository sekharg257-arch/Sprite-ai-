use thiserror::Error;

#[derive(Debug, Error)]
pub enum SpriteError {
    #[error("config error: {0}")]
    Config(String),
    #[error("security policy blocked action: {0}")]
    SecurityBlocked(String),
    #[error("approval required for proposal {proposal_id}: {summary}")]
    ApprovalRequired { proposal_id: String, summary: String },
    #[error("invalid input: {0}")]
    InvalidInput(String),
    #[error("not found: {0}")]
    NotFound(String),
    #[error("rate limited: {0}")]
    RateLimited(String),
    #[error("provider error ({provider}): {message}")]
    Provider { provider: String, message: String },
    #[error("io error: {0}")]
    Io(#[from] std::io::Error),
    #[error("json error: {0}")]
    Json(#[from] serde_json::Error),
}

pub type SpriteResult<T> = Result<T, SpriteError>;
