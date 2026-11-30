//! Dependency-free supervisor and loopback transport. Qt owns only presentation.
use std::{
    ffi::{c_char, c_void, CStr, CString},
    fs::OpenOptions,
    io::{BufRead, BufReader, Read, Write},
    net::{SocketAddr, TcpStream},
    path::Path,
    process::{Child, Command, Stdio},
    sync::Mutex,
    time::{Duration, Instant},
};
#[cfg(windows)]
use std::os::windows::process::CommandExt;

struct Backend {
    child: Child,
    address: SocketAddr,
    token: String,
}

struct RuntimeState {
    backend: Option<Backend>,
    project: String,
}

struct Runtime {
    state: Mutex<RuntimeState>,
    python: String,
    source: String,
}

fn escape_json(text: &str) -> String {
    let mut escaped = String::with_capacity(text.len() + 8);
    for c in text.chars() {
        match c {
            '"' => escaped.push_str("\\\""),
            '\\' => escaped.push_str("\\\\"),
            '\n' => escaped.push_str("\\n"),
            '\r' => escaped.push_str("\\r"),
            '\t' => escaped.push_str("\\t"),
            c if c < ' ' => escaped.push_str(&format!("\\u{:04x}", c as u32)),
            c => escaped.push(c),
        }
    }
    escaped
}

fn open(project: &str, python: &str, source: &str) -> Result<Backend, String> {
    let conductor_dir = Path::new(project).join(".conductor");
    std::fs::create_dir_all(&conductor_dir).map_err(|e| e.to_string())?;
    let log = OpenOptions::new()
        .create(true)
        .append(true)
        .open(conductor_dir.join("desktop.stderr.log"))
        .map_err(|e| e.to_string())?;
    let mut executable = std::path::PathBuf::from(python);
    #[cfg(windows)]
    if let Some(venv) = executable.parent().and_then(|p| p.parent()) {
        if let Ok(configuration) = std::fs::read_to_string(venv.join("pyvenv.cfg")) {
            if let Some(base) = configuration.lines().find_map(|line| line.strip_prefix("executable = ")) {
                let candidate = std::path::PathBuf::from(base.trim());
                if candidate.is_file() {
                    executable = candidate;
                }
            }
        }
    }
    let mut command = Command::new(executable);
    // Import from the explicit source and selected venv without a Windows launcher.
    let mut imports = vec![std::path::PathBuf::from(source)];
    if let Some(venv) = Path::new(python).parent().and_then(|p| p.parent()) {
        if venv.join("pyvenv.cfg").is_file() {
            imports.push(venv.join(if cfg!(windows) { "Lib/site-packages" } else { "lib" }));
        }
    }
    if let Some(existing) = std::env::var_os("PYTHONPATH") {
        imports.extend(std::env::split_paths(&existing));
    }
    command.env("PYTHONPATH", std::env::join_paths(imports).map_err(|e| e.to_string())?);
    command
        .args(["-u", "-m", "conductor.panel", "--project", project, "--port", "0", "--desktop"])
        .current_dir(source)
        .env("PYTHONUTF8", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(log);
    #[cfg(windows)]
    command.creation_flags(0x08000000); // CREATE_NO_WINDOW, Python only.
    let mut child = command.spawn().map_err(|e| e.to_string())?;
    let result = (|| {
        let pipe = child.stdout.take().ok_or("missing backend stdout")?;
        let (sender, receiver) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let mut stdout = BufReader::new(pipe);
            let mut url = String::new();
            let mut token = String::new();
            let result = stdout
                .read_line(&mut url)
                .and_then(|_| stdout.read_line(&mut token))
                .map(|_| (url, token))
                .map_err(|e| e.to_string());
            let _ = sender.send(result);
            // Drain observer diagnostics so a long-lived backend never blocks on stdout.
            let _ = std::io::copy(&mut stdout, &mut std::io::sink());
        });
        let (url, token) = receiver
            .recv_timeout(Duration::from_secs(15))
            .map_err(|_| "backend startup timed out; see .conductor/desktop.stderr.log".to_owned())??;
        let address = url
            .trim()
            .strip_prefix("http://")
            .and_then(|v| v.split('/').next())
            .ok_or("backend did not start; see .conductor/desktop.stderr.log")?
            .parse::<SocketAddr>()
            .map_err(|e| e.to_string())?;
        if !address.ip().is_loopback() || token.trim().len() < 32 {
            return Err("invalid backend handshake".into());
        }
        Ok((address, token.trim().to_owned()))
    })();
    match result {
        Ok((address, token)) => Ok(Backend { child, address, token }),
        Err(error) => {
            let _ = child.kill();
            let _ = child.wait();
            Err(error)
        }
    }
}

impl Drop for Backend {
    fn drop(&mut self) {
        let child = &mut self.child;
        drop(child.stdin.take()); // Graceful server shutdown and discovery cleanup.
        let until = Instant::now() + Duration::from_secs(5);
        while Instant::now() < until {
            if matches!(child.try_wait(), Ok(Some(_))) {
                return;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        let _ = child.kill();
        let _ = child.wait();
    }
}

fn request(runtime: &Backend, method: &str, path: &str, body: &str) -> Result<String, String> {
    if !matches!(method, "GET" | "POST")
        || !path.starts_with("/api/")
        || path.chars().any(char::is_whitespace)
        || path.contains(['\r', '\n'])
        || body.len() > 65536
    {
        return Err("invalid loopback request".into());
    }
    let mut socket = TcpStream::connect_timeout(&runtime.address, Duration::from_secs(3)).map_err(|e| e.to_string())?;
    socket
        .set_read_timeout(Some(Duration::from_secs(10)))
        .map_err(|e| e.to_string())?;
    socket
        .set_write_timeout(Some(Duration::from_secs(3)))
        .map_err(|e| e.to_string())?;
    write!(
        socket,
        "{method} {path} HTTP/1.0\r\nHost: {}\r\nAuthorization: Bearer {}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
        runtime.address,
        runtime.token,
        body.len()
    )
    .map_err(|e| e.to_string())?;
    let mut buffer = Vec::new();
    socket
        .take(8 * 1024 * 1024 + 1)
        .read_to_end(&mut buffer)
        .map_err(|e| e.to_string())?;
    if buffer.len() > 8 * 1024 * 1024 {
        return Err("response too large".into());
    }
    let split = buffer
        .windows(4)
        .position(|v| v == b"\r\n\r\n")
        .ok_or("invalid HTTP response")?;
    String::from_utf8(buffer[split + 4..].to_vec()).map_err(|e| e.to_string())
}

fn output(value: String) -> *mut c_char {
    CString::new(value)
        .unwrap_or_else(|_| CString::new("{\"error\":\"invalid_nul\"}").unwrap())
        .into_raw()
}

unsafe fn input<'a>(value: *const c_char) -> Result<&'a str, String> {
    if value.is_null() {
        return Err("null argument".into());
    }
    CStr::from_ptr(value).to_str().map_err(|e| e.to_string())
}

/// All C strings are UTF-8; caller owns the runtime until all requests have joined.
#[no_mangle]
pub unsafe extern "C" fn bridge_open(
    project: *const c_char,
    python: *const c_char,
    source: *const c_char,
    error: *mut *mut c_char,
) -> *mut c_void {
    let result = input(project).and_then(|p| {
        input(python).and_then(|py| {
            input(source).and_then(|s| {
                open(p, py, s).map(|backend| Runtime {
                    state: Mutex::new(RuntimeState {
                        backend: Some(backend),
                        project: p.to_owned(),
                    }),
                    python: py.to_owned(),
                    source: s.to_owned(),
                })
            })
        })
    });
    match result {
        Ok(runtime) => Box::into_raw(Box::new(runtime)).cast(),
        Err(message) => {
            if !error.is_null() {
                *error = output(message);
            }
            std::ptr::null_mut()
        }
    }
}

#[no_mangle]
pub unsafe extern "C" fn bridge_request(
    runtime: *const c_void,
    method: *const c_char,
    path: *const c_char,
    body: *const c_char,
) -> *mut c_char {
    if runtime.is_null() {
        return output("{\"error\":\"runtime_closed\"}".into());
    }
    let handle = &*(runtime.cast::<Runtime>());
    let args = input(method).and_then(|m| input(path).and_then(|p| input(body).map(|b| (m, p, b))));
    let (m, p, b) = match args {
        Ok(v) => v,
        Err(e) => return output(format!("{{\"error\":\"transport\",\"message\":\"{}\"}}", escape_json(&e))),
    };
    let mut guard = match handle.state.lock() {
        Ok(g) => g,
        Err(_) => return output("{\"error\":\"transport\",\"message\":\"runtime lock failed\"}".into()),
    };
    let project_log = Path::new(&guard.project)
        .join(".conductor/desktop.stderr.log")
        .to_string_lossy()
        .into_owned();
    let result = match guard.backend.as_mut() {
        Some(backend) => match request(backend, m, p, b) {
            Ok(val) => Ok(val),
            Err(err) => {
                if let Ok(Some(status)) = backend.child.try_wait() {
                    let code = status.code().unwrap_or(-1);
                    guard.backend = None;
                    return output(format!(
                        "{{\"error\":\"backend_exited\",\"exit_code\":{code},\"message\":\"Conductor 后端进程已退出（代码 {code}），请点击重新连接\",\"log_path\":\"{}\"}}",
                        escape_json(&project_log)
                    ));
                }
                Err(err)
            }
        },
        None => {
            return output(format!(
                "{{\"error\":\"backend_exited\",\"exit_code\":-1,\"message\":\"后端尚未运行，请点击重新连接\",\"log_path\":\"{}\"}}",
                escape_json(&project_log)
            ))
        }
    };
    match result {
        Ok(value) => output(value),
        Err(error) => output(format!(
            "{{\"error\":\"transport\",\"message\":\"{}\"}}",
            escape_json(&error)
        )),
    }
}

#[no_mangle]
pub unsafe extern "C" fn bridge_restart(runtime: *const c_void) -> *mut c_char {
    if runtime.is_null() {
        return output("{\"error\":\"runtime_closed\"}".into());
    }
    let handle = &*(runtime.cast::<Runtime>());
    let result = (|| {
        let mut guard = handle.state.lock().map_err(|_| "runtime lock failed".to_owned())?;
        let previous = guard.backend.as_ref().map(|b| b.child.id()).unwrap_or(0);
        drop(guard.backend.take()); // Wait for graceful discovery cleanup before starting the next backend.
        let project = guard.project.clone();
        let backend = open(&project, &handle.python, &handle.source)?;
        let pid = backend.child.id();
        guard.backend = Some(backend);
        Ok::<_, String>(format!(
            "{{\"restarted\":true,\"previous_pid\":{previous},\"pid\":{pid},\"project\":\"{}\"}}",
            escape_json(&project)
        ))
    })();
    match result {
        Ok(value) => output(value),
        Err(error) => output(format!(
            "{{\"error\":\"restart_failed\",\"message\":\"{}\"}}",
            escape_json(&error)
        )),
    }
}

#[no_mangle]
pub unsafe extern "C" fn bridge_switch_project(runtime: *const c_void, new_project: *const c_char) -> *mut c_char {
    if runtime.is_null() {
        return output("{\"error\":\"runtime_closed\"}".into());
    }
    let handle = &*(runtime.cast::<Runtime>());
    let result = input(new_project).and_then(|target| {
        let target_path = Path::new(target);
        if target.trim().is_empty() || !target_path.is_dir() {
            return Err("目标项目目录不存在".to_owned());
        }
        let mut guard = handle.state.lock().map_err(|_| "runtime lock failed".to_owned())?;
        let previous_pid = guard.backend.as_ref().map(|b| b.child.id()).unwrap_or(0);
        let previous_project = guard.project.clone();
        drop(guard.backend.take());
        match open(target, &handle.python, &handle.source) {
            Ok(backend) => {
                let pid = backend.child.id();
                guard.project = target.to_owned();
                guard.backend = Some(backend);
                Ok(format!(
                    "{{\"switched\":true,\"previous_pid\":{previous_pid},\"pid\":{pid},\"project\":\"{}\"}}",
                    escape_json(target)
                ))
            }
            Err(err) => {
                // Best-effort rollback to previous project so UI stays usable.
                if let Ok(restored) = open(&previous_project, &handle.python, &handle.source) {
                    guard.backend = Some(restored);
                }
                Err(err)
            }
        }
    });
    match result {
        Ok(value) => output(value),
        Err(error) => output(format!(
            "{{\"error\":\"switch_failed\",\"message\":\"{}\"}}",
            escape_json(&error)
        )),
    }
}

#[no_mangle]
pub unsafe extern "C" fn bridge_health(runtime: *const c_void) -> *mut c_char {
    if runtime.is_null() {
        return output("{\"alive\":false,\"error\":\"runtime_closed\"}".into());
    }
    let handle = &*(runtime.cast::<Runtime>());
    let mut guard = match handle.state.lock() {
        Ok(g) => g,
        Err(_) => return output("{\"alive\":false,\"error\":\"runtime_lock_failed\"}".into()),
    };
    let project = escape_json(&guard.project);
    if let Some(backend) = guard.backend.as_mut() {
        let pid = backend.child.id();
        match backend.child.try_wait() {
            Ok(None) => output(format!("{{\"alive\":true,\"pid\":{pid},\"project\":\"{project}\"}}")),
            Ok(Some(status)) => {
                let code = status.code().unwrap_or(-1);
                guard.backend = None;
                output(format!(
                    "{{\"alive\":false,\"exit_code\":{code},\"project\":\"{project}\"}}"
                ))
            }
            Err(_) => output(format!("{{\"alive\":false,\"exit_code\":-1,\"project\":\"{project}\"}}")),
        }
    } else {
        output(format!("{{\"alive\":false,\"exit_code\":-1,\"project\":\"{project}\"}}"))
    }
}

#[no_mangle]
pub unsafe extern "C" fn bridge_free(value: *mut c_char) {
    if !value.is_null() {
        drop(CString::from_raw(value));
    }
}

#[no_mangle]
pub unsafe extern "C" fn bridge_close(runtime: *mut c_void) {
    if !runtime.is_null() {
        drop(Box::from_raw(runtime.cast::<Runtime>()));
    }
}
