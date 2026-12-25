//! The Crew Room in its own window. The web app comes from the customer's own AWS; this shell
//! asks for its address, remembers it and opens it. The page from the internet can call nothing
//! here: see capabilities/start.json and the tests at the end.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod address;
mod check;
mod links;
mod size;

use std::{
    fs,
    path::PathBuf,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicU32, Ordering},
    },
    thread,
    time::Duration,
};

use links::{Go, go, open_outside};
use serde::Serialize;
use tauri::{
    AppHandle, Manager, Runtime, State, Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder, Wry,
    menu::{Menu, MenuBuilder, MenuItemBuilder, SubmenuBuilder},
    webview::{NewWindowResponse, PageLoadEvent},
};

const START: &str = "start";
const LICENCES: &str = "licences";

/// What the start page shows.
#[derive(Clone, Default, Serialize)]
struct View {
    address: String,
    /// Open the address right away: the app was started and knows it already.
    open: bool,
    problem: String,
}

#[derive(Default)]
struct Shell {
    view: Mutex<View>,
    room: Mutex<Option<Url>>,
    opened: AtomicU32,
    request: AtomicU32,
}

/// Opening a Crew Room takes seconds, and meanwhile the person may ask for something else. Only
/// the newest request may still change anything.
impl Shell {
    fn begin(&self) -> u32 {
        self.request.fetch_add(1, Ordering::SeqCst) + 1
    }

    fn is_newest(&self, request: u32) -> bool {
        self.request.load(Ordering::SeqCst) == request
    }
}

fn main() {
    let app = tauri::Builder::default();
    // A Mac has one menu for the app. Elsewhere each window gets its own (`build`).
    #[cfg(target_os = "macos")]
    let app = app.menu(menu);
    app.manage(Shell::default())
        .invoke_handler(tauri::generate_handler![start_view, open_room])
        .on_menu_event(|app, event| chosen(app, event.id().as_ref()))
        .setup(|app| {
            let address = saved(app.handle()).map(String::from).unwrap_or_default();
            show_start(app.handle(), View { open: !address.is_empty(), address, ..View::default() });
            Ok(())
        })
        .run(context())
        .expect("the app could not start");
}

/// An item of the menu.
fn chosen(app: &AppHandle, item: &str) {
    let app = app.clone();
    match item {
        "reload" => drop(tauri::async_runtime::spawn(reload(app))),
        // Windows can't make a window while it handles the menu, so these run beside it.
        "change" => drop(thread::spawn(move || {
            let address = saved(&app).map(String::from).unwrap_or_default();
            show_start(&app, View { address, ..View::default() });
        })),
        "licences" => drop(thread::spawn(move || show_licences(&app))),
        "larger" | "smaller" | "normal" => {
            if let Err(e) = size::change(&app, item) {
                eprintln!("the text size could not be saved: {e}");
            }
            thread::spawn(move || app.webview_windows().values().for_each(|window| size::apply(&app, window)));
        }
        "quit" => app.exit(0),
        _ => {}
    }
}

/// The menu's shortcuts, from size.js and on Windows keys.js. A page can do no more with it than
/// change the text size, reload or quit.
fn is_shortcut(app: &AppHandle, url: &Url) -> bool {
    let shortcut = url.scheme() == "crewroom"
        && (matches!(url.path(), "larger" | "smaller" | "normal")
            || cfg!(windows) && matches!(url.path(), "reload" | "quit"));
    if shortcut {
        chosen(app, url.path());
    }
    shortcut
}

// Once only: on a Mac each use adds the app's description to the program.
fn context<R: Runtime>() -> tauri::Context<R> {
    tauri::generate_context!()
}

fn menu<R: Runtime>(app: &AppHandle<R>) -> tauri::Result<Menu<R>> {
    let reload = MenuItemBuilder::with_id("reload", "Reload").accelerator("CmdOrCtrl+R").build(app)?;
    let change = MenuItemBuilder::with_id("change", "Change address…").build(app)?;
    let licences = MenuItemBuilder::with_id("licences", "Licences").build(app)?;
    // The + of the number pad is shown as a plain +. size.js takes the other + and =.
    let larger = MenuItemBuilder::with_id("larger", "Larger text").accelerator("CmdOrCtrl+NumpadAdd").build(app)?;
    let smaller = MenuItemBuilder::with_id("smaller", "Smaller text").accelerator("CmdOrCtrl+-").build(app)?;
    let normal = MenuItemBuilder::with_id("normal", "Normal text size").accelerator("CmdOrCtrl+0").build(app)?;
    #[cfg(target_os = "macos")]
    {
        // Copy, paste and the other shortcuts work on a Mac only when they are in the menu.
        let app_menu = SubmenuBuilder::new(app, "Crew Room")
            .about(None)
            .item(&licences)
            .separator()
            .item(&change)
            .separator()
            .hide()
            .hide_others()
            .show_all()
            .separator()
            .quit()
            .build()?;
        let edit =
            SubmenuBuilder::new(app, "Edit").undo().redo().separator().cut().copy().paste().select_all().build()?;
        let view = SubmenuBuilder::new(app, "View")
            .item(&reload)
            .separator()
            .items(&[&larger, &smaller, &normal])
            .separator()
            .fullscreen()
            .build()?;
        let window = SubmenuBuilder::new(app, "Window").minimize().maximize().separator().close_window().build()?;
        MenuBuilder::new(app).items(&[&app_menu, &edit, &view, &window]).build()
    }
    #[cfg(not(target_os = "macos"))]
    {
        let quit = MenuItemBuilder::with_id("quit", "Quit").accelerator("CmdOrCtrl+Q").build(app)?;
        let only = SubmenuBuilder::new(app, "Crew Room")
            .item(&reload)
            .item(&change)
            .separator()
            .items(&[&larger, &smaller, &normal])
            .separator()
            .item(&licences)
            .separator()
            .item(&quit)
            .build()?;
        MenuBuilder::new(app).item(&only).build()
    }
}

// ------------------------------------------------------------------- what the start page may call

#[tauri::command]
fn start_view(shell: State<'_, Shell>) -> View {
    shell.view.lock().unwrap().clone()
}

/// Checks the address, remembers it and opens the Crew Room. The error is shown on the page.
/// `agent` is the browser name the start page has, which is the normal one of this computer.
#[tauri::command]
async fn open_room(app: AppHandle, address: String, agent: String) -> Result<(), String> {
    let request = app.state::<Shell>().begin();
    let room = address::read(&address)?;
    let version = app.package_info().version.to_string();
    let answer = check::check(&room, &version).await;
    if !app.state::<Shell>().is_newest(request) {
        return Ok(());
    }
    answer?;
    if saved(&app).is_some_and(|before| before != room) {
        forget(&app).await;
        // That takes a moment too.
        if !app.state::<Shell>().is_newest(request) {
            return Ok(());
        }
    }
    if let Err(e) = save(&app, &room) {
        eprintln!("the address could not be saved: {e}"); // it is asked again at the next start
    }
    let old = rooms(&app);
    show_room(&app, &room, &user_agent(&agent, &version))
        .map_err(|e| format!("The window could not be opened. Close the app and start it again. ({e})"))?;
    *app.state::<Shell>().room.lock().unwrap() = Some(room);
    old.iter().chain(&app.get_webview_window(START)).for_each(|window| drop(window.destroy()));
    // When a window closes, Windows may bring another program to the front.
    if let Some(window) = rooms(&app).iter().find(|window| old.iter().all(|gone| gone.label() != window.label())) {
        drop(window.set_focus());
    }
    Ok(())
}

/// Another address: nothing of the Crew Room before it stays on this computer, above all not its
/// sign-in (session.js). Its window goes first, so that it can't write anything back.
async fn forget(app: &AppHandle) {
    rooms(app).iter().for_each(|window| drop(window.destroy()));
    if let Some(start) = app.get_webview_window(START) {
        if let Err(e) = start.clear_all_browsing_data() {
            eprintln!("the data of the address before could not be removed: {e}");
        }
        // The system doesn't say when it is done, and the new Crew Room must not lose what it saves.
        drop(tauri::async_runtime::spawn_blocking(|| thread::sleep(Duration::from_secs(1))).await);
    }
}

/// The browser's own name with the app's behind it. The web app looks for it.
fn user_agent(browser: &str, version: &str) -> String {
    let browser: String = browser.chars().filter(|c| matches!(c, ' '..='~')).take(500).collect();
    format!("{} CrewRoomApp/{version}", browser.trim()).trim_start().to_owned()
}

// ------------------------------------------------------------------- the address on this computer

fn address_file<R: Runtime>(app: &AppHandle<R>) -> tauri::Result<PathBuf> {
    Ok(app.path().app_config_dir()?.join("address.txt"))
}

fn saved<R: Runtime>(app: &AppHandle<R>) -> Option<Url> {
    address::read(&fs::read_to_string(address_file(app).ok()?).ok()?).ok()
}

fn save<R: Runtime>(app: &AppHandle<R>, room: &Url) -> Result<(), Box<dyn std::error::Error>> {
    let file = address_file(app)?;
    fs::create_dir_all(file.parent().ok_or("no folder")?)?;
    Ok(fs::write(file, room.as_str())?)
}

// ------------------------------------------------------------------- windows

/// A page that is part of the app stays in its window; its links open in the browser.
fn own_page(app: &AppHandle, url: &Url) -> bool {
    if is_shortcut(app, url) {
        return false;
    }
    let own = url.scheme() == "tauri" || (url.scheme() == "http" && url.host_str() == Some("tauri.localhost"));
    if !own && matches!(url.scheme(), "http" | "https") {
        open_outside(url);
    }
    own
}

/// On Linux a menu that windows share is missing from the ones that open after another has closed.
fn build(app: &AppHandle, window: WebviewWindowBuilder<'_, Wry, AppHandle>) -> tauri::Result<()> {
    #[cfg(not(target_os = "macos"))]
    let window = window.menu(menu(app)?);
    #[cfg(target_os = "macos")]
    let _ = app;
    // The switch is for Ctrl with the wheel, and for two fingers.
    #[cfg(windows)]
    let window = window.initialization_script(include_str!("keys.js")).zoom_hotkeys_enabled(true);
    let window = window.initialization_script(include_str!("size.js")).build()?;
    size::apply(app, &window);
    Ok(())
}

fn show_start(app: &AppHandle, view: View) {
    let shell = app.state::<Shell>();
    shell.begin(); // an opening that still runs would close this page
    *shell.view.lock().unwrap() = view;
    let shown = match app.get_webview_window(START) {
        Some(window) => window.reload().and_then(|()| window.set_focus()),
        None => build(
            app,
            WebviewWindowBuilder::new(app, START, WebviewUrl::App("index.html".into()))
                .title("Crew Room")
                .inner_size(560.0, 640.0)
                .min_inner_size(380.0, 480.0)
                .center()
                .on_navigation({
                    let app = app.clone();
                    move |to| own_page(&app, to)
                })
                .on_new_window(|_, _| NewWindowResponse::Deny),
        ),
    };
    if let Err(e) = shown {
        eprintln!("the start page could not be shown: {e}");
    }
}

fn show_licences(app: &AppHandle) {
    let shown = match app.get_webview_window(LICENCES) {
        Some(window) => window.set_focus(),
        None => build(
            app,
            WebviewWindowBuilder::new(app, LICENCES, WebviewUrl::App("licences.html".into()))
                .title("Licences")
                .inner_size(760.0, 720.0)
                .on_navigation({
                    let app = app.clone();
                    move |to| own_page(&app, to)
                })
                .on_new_window(|_, _| NewWindowResponse::Deny),
        ),
    };
    if let Err(e) = shown {
        eprintln!("the licences could not be shown: {e}");
    }
}

fn is_room(label: &str) -> bool {
    label.starts_with("room-")
}

fn rooms(app: &AppHandle) -> Vec<WebviewWindow> {
    app.webview_windows().into_iter().filter(|(label, _)| is_room(label)).map(|(_, window)| window).collect()
}

fn show_room(app: &AppHandle, room: &Url, agent: &str) -> tauri::Result<()> {
    // A new name each time: the window before it may still be closing.
    let label = format!("room-{}", app.state::<Shell>().opened.fetch_add(1, Ordering::Relaxed));
    let loaded = Arc::new(AtomicBool::new(false));
    let builder = WebviewWindowBuilder::new(app, &label, WebviewUrl::External(room.clone()))
        .title("Crew Room")
        .inner_size(1280.0, 860.0)
        .min_inner_size(380.0, 520.0)
        .prevent_overflow()
        .center()
        .user_agent(agent)
        // Tauri would keep every dropped file for itself. Help takes them, with the page's own events.
        .disable_drag_drop_handler()
        .initialization_script(include_str!("session.js"))
        .on_navigation({
            let (app, room) = (app.clone(), room.clone());
            move |to| match go(&room, to) {
                Go::Stay => true,
                Go::Outside => {
                    open_outside(to);
                    false
                }
                Go::Refuse => {
                    is_shortcut(&app, to);
                    false
                }
            }
        })
        // target="_blank" and window.open: never a second window.
        .on_new_window({
            let (app, label, room) = (app.clone(), label.clone(), room.clone());
            move |to, _| {
                match go(&room, &to) {
                    Go::Stay => {
                        let window = app.get_webview_window(&label);
                        thread::spawn(move || window.map(|w| w.navigate(to)));
                    }
                    Go::Outside => open_outside(&to),
                    Go::Refuse => {}
                }
                NewWindowResponse::Deny
            }
        })
        .on_page_load({
            let loaded = loaded.clone();
            move |_, page| {
                if page.event() == PageLoadEvent::Finished {
                    loaded.store(true, Ordering::Relaxed);
                }
            }
        });
    build(app, builder)?;

    // Never a blank window: if the page does not come, say so and offer to try again.
    let (app, room) = (app.clone(), room.clone());
    thread::spawn(move || {
        thread::sleep(Duration::from_secs(30));
        if !loaded.load(Ordering::Relaxed) {
            back_to_start(
                &app,
                &label,
                &room,
                "Your Crew Room did not open. Check your internet connection, then try again.".into(),
            );
        }
    });
    Ok(())
}

/// The window `label` failed. This is known only seconds later: another Crew Room may be open by then,
/// or the person is already typing another address on the start page, which then stays as it is.
fn back_to_start(app: &AppHandle, label: &str, room: &Url, problem: String) {
    let Some(old) = app.get_webview_window(label) else { return };
    if app.get_webview_window(START).is_none() {
        show_start(app, View { address: room.to_string(), open: false, problem });
    }
    drop(old.destroy());
}

/// Asks first whether the Crew Room answers: a page that can't be reached would leave a blank window.
async fn reload(app: AppHandle) {
    let Some(window) = rooms(&app).pop() else {
        if let Some(start) = app.get_webview_window(START) {
            app.state::<Shell>().begin(); // the page starts again, and so does its opening
            drop(start.reload());
        }
        return;
    };
    let Some(room) = app.state::<Shell>().room.lock().unwrap().clone() else { return };
    match check::check(&room, &app.package_info().version.to_string()).await {
        Ok(()) => drop(window.reload()),
        Err(problem) => drop(thread::spawn(move || back_to_start(&app, window.label(), &room, problem))),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tauri::{
        ipc::{CallbackFn, InvokeBody},
        test::{INVOKE_KEY, MockRuntime, get_ipc_response, mock_builder},
        webview::InvokeRequest,
    };

    #[test]
    fn the_app_adds_its_name_to_the_browsers() {
        assert_eq!(
            user_agent("Mozilla/5.0 (X11) Safari/605.1.15", "1.2.3"),
            "Mozilla/5.0 (X11) Safari/605.1.15 CrewRoomApp/1.2.3"
        );
        assert_eq!(user_agent("a\r\nX: b\u{e9}", "1.2.3"), "aX: b CrewRoomApp/1.2.3");
        assert_eq!(user_agent("", "1.2.3"), "CrewRoomApp/1.2.3");
    }

    #[test]
    fn only_the_newest_request_is_still_wanted() {
        let shell = Shell::default();
        let slow = shell.begin();
        assert!(shell.is_newest(slow));
        let newer = shell.begin(); // Change address, or another address
        assert!(!shell.is_newest(slow) && shell.is_newest(newer));
    }

    #[test]
    fn only_the_start_window_has_permissions_and_no_address_has() {
        let file: serde_json::Value = serde_json::from_str(include_str!("../capabilities/start.json")).unwrap();
        assert_eq!(file["windows"], serde_json::json!([START]));
        assert_eq!(file["permissions"], serde_json::json!(["allow-start-view", "allow-open-room"]));
        assert!(file.get("remote").is_none() && file.get("webviews").is_none());
        assert_eq!(fs::read_dir("capabilities").unwrap().count(), 1);
        let app = context::<MockRuntime>();
        assert_eq!(
            serde_json::to_value(&app.config().app.security.capabilities).unwrap(),
            serde_json::json!(["start"])
        );
        assert!(!app.config().app.with_global_tauri);
        assert!(!is_room(START) && !is_room(LICENCES));
    }

    /// The real permissions of the app, with a handler that says when it was reached.
    #[test]
    fn a_page_from_the_internet_reaches_no_command() {
        let app = mock_builder()
            .invoke_handler(|invoke| {
                invoke.resolver.resolve("reached");
                true
            })
            .build(context())
            .unwrap();
        let ask = |label: &str, from: &str, cmd: &str| {
            let window = app
                .get_webview_window(label)
                .unwrap_or_else(|| WebviewWindowBuilder::new(&app, label, WebviewUrl::default()).build().unwrap());
            get_ipc_response(
                &window,
                InvokeRequest {
                    cmd: cmd.into(),
                    callback: CallbackFn(0),
                    error: CallbackFn(1),
                    url: from.parse().unwrap(),
                    body: InvokeBody::default(),
                    headers: Default::default(),
                    invoke_key: INVOKE_KEY.into(),
                },
            )
            .is_ok()
        };
        let own = if cfg!(windows) { "http://tauri.localhost/" } else { "tauri://localhost/" };
        for cmd in ["start_view", "open_room"] {
            assert!(ask(START, own, cmd), "the start page needs {cmd}");
            for from in ["https://crew.example.com/", "http://localhost:8787/"] {
                assert!(!ask("room-0", from, cmd) && !ask(START, from, cmd), "{cmd} from {from}");
            }
            assert!(!ask("room-0", own, cmd) && !ask(LICENCES, own, cmd));
        }
        for cmd in
            ["plugin:event|listen", "plugin:window|close", "plugin:webview|create_webview_window", "plugin:app|version"]
        {
            assert!(!ask("room-0", "https://crew.example.com/", cmd) && !ask(START, own, cmd), "{cmd}");
        }
    }
}
