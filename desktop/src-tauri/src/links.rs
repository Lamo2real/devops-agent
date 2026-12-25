//! Where a link in the Crew Room may go.

use url::Url;

#[derive(Debug, PartialEq)]
pub enum Go {
    /// A page of the Crew Room: in its own window.
    Stay,
    /// In the computer's own browser, or the authenticator app for the sign-in key.
    Outside,
    /// Nowhere.
    Refuse,
}

pub fn go(room: &Url, to: &Url) -> Go {
    match to.scheme() {
        "http" | "https" if to.origin() == room.origin() => Go::Stay,
        // otpauth: "Open in authenticator app" while a person sets up the second sign-in step.
        "http" | "https" | "otpauth" => Go::Outside,
        _ => Go::Refuse,
    }
}

/// Opens an address with the computer's own app for it.
pub fn open_outside(url: &Url) {
    #[cfg(not(target_os = "linux"))]
    let opened = open::that_detached(url.as_str());
    #[cfg(target_os = "linux")]
    let opened = open::commands(url.as_str())
        .into_iter()
        .map(|mut command| {
            leave_appimage(&mut command);
            command.stdin(std::process::Stdio::null());
            command.spawn().map(|mut child| {
                std::thread::spawn(move || child.wait());
            })
        })
        .find(Result::is_ok)
        .unwrap_or_else(|| Err(std::io::ErrorKind::NotFound.into()));
    if let Err(e) = opened {
        eprintln!("could not open a link outside the app: {e}");
    }
}

/// An AppImage points programs at the libraries it brings along. The browser needs its own.
#[cfg(target_os = "linux")]
fn leave_appimage(command: &mut std::process::Command) {
    let Some(inside) = std::env::var("APPDIR").ok().filter(|dir| !dir.is_empty()) else { return };
    for (name, value) in std::env::vars().filter(|(_, value)| value.contains(&inside)) {
        let rest: Vec<&str> = value.split(':').filter(|part| !part.contains(&inside)).collect();
        if rest.is_empty() {
            command.env_remove(name);
        } else {
            command.env(name, rest.join(":"));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_crew_room_stays_in_the_window() {
        let room = "https://crew.example.com/".parse().unwrap();
        for (to, expected) in [
            ("https://crew.example.com/#cases/42", Go::Stay),
            ("https://crew.example.com:443/icons/logo.svg", Go::Stay),
            ("http://crew.example.com/", Go::Outside),
            ("https://crew.example.com:8443/", Go::Outside),
            ("https://crew.example.com.evil.example/", Go::Outside),
            ("https://crew.example.com@evil.example/", Go::Outside),
            ("https://github.com/acme/app/pull/7", Go::Outside),
            ("otpauth://totp/Crew?secret=ABC", Go::Outside),
            ("blob:https://crew.example.com/1234", Go::Refuse),
            ("javascript:alert(1)", Go::Refuse),
            ("data:text/html,hello", Go::Refuse),
            ("file:///etc/passwd", Go::Refuse),
            ("about:blank", Go::Refuse),
            ("tauri://localhost/", Go::Refuse),
            ("ms-settings:privacy", Go::Refuse),
            ("mailto:someone@example.com", Go::Refuse),
        ] {
            assert_eq!(go(&room, &to.parse().unwrap()), expected, "{to}");
        }
    }
}
