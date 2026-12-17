#!/bin/sh
set -eu

main() {
    if [ "$(uname -s):$(uname -m)" != Linux:x86_64 ]; then
        echo 'This installer requires Linux x86-64' >&2
        exit 1
    fi

    base=https://github.com/neuralguy/necli/releases/latest/download
    asset=necli-linux-x86_64
    bin=$HOME/.local/bin
    mkdir -p "$bin"
    tmp=$(mktemp -d "$bin/.necli.XXXXXXXX")
    trap 'rm -rf "$tmp"' EXIT
    curl -fsSL "$base/$asset" -o "$tmp/necli"
    curl -fsSL "$base/$asset.sha256" -o "$tmp/checksum"
    expected=$(cat "$tmp/checksum")
    actual=$(sha256sum < "$tmp/necli")
    if [ "$expected" != "${actual%% *}" ]; then
        echo 'SHA-256 mismatch. Installation cancelled' >&2
        exit 1
    fi
    chmod 755 "$tmp/necli"
    "$tmp/necli" --help >/dev/null
    mv -fT "$tmp/necli" "$bin/necli"

    case ":$PATH:" in
        *":$bin:"*) ;;
        *)
            shell=${SHELL:-sh}
            case "${shell##*/}" in
                zsh) rc=${ZDOTDIR:-$HOME}/.zshrc ;;
                bash) rc=$HOME/.bashrc ;;
                *) rc=$HOME/.profile ;;
            esac
            line='export PATH="$HOME/.local/bin:$PATH"'
            if ! grep -Fxq "$line" "$rc" 2>/dev/null; then
                printf '\n%s\n' "$line" >> "$rc"
            fi
            ;;
    esac
    echo "Installed $bin/necli. Run: necli cli"
}

main
