//! Runs the Python agent core (`quark serve`) for each window and relays its JSON lines.
//!
//! Every window gets its own core process, started for the folder it opens. Lines the core
//! writes to stdout reach that window as `core://line` events; `core_send` writes a line to
//! its stdin. When a core exits, the window gets `core://exit` with the end of its stderr.

use std::collections::{HashMap, VecDeque};
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::thread;
use std::time::{Duration, Instant};

use serde::Serialize;
use tauri::{AppHandle, Emitter, Manager, Runtime, State, WebviewWindow};

const STDERR_TAIL_LINES: usize = 80;

struct CoreProcess {
    child: Child,
    stdin: ChildStdin,
    generation: u64,
}

#[derive(Default)]
pub struct Cores {
    processes: Mutex<HashMap<String, CoreProcess>>,
    generation: AtomicU64,
}

#[derive(Clone, Serialize)]
struct ExitInfo {
    code: Option<i32>,
    stderr: String,
}

impl Cores {
    pub fn stop(&self, label: &str) {
        let process = self.processes.lock().unwrap().remove(label);
        if let Some(process) = process {
            shut_down(process);
        }
    }

    /// On app exit: stop every core before the process goes away.
    pub fn stop_all(&self) {
        let all: Vec<CoreProcess> = self.processes.lock().unwrap().drain().map(|(_, p)| p).collect();
        let waiting: Vec<_> = all.into_iter().map(|p| thread::spawn(move || shut_down_now(p))).collect();
        for handle in waiting {
            let _ = handle.join();
        }
    }
}

fn shut_down(process: CoreProcess) {
    thread::spawn(move || shut_down_now(process));
}

/// Closing stdin lets the core finish cleanly (it exits at end of input); kill it if it lingers.
fn shut_down_now(process: CoreProcess) {
    let CoreProcess { mut child, stdin, .. } = process;
    drop(stdin);
    let deadline = Instant::now() + Duration::from_millis(1500);
    while Instant::now() < deadline {
        if let Ok(Some(_)) = child.try_wait() {
            return;
        }
        thread::sleep(Duration::from_millis(50));
    }
    let _ = child.kill();
    let _ = child.wait();
}

/// The command that starts the core: QUARK_CORE_COMMAND (for development), else the core
/// bundled with the app, else a `quark` installed on PATH.
fn core_command<R: Runtime>(app: &AppHandle<R>) -> Command {
    if let Ok(custom) = std::env::var("QUARK_CORE_COMMAND") {
        let mut parts = custom.split_whitespace();
        if let Some(program) = parts.next() {
            let mut command = Command::new(program);
            command.args(parts);
            return command;
        }
    }
    let exe = if cfg!(windows) { "quark-core.exe" } else { "quark-core" };
    if let Ok(dir) = app.path().resource_dir() {
        let bundled: PathBuf = dir.join("quark-core").join(exe);
        if bundled.is_file() {
            return Command::new(bundled);
        }
    }
    Command::new("quark")
}

/// Apps started from the Finder or a desktop launcher don't get the PATH a terminal has, so
/// run_shell wouldn't find git, node, brew tools… Ask the login shell once for its PATH.
fn login_path() -> Option<&'static str> {
    static PATH: OnceLock<Option<String>> = OnceLock::new();
    PATH.get_or_init(|| {
        if cfg!(windows) {
            return None;
        }
        let shell = std::env::var("SHELL").unwrap_or_else(|_| "/bin/sh".into());
        let (tx, rx) = std::sync::mpsc::channel();
        thread::spawn(move || {
            let output = Command::new(shell)
                .args(["-ilc", "printf '__QUARK_PATH__%s__QUARK_PATH__' \"$PATH\""])
                .stdin(Stdio::null())
                .stderr(Stdio::null())
                .output();
            let _ = tx.send(output);
        });
        let output = rx.recv_timeout(Duration::from_secs(4)).ok()?.ok()?;
        let text = String::from_utf8_lossy(&output.stdout);
        let start = text.find("__QUARK_PATH__")? + "__QUARK_PATH__".len();
        let end = start + text[start..].find("__QUARK_PATH__")?;
        let path = text[start..end].trim().to_string();
        (!path.is_empty()).then_some(path)
    })
    .as_deref()
}

/// Warm the PATH lookup up at launch, so the first window doesn't wait for it.
pub fn prefetch_login_path() {
    thread::spawn(|| {
        let _ = login_path();
    });
}

#[tauri::command]
pub fn core_start<R: Runtime>(
    app: AppHandle<R>,
    window: WebviewWindow<R>,
    cores: State<'_, Arc<Cores>>,
    workspace: String,
) -> Result<(), String> {
    let label = window.label().to_string();
    cores.stop(&label);

    let mut command = core_command(&app);
    command
        .args(["--workspace", &workspace, "serve"])
        .current_dir(&workspace)
        .env("PYTHONUTF8", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    if let Some(path) = login_path() {
        command.env("PATH", path);
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }

    let mut child = command
        .spawn()
        .map_err(|err| format!("Couldn't start the Quark core: {err}"))?;
    let stdin = child.stdin.take().ok_or("no stdin")?;
    let stdout = child.stdout.take().ok_or("no stdout")?;
    let stderr = child.stderr.take().ok_or("no stderr")?;
    let generation = cores.generation.fetch_add(1, Ordering::SeqCst) + 1;

    let tail = Arc::new(Mutex::new(VecDeque::<String>::new()));
    {
        let tail = tail.clone();
        let log = app.path().app_log_dir().ok().map(|dir| {
            let _ = std::fs::create_dir_all(&dir);
            dir.join("core.log")
        });
        thread::spawn(move || {
            let mut file = log.and_then(|path| {
                std::fs::OpenOptions::new().create(true).append(true).open(path).ok()
            });
            for line in BufReader::new(stderr).lines().map_while(Result::ok) {
                if let Some(file) = file.as_mut() {
                    let _ = writeln!(file, "{line}");
                }
                let mut tail = tail.lock().unwrap();
                if tail.len() == STDERR_TAIL_LINES {
                    tail.pop_front();
                }
                tail.push_back(line);
            }
        });
    }

    {
        let window = window.clone();
        let cores = cores.inner().clone();
        let label = label.clone();
        thread::spawn(move || {
            for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                let _ = window.emit_to(window.label(), "core://line", line);
            }
            // stdout closed: the core exited. Tell the window, unless it was replaced/stopped.
            let mut processes = cores.processes.lock().unwrap();
            let current = processes.get(&label).map(|p| p.generation) == Some(generation);
            if current {
                let mut process = processes.remove(&label).unwrap();
                drop(processes);
                let code = process.child.wait().ok().and_then(|status| status.code());
                thread::sleep(Duration::from_millis(100)); // let stderr drain
                let stderr = tail.lock().unwrap().iter().cloned().collect::<Vec<_>>().join("\n");
                let _ = window.emit_to(window.label(), "core://exit", ExitInfo { code, stderr });
            }
        });
    }

    cores
        .processes
        .lock()
        .unwrap()
        .insert(label, CoreProcess { child, stdin, generation });
    Ok(())
}

#[tauri::command]
pub fn core_send<R: Runtime>(
    window: WebviewWindow<R>,
    cores: State<'_, Arc<Cores>>,
    line: String,
) -> Result<(), String> {
    let mut processes = cores.processes.lock().unwrap();
    let process = processes
        .get_mut(window.label())
        .ok_or("The Quark core isn't running.")?;
    process
        .stdin
        .write_all(format!("{}\n", line.trim_end()).as_bytes())
        .and_then(|_| process.stdin.flush())
        .map_err(|err| format!("Couldn't reach the Quark core: {err}"))
}

#[tauri::command]
pub fn core_stop<R: Runtime>(window: WebviewWindow<R>, cores: State<'_, Arc<Cores>>) {
    cores.stop(window.label());
}
