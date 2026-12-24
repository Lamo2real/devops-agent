//! The address of the Crew Room, as a person types or pastes it.

use url::{Host, Url};

const TYPO: &str = "That doesn't look like a web address. Check it for typos.";

/// The Crew Room's address (scheme, host and port, nothing after it), or what is wrong in plain words.
pub fn read(typed: &str) -> Result<Url, String> {
    let around =
        |c: char| c.is_whitespace() || c.is_control() || "<>()[]\"'“”‘’`,;\u{200b}\u{200e}\u{200f}\u{feff}".contains(c);
    // "Our Crew Room: https://crew.example.com" has the address in it.
    let words: Vec<&str> = typed.split_whitespace().map(|w| w.trim_matches(around)).filter(|w| !w.is_empty()).collect();
    let text = match words.as_slice() {
        [] => return Err("Type or paste the address of your Crew Room first.".into()),
        [one] => one,
        many => many.iter().find(|w| w.contains("://")).ok_or(TYPO)?,
    }
    .trim_end_matches('.');

    let host_part = text.split(['/', '?', '#']).next().unwrap_or_default();
    if !text.contains("://") && host_part.contains('@') {
        return Err("That is an email address. The address of your Crew Room starts with https://".into());
    }
    let local = |host: &str| host == "localhost" || host.starts_with("localhost:");
    let full = if text.contains("://") {
        text.to_owned()
    } else if local(&host_part.to_lowercase()) {
        format!("http://{text}")
    } else {
        format!("https://{text}")
    };

    let mut url = Url::parse(&full).map_err(|_| TYPO)?;
    if !matches!(url.scheme(), "http" | "https") || !url.username().is_empty() || url.password().is_some() {
        return Err(TYPO.into());
    }
    match url.host() {
        Some(Host::Domain("localhost")) => {}
        Some(Host::Domain(name)) if !name.trim_end_matches('.').contains('.') => return Err(TYPO.into()),
        None => return Err(TYPO.into()),
        // Never an open connection: http:// becomes https://.
        Some(_) => url.set_scheme("https").map_err(|()| TYPO)?,
    }
    url.set_path("/");
    url.set_query(None);
    url.set_fragment(None);
    Ok(url)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn forgives_what_people_paste() {
        for typed in [
            "https://crew.example.com",
            "https://crew.example.com/",
            "  https://crew.example.com/#cases/42?x=1  ",
            "crew.example.com",
            "CREW.Example.com/some/page",
            "http://crew.example.com",
            "<https://crew.example.com>",
            "\"https://crew.example.com\",",
            "https://crew.example.com.",
            "Our Crew Room: https://crew.example.com/ (sign in there)",
            "\u{200b}https://crew.example.com\n",
        ] {
            assert_eq!(read(typed).map(String::from), Ok("https://crew.example.com/".into()), "{typed:?}");
        }
        assert_eq!(read("crew.example.com:8443/x").unwrap().as_str(), "https://crew.example.com:8443/");
    }

    #[test]
    fn only_localhost_may_be_http() {
        assert_eq!(read("http://localhost:8787/x").unwrap().as_str(), "http://localhost:8787/");
        assert_eq!(read("localhost:8787").unwrap().as_str(), "http://localhost:8787/");
        assert_eq!(read("https://localhost").unwrap().as_str(), "https://localhost/");
        for typed in ["http://localhost.example.com", "http://10.0.0.1", "http://127.0.0.1:80", "http://[::1]"] {
            assert_eq!(read(typed).unwrap().scheme(), "https", "{typed}");
        }
    }

    #[test]
    fn says_what_is_wrong() {
        assert!(read("  ").unwrap_err().contains("first"));
        assert!(read("me@example.com").unwrap_err().contains("email"));
        for typed in [
            "crew",
            "https//crew.example.com",
            "ttps://crew.example.com",
            "crew example com",
            "https://",
            "https://crew",
            "javascript:alert(1)",
            "file:///etc/passwd",
            "data:text/html,x",
            "https://me:secret@crew.example.com",
            "tauri://localhost",
            "https://crew..example.com:99999",
        ] {
            assert_eq!(read(typed).map(String::from), Err(TYPO.into()), "{typed:?}");
        }
    }
}
