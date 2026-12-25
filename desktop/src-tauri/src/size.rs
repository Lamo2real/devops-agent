//! How large the text is, in percent. It is remembered on this computer.

use std::{fs, path::PathBuf};

use tauri::{AppHandle, Manager, Runtime, WebviewWindow};

const NORMAL: u32 = 100;
const SIZES: [u32; 10] = [75, 90, NORMAL, 110, 125, 150, 175, 200, 250, 300];

fn next(now: u32, item: &str) -> u32 {
    let next = match item {
        "larger" => SIZES.into_iter().find(|size| *size > now),
        "smaller" => SIZES.into_iter().rev().find(|size| *size < now),
        _ => Some(NORMAL),
    };
    next.unwrap_or(now)
}

fn read(text: &str) -> u32 {
    text.trim().parse().ok().filter(|size| SIZES.contains(size)).unwrap_or(NORMAL)
}

fn file<R: Runtime>(app: &AppHandle<R>) -> tauri::Result<PathBuf> {
    Ok(app.path().app_config_dir()?.join("text-size.txt"))
}

fn saved<R: Runtime>(app: &AppHandle<R>) -> u32 {
    file(app).ok().and_then(|file| fs::read_to_string(file).ok()).map_or(NORMAL, |text| read(&text))
}

/// `item` is the one of the menu: larger, smaller or normal.
pub fn change<R: Runtime>(app: &AppHandle<R>, item: &str) -> Result<(), Box<dyn std::error::Error>> {
    let file = file(app)?;
    fs::create_dir_all(file.parent().ok_or("no folder")?)?;
    Ok(fs::write(file, next(saved(app), item).to_string())?)
}

pub fn apply<R: Runtime>(app: &AppHandle<R>, window: &WebviewWindow<R>) {
    if let Err(e) = window.set_zoom(f64::from(saved(app)) / 100.0) {
        eprintln!("the text size could not be set: {e}");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn it_goes_up_and_down_in_steps_and_stops_at_the_ends() {
        assert_eq!((next(100, "larger"), next(100, "smaller"), next(250, "normal")), (110, 90, 100));
        assert_eq!((next(300, "larger"), next(75, "smaller")), (300, 75));
    }

    #[test]
    fn a_damaged_file_means_the_normal_size() {
        assert_eq!(read("150\n"), 150);
        for text in ["", "x", "0", "-50", "99999", "NaN"] {
            assert_eq!(read(text), NORMAL, "{text}");
        }
    }
}
