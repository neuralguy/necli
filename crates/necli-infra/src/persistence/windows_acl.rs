//! Windows owner-only ACLs. Other platforms deliberately do nothing.
use std::{io, path::Path};

#[cfg(windows)]
#[allow(unsafe_code)]
fn _set_private_dacl(path: &Path, sid: &str, directory: bool) -> io::Result<()> {
    use std::{ffi::c_void, os::windows::ffi::OsStrExt, ptr::null_mut};
    type Ptr = *mut c_void;
    #[link(name = "advapi32")]
    unsafe extern "system" {
        fn ConvertStringSecurityDescriptorToSecurityDescriptorW(
            text: *const u16,
            revision: u32,
            descriptor: *mut Ptr,
            len: *mut u32,
        ) -> i32;
        fn GetSecurityDescriptorDacl(
            descriptor: Ptr,
            present: *mut i32,
            dacl: *mut Ptr,
            defaulted: *mut i32,
        ) -> i32;
        fn SetNamedSecurityInfoW(
            path: *mut u16,
            ty: u32,
            info: u32,
            owner: Ptr,
            group: Ptr,
            dacl: Ptr,
            sacl: Ptr,
        ) -> u32;
    }
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn LocalFree(handle: Ptr) -> Ptr;
    }
    struct Descriptor(Ptr);
    impl Drop for Descriptor {
        fn drop(&mut self) {
            // SAFETY: conversion allocated the descriptor with LocalAlloc.
            unsafe {
                LocalFree(self.0);
            }
        }
    }

    let inheritance = if directory { "OICI" } else { "" };
    let sddl: Vec<u16> = format!("D:P(A;{inheritance};FA;;;{sid})")
        .encode_utf16()
        .chain([0])
        .collect();
    let mut raw = null_mut();
    // SAFETY: both UTF-16 inputs are NUL terminated, every output pointer
    // references a live variable, and the DACL borrows the live descriptor.
    unsafe {
        if ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl.as_ptr(),
            1,
            &mut raw,
            null_mut(),
        ) == 0
        {
            return Err(io::Error::last_os_error());
        }
        let descriptor = Descriptor(raw);
        let (mut present, mut defaulted, mut dacl) = (0, 0, null_mut());
        if GetSecurityDescriptorDacl(descriptor.0, &mut present, &mut dacl, &mut defaulted) == 0 {
            return Err(io::Error::last_os_error());
        }
        if present == 0 || dacl.is_null() {
            return Err(io::Error::other("Private Windows ACL has no DACL"));
        }
        let mut name: Vec<u16> = path.as_os_str().encode_wide().collect();
        if name.contains(&0) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "embedded null byte",
            ));
        }
        name.push(0);
        let error = SetNamedSecurityInfoW(
            name.as_mut_ptr(),
            1,
            0x80000004,
            null_mut(),
            null_mut(),
            dacl,
            null_mut(),
        );
        if error != 0 {
            return Err(io::Error::from_raw_os_error(error as i32));
        }
    }
    Ok(())
}

fn read_sid(csv: &str) -> io::Result<String> {
    let bad = || io::Error::other("Cannot determine current Windows user SID for private ACL");
    let mut lines = csv.lines();
    let row = lines.next().ok_or_else(bad)?;
    if lines.next().is_some() {
        return Err(bad());
    }
    let mut fields = vec![String::new()];
    let mut quoted = false;
    let mut chars = row.chars().peekable();
    while let Some(c) = chars.next() {
        let field = fields.last_mut().unwrap();
        match c {
            '"' if quoted && chars.peek() == Some(&'"') => {
                chars.next();
                field.push('"');
            }
            '"' => quoted = !quoted,
            ',' if !quoted => fields.push(String::new()),
            _ => field.push(c),
        }
    }
    if fields.len() != 2 || !fields[1].starts_with("S-1-") {
        return Err(bad());
    }
    Ok(fields.pop().unwrap())
}

pub fn secure_private_path(path: &Path, directory: bool) -> io::Result<()> {
    #[cfg(not(windows))]
    {
        let _ = (path, directory);
        Ok(())
    }
    #[cfg(windows)]
    {
        secure_private_path_with(
            path,
            directory,
            || {
                std::process::Command::new("whoami")
                    .args(["/user", "/fo", "csv", "/nh"])
                    .output()
            },
            _set_private_dacl,
        )
    }
}

/// Resolve the current Windows identity, then perform a single ACL change.
pub fn secure_private_path_with(
    path: &Path,
    directory: bool,
    identity: impl FnOnce() -> io::Result<std::process::Output>,
    set_dacl: impl FnOnce(&Path, &str, bool) -> io::Result<()>,
) -> io::Result<()> {
    let output = identity()?;
    if !output.status.success() {
        return Err(io::Error::other(format!("whoami: {}", output.status)));
    }
    let sid = read_sid(&String::from_utf8_lossy(&output.stdout))?;
    set_dacl(path, &sid, directory)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn sid_csv_validation() {
        assert_eq!(read_sid("\"a,b\",\"S-1-123\"\r\n").unwrap(), "S-1-123");
        assert!(read_sid("a,S-1-123\nother,x").is_err());
        assert!(read_sid("a,S-2-1").is_err());
    }
}
