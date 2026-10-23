//! Dependency-free supervisor and loopback transport. Qt owns only presentation.
use std::{ffi::{CStr, CString, c_char, c_void}, fs::OpenOptions, io::{BufRead, BufReader, Read, Write},
    net::{SocketAddr, TcpStream}, process::{Child, Command, Stdio}, sync::Mutex, time::{Duration, Instant}};
#[cfg(windows)]
use std::os::windows::process::CommandExt;

struct Runtime { child: Mutex<Child>, address: SocketAddr, token: String }

fn open(project: &str, python: &str, source: &str) -> Result<Runtime, String> {
    let log = OpenOptions::new().create(true).append(true)
        .open(std::path::Path::new(project).join(".conductor/desktop.stderr.log")).map_err(|e| e.to_string())?;
    let mut command = Command::new(python);
    command.args(["-u", "-m", "conductor.panel", "--project", project, "--port", "0", "--desktop"])
        .current_dir(source).env("PYTHONUTF8", "1").stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(log);
    #[cfg(windows)]
    command.creation_flags(0x08000000); // CREATE_NO_WINDOW, Python only.
    let mut child = command.spawn().map_err(|e| e.to_string())?;
    let result = (|| {
        let mut stdout = BufReader::new(child.stdout.take().ok_or("missing backend stdout")?);
        let mut url = String::new(); let mut token = String::new();
        stdout.read_line(&mut url).map_err(|e| e.to_string())?;
        stdout.read_line(&mut token).map_err(|e| e.to_string())?;
        let address = url.trim().strip_prefix("http://").and_then(|v| v.split('/').next())
            .ok_or("backend did not start; see .conductor/desktop.stderr.log")?
            .parse::<SocketAddr>().map_err(|e| e.to_string())?;
        if !address.ip().is_loopback() || token.trim().len() < 32 { return Err("invalid backend handshake".into()); }
        Ok((address, token.trim().to_owned()))
    })();
    match result {
        Ok((address, token)) => Ok(Runtime { child: Mutex::new(child), address, token }),
        Err(error) => { let _ = child.kill(); let _ = child.wait(); Err(error) }
    }
}

impl Drop for Runtime {
    fn drop(&mut self) {
        if let Ok(child) = self.child.get_mut() {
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

fn request(runtime: &Runtime, method: &str, path: &str, body: &str) -> Result<String, String> {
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
    let result = input(project).and_then(|p| input(python).and_then(|py| input(source).and_then(|s| open(p, py, s))));
    match result { Ok(runtime) => Box::into_raw(Box::new(runtime)).cast(), Err(message) => {
        if !error.is_null() { *error = output(message); } std::ptr::null_mut()
    }}
}
#[no_mangle]
pub unsafe extern "C" fn bridge_request(runtime: *const c_void, method: *const c_char, path: *const c_char, body: *const c_char) -> *mut c_char {
    if runtime.is_null() { return output("{\"error\":\"runtime_closed\"}".into()); }
    match input(method).and_then(|m| input(path).and_then(|p| input(body).and_then(|b| request(&*(runtime.cast::<Runtime>()), m, p, b)))) {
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
pub unsafe extern "C" fn bridge_free(value: *mut c_char) { if !value.is_null() { drop(CString::from_raw(value)); } }
#[no_mangle]
pub unsafe extern "C" fn bridge_close(runtime: *mut c_void) { if !runtime.is_null() { drop(Box::from_raw(runtime.cast::<Runtime>())); } }
