fn main() {
    // Naming the commands puts them behind the permissions in capabilities/start.json.
    let commands = tauri_build::AppManifest::new().commands(&["start_view", "open_room"]);
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(commands)).expect("tauri-build failed");
}
