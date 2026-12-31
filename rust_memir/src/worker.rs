use serde_json::{json, Value};
use std::collections::{HashMap, VecDeque};
use std::env;
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{mpsc, Arc, Mutex};
use std::thread;
use std::time::Duration;

const MAX_SESSIONS: usize = 16;

fn is_valid_session(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 32
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}

pub fn normalize_session(raw: Option<&str>) -> Result<String, String> {
    let s = raw.unwrap_or("").trim();
    if s.is_empty() {
        return Ok("default".to_string());
    }
    if !is_valid_session(s) {
        return Err(format!(
            "Invalid session name '{}' (use 1-32 chars: A-Z, a-z, 0-9, _, -).",
            s
        ));
    }
    Ok(s.to_string())
}

fn resolve_python() -> String {
    if let Ok(p) = env::var("MEMIR_PYTHON") {
        let t = p.trim();
        if !t.is_empty() {
            return t.to_string();
        }
    }
    "python".to_string()
}

fn resolve_worker_path() -> Option<PathBuf> {
    if let Ok(p) = env::var("MEMIR_WORKER_PATH") {
        let pb = PathBuf::from(p.trim());
        if pb.is_file() {
            return Some(pb);
        }
    }
    if let Ok(exe) = env::current_exe() {
        if let Some(dir) = exe.parent() {
            let direct = dir.join("worker.py");
            if direct.is_file() {
                return Some(direct);
            }
            // rust_memir/target/release/memir-rust.exe -> repo root worker.py (3 levels up)
            let mut cur = dir.to_path_buf();
            for _ in 0..4 {
                if let Some(parent) = cur.parent() {
                    let cand = parent.join("worker.py");
                    if cand.is_file() {
                        return Some(cand);
                    }
                    cur = parent.to_path_buf();
                } else {
                    break;
                }
            }
        }
    }
    let cwd_cand = PathBuf::from("worker.py");
    if cwd_cand.is_file() {
        return Some(cwd_cand);
    }
    None
}

struct PyWorker {
    name: String,
    child: Option<Child>,
    stdin: Option<ChildStdin>,
    stdout_rx: Option<mpsc::Receiver<Option<String>>>,
    stderr_tail: Arc<Mutex<VecDeque<String>>>,
    last_cwd: Option<String>,
}

impl PyWorker {
    fn new(name: String) -> Self {
        Self {
            name,
            child: None,
            stdin: None,
            stdout_rx: None,
            stderr_tail: Arc::new(Mutex::new(VecDeque::with_capacity(32))),
            last_cwd: None,
        }
    }

    fn is_alive(&mut self) -> bool {
        if let Some(c) = &mut self.child {
            matches!(c.try_wait(), Ok(None))
        } else {
            false
        }
    }

    fn format_stderr_tail(&self) -> String {
        let Ok(guard) = self.stderr_tail.lock() else {
            return String::new();
        };
        if guard.is_empty() {
            return String::new();
        }
        let lines: Vec<String> = guard.iter().cloned().collect();
        format!("\n[worker stderr]\n{}", lines.join("\n"))
    }

    fn stop(&mut self) {
        self.stdin = None;
        self.stdout_rx = None;
        if let Some(mut c) = self.child.take() {
            if matches!(c.try_wait(), Ok(None)) {
                #[cfg(windows)]
                {
                    let pid = c.id().to_string();
                    let _ = Command::new("taskkill")
                        .args(["/F", "/T", "/PID", &pid])
                        .stdout(Stdio::null())
                        .stderr(Stdio::null())
                        .status();
                }
                let _ = c.kill();
            }
            let _ = c.wait();
        }
    }

    fn ensure_started(&mut self) -> Result<(), String> {
        if self.is_alive() {
            return Ok(());
        }
        self.stop();
        if let Ok(mut g) = self.stderr_tail.lock() {
            g.clear();
        }
        let Some(worker_path) = resolve_worker_path() else {
            return Err(
                "Could not locate worker.py for py_exec (set MEMIR_WORKER_PATH env).".to_string(),
            );
        };
        let py = resolve_python();
        let mut cmd = Command::new(&py);
        cmd.args(["-u", &worker_path.to_string_lossy()])
            .env("PYTHONUTF8", "1")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        for k in ["CODEMODE_WORKSPACE_ROOT", "CODEMODE_SANDBOX", "CODEMODE_SANDBOX_ROOT"] {
            if let Ok(v) = env::var(k) {
                if !v.trim().is_empty() {
                    cmd.env(k, v.trim());
                }
            }
        }

        let ws_root_env = env::var("CODEMODE_WORKSPACE_ROOT")
            .ok()
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty() && Path::new(s).is_dir());

        if let Some(ws) = &ws_root_env {
            cmd.current_dir(ws);
        } else if let Some(cwd) = &self.last_cwd {
            if Path::new(cwd).is_dir() {
                cmd.current_dir(cwd);
            }
        }

        let mut child = cmd
            .spawn()
            .map_err(|e| format!("Failed to launch Python worker '{}' ({}): {}", self.name, py, e))?;

        let stdin = child.stdin.take();
        let stdout = child.stdout.take();
        let stderr = child.stderr.take();

        if let Some(err_pipe) = stderr {
            let tail = Arc::clone(&self.stderr_tail);
            thread::spawn(move || {
                let reader = BufReader::new(err_pipe);
                for ln in reader.lines().map_while(Result::ok) {
                    let t = ln.trim_end().to_string();
                    if !t.is_empty() {
                        if let Ok(mut g) = tail.lock() {
                            if g.len() >= 30 {
                                g.pop_front();
                            }
                            g.push_back(t);
                        }
                    }
                }
            });
        }

        let (tx, rx) = mpsc::channel();
        if let Some(out_pipe) = stdout {
            thread::spawn(move || {
                let mut reader = BufReader::new(out_pipe);
                let mut buf = String::new();
                loop {
                    buf.clear();
                    match reader.read_line(&mut buf) {
                        Ok(0) | Err(_) => {
                            let _ = tx.send(None);
                            break;
                        }
                        Ok(_) => {
                            if tx.send(Some(buf.clone())).is_err() {
                                break;
                            }
                        }
                    }
                }
            });
        }

        self.child = Some(child);
        self.stdin = stdin;
        self.stdout_rx = Some(rx);
        Ok(())
    }

    fn call(
        &mut self,
        code: &str,
        timeout_sec: f64,
        cwd: Option<&str>,
        max_chars: usize,
    ) -> (String, bool, Vec<String>) {
        if let Some(c) = cwd.filter(|s| !s.trim().is_empty()) {
            self.last_cwd = Some(c.to_string());
        }
        if let Err(e) = self.ensure_started() {
            return (e, true, Vec::new());
        }

        let mut payload = json!({
            "code": code,
            "max_chars": max_chars,
            "timeout": timeout_sec,
            "session": self.name,
        });
        if let Some(c) = cwd.filter(|s| !s.trim().is_empty()) {
            payload["cwd"] = json!(c);
        }

        let send_ok = if let Some(stdin) = &mut self.stdin {
            writeln!(stdin, "{}", payload).and_then(|_| stdin.flush()).is_ok()
        } else {
            false
        };
        if !send_ok {
            self.stop();
            return (
                format!(
                    "Failed to send code to Python worker '{}'.{}",
                    self.name,
                    self.format_stderr_tail()
                ),
                true,
                Vec::new(),
            );
        }

        let wait_dur = Duration::from_secs_f64((timeout_sec + 0.75).max(1.5));
        let recv_res = match &self.stdout_rx {
            Some(rx) => rx.recv_timeout(wait_dur),
            None => Err(mpsc::RecvTimeoutError::Disconnected),
        };

        let line = match recv_res {
            Ok(Some(l)) => l,
            Ok(None) | Err(mpsc::RecvTimeoutError::Disconnected) => {
                self.stop();
                return (
                    format!(
                        "Python worker '{}' exited unexpectedly.{}",
                        self.name,
                        self.format_stderr_tail()
                    ),
                    true,
                    Vec::new(),
                );
            }
            Err(mpsc::RecvTimeoutError::Timeout) => {
                self.stop();
                return (
                    format!(
                        "Timed out after {}s. Python worker '{}' was stopped; session state was lost.{}",
                        timeout_sec,
                        self.name,
                        self.format_stderr_tail()
                    ),
                    true,
                    Vec::new(),
                );
            }
        };

        let Ok(parsed) = serde_json::from_str::<Value>(&line) else {
            self.stop();
            return (
                format!(
                    "Invalid response from Python worker '{}'.{}",
                    self.name,
                    self.format_stderr_tail()
                ),
                true,
                Vec::new(),
            );
        };

        if parsed.get("timed_out").and_then(|v| v.as_bool()).unwrap_or(false) {
            self.stop();
        }

        let mut parts: Vec<String> = Vec::new();
        if let Some(sn) = parsed.get("state_note").and_then(|v| v.as_str()).filter(|s| !s.is_empty()) {
            parts.push(sn.to_string());
        }
        if let Some(arr) = parsed.get("reloaded").and_then(|v| v.as_array()) {
            let names: Vec<&str> = arr.iter().filter_map(|x| x.as_str()).collect();
            if !names.is_empty() {
                parts.push(format!("[reloaded] {}", names.join(", ")));
            }
        }
        if let Some(out) = parsed.get("stdout").and_then(|v| v.as_str()) {
            let t = out.trim_end();
            if !t.is_empty() {
                parts.push(t.to_string());
            }
        }
        if let Some(err) = parsed.get("stderr").and_then(|v| v.as_str()) {
            let t = err.trim_end();
            if !t.is_empty() {
                parts.push(format!("[stderr]\n{}", t));
            }
        }
        if parsed.get("has_value").and_then(|v| v.as_bool()).unwrap_or(false) {
            if let Some(val) = parsed.get("value") {
                let s = match val {
                    Value::String(s) => s.clone(),
                    other => other.to_string(),
                };
                parts.push(format!("[value] {}", s));
            }
        }
        let err_msg = parsed.get("error").and_then(|v| v.as_str()).unwrap_or("");
        if parts.is_empty() {
            parts.push(if err_msg.is_empty() {
                "(no output)".to_string()
            } else {
                err_msg.to_string()
            });
        } else if !err_msg.is_empty() {
            parts.push(err_msg.to_string());
        }

        let mutated: Vec<String> = parsed
            .get("mutated_files")
            .and_then(|v| v.as_array())
            .map(|arr| {
                arr.iter()
                    .filter_map(|x| x.as_str().map(|s| s.to_string()))
                    .collect()
            })
            .unwrap_or_default();

        let is_err = !parsed.get("ok").and_then(|v| v.as_bool()).unwrap_or(false);
        (parts.join("\n"), is_err, mutated)
    }
}

impl Drop for PyWorker {
    fn drop(&mut self) {
        self.stop();
    }
}

pub struct WorkerPool {
    workers: HashMap<String, PyWorker>,
    order: VecDeque<String>,
}

impl WorkerPool {
    pub fn new() -> Self {
        Self {
            workers: HashMap::new(),
            order: VecDeque::new(),
        }
    }

    pub fn exec(
        &mut self,
        code: &str,
        cwd: Option<&str>,
        session_raw: Option<&str>,
        reset: bool,
        timeout_sec: f64,
        max_chars: usize,
    ) -> (String, bool, Vec<String>) {
        if code.trim().is_empty() {
            return ("Missing required parameter 'code'.".to_string(), true, Vec::new());
        }
        let session = match normalize_session(session_raw) {
            Ok(s) => s,
            Err(e) => return (e, true, Vec::new()),
        };
        if !self.workers.contains_key(&session) {
            if self.workers.len() >= MAX_SESSIONS {
                if let Some(evict) = self.order.pop_front() {
                    if let Some(mut w) = self.workers.remove(&evict) {
                        w.stop();
                    }
                }
            }
            self.workers
                .insert(session.clone(), PyWorker::new(session.clone()));
            self.order.push_back(session.clone());
        }
        let Some(w) = self.workers.get_mut(&session) else {
            return ("Internal worker pool error.".to_string(), true, Vec::new());
        };
        if reset {
            w.stop();
        }
        w.call(
            code,
            timeout_sec.clamp(1.0, 600.0),
            cwd,
            max_chars.clamp(500, 50_000),
        )
    }

    pub fn reset(&mut self, session_raw: Option<&str>) -> (String, bool) {
        if session_raw.map(|s| s.trim()) == Some("*") {
            self.stop_all();
            return ("All Python sessions reset.".to_string(), false);
        }
        let session = match normalize_session(session_raw) {
            Ok(s) => s,
            Err(e) => return (e, true),
        };
        if let Some(w) = self.workers.get_mut(&session) {
            w.stop();
        }
        (format!("Python session '{}' reset.", session), false)
    }

    pub fn stop_all(&mut self) {
        for (_, mut w) in self.workers.drain() {
            w.stop();
        }
        self.order.clear();
    }
}

impl Drop for WorkerPool {
    fn drop(&mut self) {
        self.stop_all();
    }
}
