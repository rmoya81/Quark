mod core;

use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{Arc, Mutex};

use tauri::{AppHandle, Manager, RunEvent, State, WebviewUrl, WebviewWindowBuilder, WindowEvent};

use crate::core::Cores;

/// A folder passed on the command line (`quark-desktop ~/code/app`) opens in the first window.
struct InitialWorkspace(Mutex<Option<String>>);

static WINDOWS: AtomicU32 = AtomicU32::new(1);

#[tauri::command]
fn initial_workspace(state: State<'_, InitialWorkspace>) -> Option<String> {
    state.0.lock().unwrap().take()
}

#[tauri::command]
fn new_window(app: AppHandle) -> Result<(), String> {
    let label = format!("window-{}", WINDOWS.fetch_add(1, Ordering::SeqCst));
    let builder = WebviewWindowBuilder::new(&app, label, WebviewUrl::App("index.html".into()))
        .title("Quark")
        .inner_size(1180.0, 780.0)
        .min_inner_size(720.0, 480.0);
    #[cfg(target_os = "macos")]
    let builder = builder
        .title_bar_style(tauri::TitleBarStyle::Overlay)
        .hidden_title(true);
    builder.build().map(|_| ()).map_err(|err| err.to_string())
}

fn folder_argument() -> Option<String> {
    let arg = std::env::args().skip(1).find(|a| !a.starts_with('-'))?;
    let path = std::fs::canonicalize(&arg).ok()?;
    path.is_dir().then(|| {
        let text = path.to_string_lossy().to_string();
        // canonicalize() gives \\?\C:\... on Windows; Python wants C:\...
        text.strip_prefix(r"\\?\").map(str::to_string).unwrap_or(text)
    })
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    // WebKitGTK's DMA-BUF renderer leaves the window blank on many GPU/driver/VM setups
    // (NVIDIA, Wayland, virtual displays); the plain renderer works everywhere.
    #[cfg(target_os = "linux")]
    if std::env::var_os("WEBKIT_DISABLE_DMABUF_RENDERER").is_none() {
        std::env::set_var("WEBKIT_DISABLE_DMABUF_RENDERER", "1");
    }
    core::prefetch_login_path();
    let cores = Arc::new(Cores::default());
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_window_state::Builder::default().build())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_process::init())
        .manage(cores.clone())
        .manage(InitialWorkspace(Mutex::new(folder_argument())))
        .invoke_handler(tauri::generate_handler![
            core::core_start,
            core::core_send,
            core::core_stop,
            initial_workspace,
            new_window
        ])
        .on_window_event(|window, event| {
            if let WindowEvent::Destroyed = event {
                window.state::<Arc<Cores>>().stop(window.label());
            }
        })
        .build(tauri::generate_context!())
        .expect("error while building the Quark app");

    app.run(move |_app, event| {
        if let RunEvent::Exit = event {
            cores.stop_all();
        }
    });
}
