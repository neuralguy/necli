use super::{UpdateInfo, UPDATE_CHECK_TIMEOUT};
use reqwest::blocking::Client;
use semver::Version;
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    io::{BufReader, Read, Write},
    path::Path,
    process::{Command, Stdio},
    time::Duration,
};
use tempfile::TempPath;

const API: &str = "https://api.github.com/repos/neuralguy/necli/releases/latest";
const DOWNLOAD: &str = "https://github.com/neuralguy/necli/releases/download";
const LIMIT: u64 = 256 * 1024 * 1024;
type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Deserialize)]
struct Release {
    tag_name: String,
    assets: Vec<Asset>,
}

#[derive(Deserialize)]
struct Asset {
    name: String,
    size: u64,
    digest: Option<String>,
}

fn client(connect_timeout: Duration) -> Result<Client> {
    Ok(Client::builder()
        .user_agent(concat!("necli/", env!("CARGO_PKG_VERSION")))
        .https_only(true)
        .connect_timeout(connect_timeout)
        .timeout(Duration::from_secs(180))
        .build()?)
}

fn latest(client: &Client) -> Result<Option<(String, Asset)>> {
    let name = match (env::consts::OS, env::consts::ARCH) {
        ("linux", "x86_64") => "necli-linux-x86_64",
        ("windows", "x86_64") => "necli-windows-x86_64.exe",
        _ => return Ok(None),
    };
    release(client)?.select(name, env!("CARGO_PKG_VERSION"))
}

fn release(client: &Client) -> Result<Release> {
    let response = client
        .get(API)
        .timeout(UPDATE_CHECK_TIMEOUT)
        .send()?
        .error_for_status()?;
    Ok(serde_json::from_reader(response.take(1024 * 1024))?)
}

pub fn newer_release() -> std::result::Result<Option<String>, String> {
    let fetch = || -> Result<Option<String>> {
        let release = release(&client(UPDATE_CHECK_TIMEOUT)?)?;
        Ok(release
            .newer_than(env!("CARGO_PKG_VERSION"))?
            .then_some(release.tag_name))
    };
    fetch().map_err(|error| error.to_string())
}

impl Release {
    fn newer_than(&self, current: &str) -> Result<bool> {
        let version = Version::parse(
            self.tag_name
                .strip_prefix('v')
                .ok_or("Invalid release tag")?,
        )?;
        Ok(version.pre.is_empty() && version.cmp_precedence(&Version::parse(current)?).is_gt())
    }

    fn select(self, name: &str, current: &str) -> Result<Option<(String, Asset)>> {
        if !self.newer_than(current)? {
            return Ok(None);
        }
        let asset = self
            .assets
            .into_iter()
            .find(|asset| asset.name == name)
            .ok_or("Missing executable")?;
        let digest = asset
            .digest
            .as_deref()
            .and_then(|s| s.strip_prefix("sha256:"))
            .ok_or("Missing SHA-256")?;
        if !(1..=LIMIT).contains(&asset.size)
            || digest.len() != 64
            || !digest.bytes().all(|c| c.is_ascii_hexdigit())
        {
            return Err("Invalid release metadata".into());
        }
        Ok(Some((self.tag_name, asset)))
    }
}

pub(super) fn check() -> Result<UpdateInfo> {
    let Some((tag, _)) = latest(&client(UPDATE_CHECK_TIMEOUT)?)? else {
        return Ok(UpdateInfo::default());
    };
    Ok(UpdateInfo {
        available: true,
        remote_sha: tag.clone(),
        branch: tag,
        commits: Vec::new(),
    })
}

impl Asset {
    fn stage(&self, dir: &Path, input: impl Read) -> Result<TempPath> {
        let mut file = tempfile::Builder::new()
            .prefix(".necli-")
            .suffix(env::consts::EXE_SUFFIX)
            .tempfile_in(dir)?;
        let mut hash = Sha256::new();
        let mut input = input.take(self.size + 1);
        let mut buffer = [0; 65536];
        loop {
            let count = input.read(&mut buffer)?;
            if count == 0 {
                break;
            }
            hash.update(&buffer[..count]);
            file.write_all(&buffer[..count])?;
        }
        if input.limit() != 1
            || self.digest.as_deref() != Some(&format!("sha256:{:x}", hash.finalize()))
        {
            return Err("Release size or SHA-256 mismatch".into());
        }
        file.as_file().sync_all()?;
        Ok(file.into_temp_path())
    }

    fn download(
        &self,
        tag: &str,
        path: &Path,
        mut fetch: impl FnMut(&str) -> Result<Box<dyn Read>>,
    ) -> Result<TempPath> {
        let dir = path.parent().ok_or("Missing executable directory")?;
        if fs::metadata(path)?.len() <= LIMIT {
            let old = fs::read(path)?;
            let patch = format!(
                "update-deltas/{}.{tag}.{:x}.zst",
                self.name,
                Sha256::digest(&old)
            );
            let delta = fetch(&patch).and_then(|response| {
                let mut decoder =
                    zstd::Decoder::with_ref_prefix(BufReader::new(response.take(self.size)), &old)?;
                decoder.window_log_max(29)?;
                self.stage(dir, decoder)
            });
            match delta {
                Ok(file) => return Ok(file),
                Err(error) => log::debug!("Using full release instead of delta: {error}"),
            }
        }
        self.stage(dir, fetch(&format!("{tag}/{}", self.name))?)
    }
}

fn replace(path: &Path, staged: TempPath) -> Result<()> {
    #[cfg(unix)]
    fs::set_permissions(&staged, fs::metadata(path)?.permissions())?;
    if !Command::new(&staged)
        .arg("--help")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()?
        .success()
    {
        return Err("Executable check failed".into());
    }
    #[cfg(windows)]
    {
        let backup = path.with_extension("exe.necli-old");
        if backup.try_exists()? {
            fs::remove_file(&backup)?;
        }
        fs::rename(path, &backup)?;
        if let Err(error) = staged.persist_noclobber(path) {
            fs::rename(&backup, path)?;
            return Err(error.into());
        }
    }
    #[cfg(not(windows))]
    staged.persist(path)?;
    Ok(())
}

pub(super) fn install(target: &str) -> Result<()> {
    let client = client(Duration::from_secs(5))?;
    let (tag, asset) = latest(&client)?
        .filter(|(tag, _)| tag == target)
        .ok_or("Release changed")?;
    let path = env::current_exe()?;
    let lock = fs::File::options()
        .create(true)
        .truncate(false)
        .write(true)
        .open(path.with_extension("necli-update.lock"))?;
    lock.try_lock()?;
    let staged = asset.download(&tag, &path, |name| {
        Ok(Box::new(
            client
                .get(format!("{DOWNLOAD}/{name}"))
                .send()?
                .error_for_status()?,
        ))
    })?;
    replace(&path, staged)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn asset(data: &[u8]) -> Asset {
        Asset {
            name: "app".into(),
            size: data.len() as u64,
            digest: Some(format!("sha256:{:x}", Sha256::digest(data))),
        }
    }

    #[test]
    fn offers_only_newer_stable_versions_for_matching_platform() {
        for (tag, offered) in [
            ("v4.10.0", true),
            ("v4.9.0", false),
            ("v4.8.9", false),
            ("v5.0.0-beta.1", false),
        ] {
            let release = Release {
                tag_name: tag.into(),
                assets: vec![asset(b"exe")],
            };
            assert_eq!(release.select("app", "4.9.0").unwrap().is_some(), offered);
        }
        let release = Release {
            tag_name: "v5.0.0".into(),
            assets: vec![asset(b"exe")],
        };
        assert!(release.select("other", "4.9.0").is_err());
    }

    #[test]
    fn reconstructs_delta_or_retries_with_verified_full_file() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("app");
        let old = b"previous executable content".repeat(5000);
        fs::write(&path, &old).unwrap();
        let mut new = old.clone();
        new[500] ^= 1;
        let mut encoder = zstd::Encoder::with_ref_prefix(Vec::new(), 3, &old).unwrap();
        encoder.write_all(&new).unwrap();
        let patch = encoder.finish().unwrap();
        assert!(patch.len() < new.len());
        for valid in [true, false] {
            let mut requests = Vec::new();
            let file = asset(&new)
                .download("v5.0.0", &path, |name| {
                    requests.push(name.to_owned());
                    let bytes = if requests.len() == 2 {
                        new.clone()
                    } else if valid {
                        patch.clone()
                    } else {
                        vec![0]
                    };
                    Ok(Box::new(std::io::Cursor::new(bytes)))
                })
                .unwrap();
            let mut expected = vec![format!(
                "update-deltas/app.v5.0.0.{:x}.zst",
                Sha256::digest(&old)
            )];
            if !valid {
                expected.push("v5.0.0/app".into());
            }
            assert_eq!(requests, expected);
            assert_eq!(fs::read(file).unwrap(), new);
        }
        assert!(asset(b"abc")
            .download("v5.0.0", &path, |_| Ok(Box::new(&b"bad"[..])))
            .is_err());
        assert_eq!(fs::read(path).unwrap(), old);
        assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 1);
    }

    #[cfg(windows)]
    #[test]
    fn replaces_running_windows_executable() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("app.exe");
        let system = std::path::PathBuf::from(env::var_os("SystemRoot").unwrap()).join("System32");
        fs::copy(system.join("ping.exe"), &path).unwrap();
        let mut running = Command::new(&path)
            .args(["-t", "127.0.0.1"])
            .stdout(Stdio::null())
            .spawn()
            .unwrap();
        let new = fs::read(system.join("curl.exe")).unwrap();
        let staged = asset(&new).stage(dir.path(), &new[..]).unwrap();
        let result = replace(&path, staged);
        running.kill().unwrap();
        running.wait().unwrap();
        result.unwrap();
        assert_eq!(fs::read(path).unwrap(), new);
    }

    #[cfg(unix)]
    #[test]
    fn replaces_running_program_only_after_successful_smoke_check() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("sh");
        fs::copy("/bin/sh", &path).unwrap();
        let mut running = Command::new(&path).stdin(Stdio::piped()).spawn().unwrap();
        let bad = b"#!/bin/sh\nexit 1\n";
        assert!(replace(&path, asset(bad).stage(dir.path(), &bad[..]).unwrap()).is_err());
        assert_eq!(fs::read(&path).unwrap(), fs::read("/bin/sh").unwrap());
        let new = b"#!/bin/sh\n[ \"$1\" = --help ]\n";
        replace(&path, asset(new).stage(dir.path(), &new[..]).unwrap()).unwrap();
        assert_eq!(fs::read(&path).unwrap(), new);
        assert!(running.try_wait().unwrap().is_none());
        assert!(running.wait().unwrap().success());
    }
}
