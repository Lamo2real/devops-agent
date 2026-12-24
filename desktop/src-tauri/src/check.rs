//! Is there really a Crew Room at this address? Asked before a window opens on it.

use std::{error::Error, net::UdpSocket, time::Duration};

use url::{Host, Url};

const LARGEST: usize = 64 * 1024;

/// Reads the public /api/config of the Crew Room. The error is what the person sees.
pub async fn check(room: &Url, version: &str) -> Result<(), String> {
    check_within(room, version, Duration::from_secs(10)).await
}

async fn check_within(room: &Url, version: &str, limit: Duration) -> Result<(), String> {
    let host = room.host_str().unwrap_or_default();
    match ask(room, version, limit).await {
        Ok((200, body)) if is_config(&body) => Ok(()),
        Ok((429 | 500..=599, _)) => Err("Your Crew Room can't answer just now. Try again in a minute.".into()),
        Ok(_) => Err(format!(
            "There is no Crew Room at {host}. Check the address for typos, or ask the person who set it up."
        )),
        Err(e) => Err(explain(&e, host, room.host() == Some(Host::Domain("localhost")) || online())),
    }
}

async fn ask(room: &Url, version: &str, limit: Duration) -> reqwest::Result<(u16, Vec<u8>)> {
    let client = reqwest::Client::builder()
        .timeout(limit)
        .redirect(reqwest::redirect::Policy::none())
        .user_agent(format!("CrewRoomApp/{version}"))
        .build()?;
    let mut answer = client.get(format!("{room}api/config")).send().await?;
    let mut body = Vec::new();
    while let Some(part) = answer.chunk().await? {
        body.extend_from_slice(&part);
        if body.len() > LARGEST {
            break;
        }
    }
    Ok((answer.status().as_u16(), body))
}

/// What every Crew Room answers: the region and the sign-in client, both filled in.
fn is_config(body: &[u8]) -> bool {
    let Ok(config) = serde_json::from_slice::<serde_json::Value>(body) else { return false };
    ["region", "clientId"].iter().all(|key| config[key].as_str().is_some_and(|value| !value.is_empty()))
}

/// Whether this computer has a way to the internet. Nothing is sent: the system only looks up the
/// route, here to addresses that are reserved for documentation.
fn online() -> bool {
    [("0.0.0.0:0", "192.0.2.1:9"), ("[::]:0", "[2001:db8::1]:9")]
        .iter()
        .any(|(from, to)| UdpSocket::bind(from).and_then(|socket| socket.connect(to)).is_ok())
}

fn explain(error: &reqwest::Error, host: &str, online: bool) -> String {
    let mut why = String::new();
    let mut cause: Option<&dyn Error> = Some(error);
    while let Some(e) = cause {
        why += &format!("{e} ").to_lowercase();
        cause = e.source();
    }
    if !online {
        "You are not connected to the internet. Connect, then try again.".into()
    } else if error.is_timeout() {
        format!("{host} did not answer. Check your internet connection, then try again.")
    } else if why.contains("dns") {
        format!("We couldn't find {host}. Check the address for typos, and check your internet connection.")
    } else if why.contains("certificate") {
        format!("The connection to {host} is not safe, so it was not opened. Ask the person who set up your Crew Room.")
    } else {
        format!("We couldn't reach {host}. Check the address and your internet connection, then try again.")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        io::{Read, Write},
        net::TcpListener,
        thread,
    };

    const CONFIG: &str = r#"{"region":"eu-north-1","clientId":"abc123","project":"crew"}"#;

    /// Answers one request and says what was asked.
    fn answer(status: &str, body: &str) -> (Url, thread::JoinHandle<String>) {
        let server = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://127.0.0.1:{}/", server.local_addr().unwrap().port()).parse().unwrap();
        let reply = format!("HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len());
        let asked = thread::spawn(move || {
            let (mut stream, _) = server.accept().unwrap();
            let mut buffer = [0; 4096];
            let n = stream.read(&mut buffer).unwrap();
            stream.write_all(reply.as_bytes()).unwrap();
            String::from_utf8_lossy(&buffer[..n]).into_owned()
        });
        (url, asked)
    }

    fn run(room: &Url) -> Result<(), String> {
        tauri::async_runtime::block_on(check_within(room, "1.2.3", Duration::from_secs(2)))
    }

    #[test]
    fn accepts_a_crew_room() {
        let (url, asked) = answer("200 OK", CONFIG);
        assert_eq!(run(&url), Ok(()));
        let asked = asked.join().unwrap().to_lowercase();
        assert!(asked.starts_with("get /api/config http/1.1") && asked.contains("user-agent: crewroomapp/1.2.3"));
    }

    #[test]
    fn refuses_everything_else() {
        let big = format!(r#"{{"region":"a","clientId":"b","x":"{}"}}"#, "x".repeat(2 * LARGEST));
        for (status, body) in [
            ("200 OK", "<html>hello</html>"),
            ("200 OK", "[]"),
            ("200 OK", r#"{"region":"eu-north-1"}"#),
            ("200 OK", r#"{"region":"eu-north-1","clientId":""}"#),
            ("200 OK", &big),
            ("404 Not Found", CONFIG),
            ("302 Found\r\nLocation: /elsewhere", ""),
        ] {
            assert!(
                run(&answer(status, body).0).unwrap_err().contains("There is no Crew Room at"),
                "{status} {body:.40}"
            );
        }
        assert!(run(&answer("503 Service Unavailable", "").0).unwrap_err().contains("in a minute"));
    }

    #[test]
    fn says_when_nothing_answers() {
        // Accepts the connection and stays silent.
        let silent = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://127.0.0.1:{}/", silent.local_addr().unwrap().port()).parse().unwrap();
        let slow = tauri::async_runtime::block_on(check_within(&url, "0", Duration::from_millis(200))).unwrap_err();
        assert!(slow.contains("did not answer") || slow.contains("not connected"), "{slow}");
        drop(silent);
        let gone = run(&url).unwrap_err();
        assert!(gone.contains("couldn't reach") || gone.contains("not connected"), "{gone}");
    }

    #[test]
    fn tells_a_typo_from_no_internet() {
        let error = tauri::async_runtime::block_on(ask(
            &"https://no-such-host.invalid/".parse().unwrap(),
            "0",
            Duration::from_secs(10),
        ))
        .unwrap_err();
        assert!(
            explain(&error, "no-such-host.invalid", true).contains("couldn't find no-such-host.invalid"),
            "{error:?}"
        );
        assert!(explain(&error, "no-such-host.invalid", false).contains("not connected"));
    }
}
