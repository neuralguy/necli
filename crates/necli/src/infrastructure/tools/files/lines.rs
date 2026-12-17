//! Stream through complete line batches, not a fresh UTF-8 conversion and
//! vector for each physical line. Retain only the unfinished line across reads.
use crate::application::lines::visit_lines;
use std::io::{self, BufRead};

pub(super) fn visit_source_lines(
    mut source: impl BufRead,
    keep_ends: bool,
    mut emit: impl FnMut(&str) -> bool,
) -> io::Result<()> {
    let mut carry = Vec::<u8>::new();
    loop {
        let bytes = match source.fill_buf() {
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            result => result?,
        };
        if bytes.is_empty() {
            if !carry.is_empty() {
                visit_lines(&String::from_utf8_lossy(&carry), keep_ends, &mut emit);
            }
            return Ok(());
        }
        let size = bytes.len();
        // Keep a trailing CR for a possible CRLF straddling this boundary.
        // On CR-only and Unicode text also split at complete non-LF separators.
        let end = bytes
            .iter()
            .rposition(|&b| b == b'\n')
            .map(|i| i + 1)
            .or_else(|| alternate_boundary(bytes))
            .unwrap_or(0);
        if end != 0 {
            let block = if carry.is_empty() {
                &bytes[..end]
            } else {
                carry.extend_from_slice(&bytes[..end]);
                &carry[..]
            };
            if !visit_lines(&String::from_utf8_lossy(block), keep_ends, &mut emit) {
                return Ok(());
            }
            carry.clear();
        }
        carry.extend_from_slice(&bytes[end..]);
        source.consume(size);
    }
}

fn alternate_boundary(bytes: &[u8]) -> Option<usize> {
    (0..bytes.len()).rev().find_map(|i| {
        let boundary = match bytes[i] {
            b'\r' => i + 1 < bytes.len(),
            0x0b | 0x0c | 0x1c..=0x1e => true,
            0x85 => bytes[..i].ends_with(&[0xc2]),
            0xa8 | 0xa9 => bytes[..i].ends_with(&[0xe2, 0x80]),
            _ => false,
        };
        boundary.then_some(i + 1)
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{BufReader, Cursor};

    #[test]
    fn tiny_buffers_preserve_utf8_crlf_and_extended_line_separators() {
        let data = "л\r\n\r日\u{85}c\u{2028}d\u{2029}\x0b\x0c\x1c\x1d\x1eend";
        for capacity in 1..=data.len() {
            let reader = || BufReader::with_capacity(capacity, Cursor::new(data));
            let mut rows = vec![];
            visit_source_lines(reader(), false, |line| {
                rows.push(line.to_owned());
                true
            })
            .unwrap();
            assert_eq!(
                rows,
                ["л", "", "日", "c", "d", "", "", "", "", "", "end"],
                "capacity {capacity}"
            );

            let mut preserved = String::new();
            visit_source_lines(reader(), true, |line| {
                preserved.push_str(line);
                true
            })
            .unwrap();
            assert_eq!(preserved, data);
        }
    }

    #[test]
    fn invalid_bytes_are_replaced_without_creating_phantom_final_lines() {
        let mut rows = vec![];
        visit_source_lines(Cursor::new(b"a\xff\n\r\nb\xfe\r"), false, |line| {
            rows.push(line.to_owned());
            true
        })
        .unwrap();
        assert_eq!(rows, ["a\u{fffd}", "", "b\u{fffd}"]);
    }
}
