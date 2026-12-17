//! Local dictation only. No microphone handles are created until recording is
//! requested. Stopping finalizes the WAV header before the bytes are returned.
#[cfg(target_os = "linux")]
use std::path::Path;
use std::time::Duration;
use tokio::sync::watch;
pub const MAX_PCM_BYTES: usize = 24_000_000;
const DURATION_SECONDS: u64 = 300;
pub fn pcm_wav(pcm: &[u8], rate: u32) -> Result<Vec<u8>, String> {
    if pcm.is_empty() {
        return Ok(vec![]);
    }
    if rate == 0 || !pcm.len().is_multiple_of(2) {
        return Err("invalid mono PCM data".into());
    }
    let pcm = &pcm[..pcm.len().min(MAX_PCM_BYTES)];
    let n = pcm.len() as u32;
    let mut wav = Vec::with_capacity(44 + pcm.len());
    wav.extend_from_slice(b"RIFF");
    wav.extend_from_slice(&(36 + n).to_le_bytes());
    wav.extend_from_slice(b"WAVEfmt ");
    wav.extend_from_slice(&16u32.to_le_bytes());
    wav.extend_from_slice(&1u16.to_le_bytes());
    wav.extend_from_slice(&1u16.to_le_bytes());
    wav.extend_from_slice(&rate.to_le_bytes());
    wav.extend_from_slice(
        &rate
            .checked_mul(2)
            .ok_or("invalid sample rate")?
            .to_le_bytes(),
    );
    wav.extend_from_slice(&2u16.to_le_bytes());
    wav.extend_from_slice(&16u16.to_le_bytes());
    wav.extend_from_slice(b"data");
    wav.extend_from_slice(&n.to_le_bytes());
    wav.extend_from_slice(pcm);
    Ok(wav)
}
/// A RIFF file can contain extended format chunks, JUNK, or other metadata.
/// Locate the actual data chunk rather than assuming a fixed 44-byte header.
pub fn finalized_wav(data: Vec<u8>) -> Result<Vec<u8>, String> {
    if data.get(0..4) != Some(b"RIFF") || data.get(8..12) != Some(b"WAVE") {
        return Err("file does not start with RIFF WAVE".into());
    }
    let mut p = 12usize;
    let mut frame_size = None;
    while let Some(header) = data.get(p..p + 8) {
        let len = u32::from_le_bytes(header[4..8].try_into().unwrap()) as usize;
        p += 8;
        match &header[..4] {
            b"fmt " => {
                let f = data
                    .get(p..p + len)
                    .filter(|v| v.len() >= 16)
                    .ok_or("invalid WAV format chunk")?;
                let format = u16::from_le_bytes([f[0], f[1]]);
                if !matches!(format, 1 | 65534) {
                    return Err(format!("unknown format: {format}"));
                }
                let channels = u16::from_le_bytes([f[2], f[3]]) as usize;
                let bytes = (u16::from_le_bytes([f[14], f[15]]) as usize).div_ceil(8);
                if channels == 0 || bytes == 0 {
                    return Err("invalid WAV frame size".into());
                }
                frame_size = Some(channels * bytes)
            }
            b"data" => {
                let bytes = frame_size.ok_or("data chunk before fmt chunk")?;
                if len < bytes {
                    return Ok(vec![]);
                }
                if len > data.len().saturating_sub(p) {
                    return Err("truncated WAV data".into());
                }
                return Ok(data);
            }
            _ => {}
        }
        p = p.checked_add(len + (len & 1)).ok_or("invalid WAV length")?;
    }
    Err("fmt chunk and/or data chunk missing".into())
}
#[cfg(target_os = "linux")]
async fn stop_pipewire(
    process: &mut tokio::process::Child,
) -> Result<std::process::ExitStatus, String> {
    if let Some(status) = process.try_wait().map_err(|e| e.to_string())? {
        return Ok(status);
    }
    if let Some(pid) = process.id() {
        let pid = libc::pid_t::try_from(pid).map_err(|_| "invalid pw-record PID")?;
        // SAFETY: the PID belongs to our live, unreaped child. POSIX kill
        // takes only integer values and no pointers cross the boundary.
        #[allow(unsafe_code)]
        let result = unsafe { libc::kill(pid, libc::SIGINT) };
        if result != 0 {
            let error = std::io::Error::last_os_error();
            if error.raw_os_error() != Some(libc::ESRCH) {
                return Err(error.to_string());
            }
        }
    }
    match tokio::time::timeout(Duration::from_secs(3), process.wait()).await {
        Ok(wait) => wait.map_err(|e| e.to_string()),
        Err(_) => {
            let _ = process.start_kill();
            process.wait().await.map_err(|e| e.to_string())
        }
    }
}
#[cfg(target_os = "linux")]
pub async fn record_pipewire(
    executable: &Path,
    mut stop: watch::Receiver<bool>,
    duration_seconds: u64,
) -> Result<Vec<u8>, String> {
    use std::process::Stdio;
    if *stop.borrow() {
        return Ok(vec![]);
    }
    let directory = tempfile::Builder::new()
        .prefix("voice-")
        .tempdir()
        .map_err(|e| e.to_string())?;
    let path = directory.path().join("capture.wav");
    let mut process = tokio::process::Command::new(executable)
        .args(["--rate", "16000", "--channels", "1", "--format", "s16"])
        .arg(&path)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .kill_on_drop(true)
        .spawn()
        .map_err(|e| format!("{}: {e}", executable.display()))?;
    tokio::select! {
        biased;
        result=process.wait()=>{
            let status=result.map_err(|e|e.to_string())?;
            return Err(format!("pw-record stopped unexpectedly with exit code {}",exit_code(status)))
        }
        _=stop.wait_for(|s|*s)=>{},
        _=tokio::time::sleep(Duration::from_secs(duration_seconds))=>{}
    }
    let code = exit_code(stop_pipewire(&mut process).await?);
    if !matches!(code, 0 | 1) {
        return Err(format!("pw-record exited with code {code}"));
    }
    finalized_wav(std::fs::read(path).map_err(|e| e.to_string())?)
}
#[cfg(target_os = "linux")]
fn exit_code(status: std::process::ExitStatus) -> i32 {
    use std::os::unix::process::ExitStatusExt;
    status
        .code()
        .unwrap_or_else(|| -status.signal().unwrap_or(1))
}
#[cfg(windows)]
mod windows {
    use super::*;
    use cpal::{
        traits::{DeviceTrait, HostTrait, StreamTrait},
        FromSample, SampleFormat, SizedSample, StreamConfig,
    };
    use std::sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex,
    };
    type Bytes = Arc<Mutex<Vec<u8>>>;
    fn stream<T: SizedSample>(
        device: &cpal::Device,
        config: &StreamConfig,
        pcm: Bytes,
        done: Arc<AtomicBool>,
    ) -> Result<cpal::Stream, String>
    where
        i16: FromSample<T>,
    {
        let channels = usize::from(config.channels).max(1);
        let ended = done.clone();
        device
            .build_input_stream(
                config,
                move |data: &[T], _| {
                    let Ok(mut buf) = pcm.lock() else { return };
                    for frame in data.chunks(channels) {
                        if buf.len() >= MAX_PCM_BYTES {
                            done.store(true, Ordering::Release);
                            break;
                        }
                        let mono: i16 = frame[0].to_sample();
                        buf.extend_from_slice(&mono.to_le_bytes());
                    }
                },
                move |_| ended.store(true, Ordering::Release),
                None,
            )
            .map_err(|e| e.to_string())
    }
    fn capture(done: Arc<AtomicBool>, seconds: u64) -> Result<Vec<u8>, String> {
        let device = cpal::default_host()
            .default_input_device()
            .ok_or("no default input device")?;
        let supported = device.default_input_config().map_err(|e| e.to_string())?;
        let config = supported.config();
        let rate = config.sample_rate.0;
        let pcm = Bytes::default();
        macro_rules! start {
            ($ty:ty) => {
                stream::<$ty>(&device, &config, pcm.clone(), done.clone())?
            };
        }
        let stream = match supported.sample_format() {
            SampleFormat::I8 => start!(i8),
            SampleFormat::I16 => start!(i16),
            SampleFormat::I32 => start!(i32),
            SampleFormat::I64 => start!(i64),
            SampleFormat::U8 => start!(u8),
            SampleFormat::U16 => start!(u16),
            SampleFormat::U32 => start!(u32),
            SampleFormat::U64 => start!(u64),
            SampleFormat::F32 => start!(f32),
            SampleFormat::F64 => start!(f64),
            _ => return Err("unsupported default input sample format".into()),
        };
        stream.play().map_err(|e| e.to_string())?;
        let start = std::time::Instant::now();
        while !done.load(Ordering::Acquire) && start.elapsed() < Duration::from_secs(seconds) {
            std::thread::sleep(Duration::from_millis(10))
        }
        drop(stream);
        let samples = pcm.lock().map_err(|_| "microphone worker failed")?;
        pcm_wav(&samples, rate)
    }
    struct Stop(Arc<AtomicBool>);
    impl Drop for Stop {
        fn drop(&mut self) {
            self.0.store(true, Ordering::Release)
        }
    }
    pub async fn record(mut stop: watch::Receiver<bool>) -> Result<Vec<u8>, String> {
        let flag = Arc::new(AtomicBool::new(false));
        let guard = Stop(flag.clone());
        let mut worker = tokio::task::spawn_blocking(move || capture(flag, DURATION_SECONDS));
        let result = tokio::select! {
            output = &mut worker => output,
            _ = async { let _ = stop.wait_for(|s| *s).await; } => {
                drop(guard);
                worker.await
            }
        };
        result.map_err(|e| e.to_string())?
    }
}
pub async fn record_microphone(stop: watch::Receiver<bool>) -> Result<Vec<u8>, String> {
    if *stop.borrow() {
        return Ok(vec![]);
    }
    #[cfg(windows)]
    {
        windows::record(stop).await
    }
    #[cfg(target_os = "linux")]
    {
        record_pipewire(Path::new("pw-record"), stop, DURATION_SECONDS).await
    }
    #[cfg(not(any(windows, target_os = "linux")))]
    {
        Err("Microphone recording is unavailable on this platform".into())
    }
}
