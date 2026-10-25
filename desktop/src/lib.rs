//! Dependency-free supervisor and loopback transport. Qt owns only presentation.
use std::{ffi::{CStr, CString, c_char, c_void}, fs::OpenOptions, io::{BufRead, BufReader, Read, Write},
    net::{SocketAddr, TcpStream}, process::{Child, Command, Stdio}, sync::Mutex, time::{Duration, Instant}};
#[cfg(windows)]
use std::os::windows::process::CommandExt;

struct Backend { child: Child, address: SocketAddr, token: String }
struct Runtime { backend: Mutex<Option<Backend>>, project: String, python: String, source: String }

fn open(project: &str, python: &str, source: &str) -> Result<Backend, String> {
    let log = OpenOptions::new().create(true).append(true)
        .open(std::path::Path::new(project).join(".conductor/desktop.stderr.log")).map_err(|e| e.to_string())?;
    let mut executable = std::path::PathBuf::from(python);
    #[cfg(windows)]
    if let Some(venv) = executable.parent().and_then(|p| p.parent()) {
        if let Ok(configuration) = std::fs::read_to_string(venv.join("pyvenv.cfg")) {
            if let Some(base) = configuration.lines().find_map(|line| line.strip_prefix("executable = ")) {
                let candidate = std::path::PathBuf::from(base.trim());
                if candidate.is_file() { executable = candidate; }
            }
        }
    }
    let mut command = Command::new(executable);
    // Import from the explicit source and selected venv without a Windows launcher.
    let mut imports = vec![std::path::PathBuf::from(source)];
    if let Some(venv) = std::path::Path::new(python).parent().and_then(|p| p.parent()) {
        if venv.join("pyvenv.cfg").is_file() { imports.push(venv.join(if cfg!(windows) { "Lib/site-packages" } else { "lib" })); }
    }
    if let Some(existing) = std::env::var_os("PYTHONPATH") { imports.extend(std::env::split_paths(&existing)); }
    command.env("PYTHONPATH", std::env::join_paths(imports).map_err(|e| e.to_string())?);
    command.args(["-u", "-m", "conductor.panel", "--project", project, "--port", "0", "--desktop"])
        .current_dir(source).env("PYTHONUTF8", "1").stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(log);
    #[cfg(windows)]
    command.creation_flags(0x08000000); // CREATE_NO_WINDOW, Python only.
    let mut child = command.spawn().map_err(|e| e.to_string())?;
    let result = (|| {
        let pipe = child.stdout.take().ok_or("missing backend stdout")?;
        let (sender, receiver) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let mut stdout = BufReader::new(pipe);
            let mut url = String::new(); let mut token = String::new();
            let result = stdout.read_line(&mut url).and_then(|_| stdout.read_line(&mut token))
                .map(|_| (url, token)).map_err(|e| e.to_string());
            let _ = sender.send(result);
            // Drain observer diagnostics so a long-lived backend never blocks on stdout.
            let _ = std::io::copy(&mut stdout, &mut std::io::sink());
        });
        let (url, token) = receiver.recv_timeout(Duration::from_secs(15))
            .map_err(|_| "backend startup timed out; see .conductor/desktop.stderr.log".to_owned())??;
        let address = url.trim().strip_prefix("http://").and_then(|v| v.split('/').next())
            .ok_or("backend did not start; see .conductor/desktop.stderr.log")?
            .parse::<SocketAddr>().map_err(|e| e.to_string())?;
        if !address.ip().is_loopback() || token.trim().len() < 32 { return Err("invalid backend handshake".into()); }
        Ok((address, token.trim().to_owned()))
    })();
    match result {
        Ok((address, token)) => Ok(Backend { child, address, token }),
        Err(error) => { let _ = child.kill(); let _ = child.wait(); Err(error) }
    }
}

impl Drop for Backend {
    fn drop(&mut self) {
        {
            let child = &mut self.child;
            drop(child.stdin.take()); // Graceful server shutdown and discovery cleanup.
            let until = Instant::now() + Duration::from_secs(5);
            while Instant::now() < until {
                if matches!(child.try_wait(), Ok(Some(_))) { return; }
                std::thread::sleep(Duration::from_millis(50));
            }
            let _ = child.kill(); let _ = child.wait();
        }
    }
}

fn request(runtime: &Backend, method: &str, path: &str, body: &str) -> Result<String, String> {
    if !matches!(method, "GET" | "POST") || !path.starts_with("/api/") || path.chars().any(char::is_whitespace)
        || path.contains(['\r', '\n']) || body.len() > 65536 { return Err("invalid loopback request".into()); }
    let mut socket = TcpStream::connect_timeout(&runtime.address, Duration::from_secs(3)).map_err(|e| e.to_string())?;
    socket.set_read_timeout(Some(Duration::from_secs(10))).map_err(|e| e.to_string())?;
    socket.set_write_timeout(Some(Duration::from_secs(3))).map_err(|e| e.to_string())?;
    write!(socket, "{method} {path} HTTP/1.0\r\nHost: {}\r\nAuthorization: Bearer {}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
        runtime.address, runtime.token, body.len()).map_err(|e| e.to_string())?;
    let mut buffer = Vec::new();
    socket.take(8 * 1024 * 1024 + 1).read_to_end(&mut buffer).map_err(|e| e.to_string())?;
    if buffer.len() > 8 * 1024 * 1024 { return Err("response too large".into()); }
    let split = buffer.windows(4).position(|v| v == b"\r\n\r\n").ok_or("invalid HTTP response")?;
    String::from_utf8(buffer[split + 4..].to_vec()).map_err(|e| e.to_string())
}

fn output(value: String) -> *mut c_char {
    CString::new(value).unwrap_or_else(|_| CString::new("{\"error\":\"invalid_nul\"}").unwrap()).into_raw()
}
unsafe fn input<'a>(value: *const c_char) -> Result<&'a str, String> {
    if value.is_null() { return Err("null argument".into()); }
    CStr::from_ptr(value).to_str().map_err(|e| e.to_string())
}

/// All C strings are UTF-8; caller owns the runtime until all requests have joined.
#[no_mangle]
pub unsafe extern "C" fn bridge_open(project: *const c_char, python: *const c_char, source: *const c_char, error: *mut *mut c_char) -> *mut c_void {
    let result = input(project).and_then(|p| input(python).and_then(|py| input(source).and_then(|s|
        open(p, py, s).map(|backend| Runtime { backend: Mutex::new(Some(backend)),
            project: p.to_owned(), python: py.to_owned(), source: s.to_owned() }))));
    match result { Ok(runtime) => Box::into_raw(Box::new(runtime)).cast(), Err(message) => {
        if !error.is_null() { *error = output(message); } std::ptr::null_mut()
    }}
}
#[no_mangle]
pub unsafe extern "C" fn bridge_request(runtime: *const c_void, method: *const c_char, path: *const c_char, body: *const c_char) -> *mut c_char {
    if runtime.is_null() { return output("{\"error\":\"runtime_closed\"}".into()); }
    let handle = &*(runtime.cast::<Runtime>());
    let result = input(method).and_then(|m| input(path).and_then(|p| input(body).and_then(|b| {
        let guard = handle.backend.lock().map_err(|_| "runtime lock failed".to_owned())?;
        request(guard.as_ref().ok_or("backend unavailable; retry restart")?, m, p, b)
    })));
    match result {
        Ok(value) => output(value), Err(error) => {
            // Escape transport diagnostics without an external JSON dependency.
            let mut escaped = String::new();
            for c in error.chars() {
                match c { '"' => escaped.push_str("\\\""), '\\' => escaped.push_str("\\\\"),
                    c if c < ' ' => escaped.push_str(&format!("\\u{:04x}", c as u32)), c => escaped.push(c) }
            }
            output(format!("{{\"error\":\"transport\",\"message\":\"{escaped}\"}}"))
        }
    }
}
#[no_mangle]
pub unsafe extern "C" fn bridge_restart(runtime: *const c_void) -> *mut c_char {
    if runtime.is_null() { return output("{\"error\":\"runtime_closed\"}".into()); }
    let handle = &*(runtime.cast::<Runtime>());
    let result = (|| {
        let mut guard = handle.backend.lock().map_err(|_| "runtime lock failed".to_owned())?;
        let previous = guard.as_ref().map(|b| b.child.id()).unwrap_or(0);
        drop(guard.take()); // Wait for graceful discovery cleanup before starting the next backend.
        let backend = open(&handle.project, &handle.python, &handle.source)?;
        let pid = backend.child.id();
        *guard = Some(backend);
        Ok::<_, String>(format!("{{\"restarted\":true,\"previous_pid\":{previous},\"pid\":{pid}}}"))
    })();
    match result {
        Ok(value) => output(value),
        Err(error) => {
            let mut escaped = String::new();
            for c in error.chars() {
                match c { '"' => escaped.push_str("\\\""), '\\' => escaped.push_str("\\\\"),
                    c if c < ' ' => escaped.push_str(&format!("\\u{:04x}", c as u32)), c => escaped.push(c) }
            }
            output(format!("{{\"error\":\"restart_failed\",\"message\":\"{escaped}\"}}"))
        }
    }
}
#[no_mangle]
pub unsafe extern "C" fn bridge_free(value: *mut c_char) { if !value.is_null() { drop(CString::from_raw(value)); } }
#[no_mangle]
pub unsafe extern "C" fn bridge_close(runtime: *mut c_void) { if !runtime.is_null() { drop(Box::from_raw(runtime.cast::<Runtime>())); } }
