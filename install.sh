#!/bin/sh
set -eu

main() {
    if [ "$(uname -s):$(uname -m)" != Linux:x86_64 ]; then
        echo 'This installer requires Linux x86-64' >&2
        exit 1
    fi

    base=https://github.com/neuralguy/necli/releases/download
    asset=necli-linux-x86_64
    bin=$HOME/.local/bin
    mkdir -p "$bin"
    tmp=$(mktemp -d "$bin/.necli.XXXXXXXX")
    trap 'rm -rf "$tmp"' EXIT
    curl -fsSL https://api.github.com/repos/neuralguy/necli/releases/latest -o "$tmp/release"
    tag=$(awk -v RS='[,{]' -F'"' '$2 == "tag_name" { print $4; exit }' "$tmp/release")
    expected=$(awk -v RS='[,{]' -F'"' -v asset="$asset" '
        $2 == "name" { found = ($4 == asset) }
        found && $2 == "digest" { sub(/^sha256:/, "", $4); print $4; exit }
    ' "$tmp/release")
    test -n "$tag" && test -n "$expected" || { echo 'Missing release metadata' >&2; exit 1; }
    curl -fsSL "$base/$tag/$asset" -o "$tmp/necli"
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
