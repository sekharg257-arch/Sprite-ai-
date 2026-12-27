use std::net::IpAddr;
use url::Url;

/// Reject non-HTTP(S) schemes and private/link-local/metadata SSRF destinations.
pub fn validate_external_url(raw: &str, allow_loopback: bool) -> Result<Url, String> {
    let parsed = Url::parse(raw.trim()).map_err(|e| format!("invalid url: {e}"))?;
    match parsed.scheme() {
        "https" => {}
        "http" => {
            if !allow_loopback {
                if let Some(host) = parsed.host_str() {
                    if host == "127.0.0.1" || host == "localhost" || host == "::1" {
                        return Err("loopback HTTP disallowed".to_string());
                    }
                }
            }
        }
        other => return Err(format!("disallowed scheme: {other}")),
    }
    let host = parsed.host_str().ok_or_else(|| "missing host".to_string())?;
    if !allow_loopback && (host.eq_ignore_ascii_case("localhost") || host == "169.254.169.254") {
        return Err(format!("blocked SSRF host: {host}"));
    }
    if let Ok(ip) = host.parse::<IpAddr>() {
        let blocked = match ip {
            IpAddr::V4(v4) => {
                v4.is_link_local()
                    || v4.is_multicast()
                    || v4.is_unspecified()
                    || (!allow_loopback && v4.is_loopback())
                    || v4.is_private()
            }
            IpAddr::V6(v6) => {
                v6.is_multicast() || v6.is_unspecified() || (!allow_loopback && v6.is_loopback())
            }
        };
        if blocked {
            return Err(format!("blocked SSRF IP: {ip}"));
        }
    }
    Ok(parsed)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn blocks_metadata_and_file_urls() {
        assert!(validate_external_url("file:///C:/Windows/win.ini", false).is_err());
        assert!(validate_external_url("http://169.254.169.254/latest/meta-data", false).is_err());
        assert!(validate_external_url("https://api.twring.com/mcp", false).is_ok());
        assert!(validate_external_url("http://127.0.0.1:11434/api/tags", true).is_ok());
    }
}
