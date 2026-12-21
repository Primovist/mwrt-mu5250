#!/bin/bash
# Run with GitHub CLI authenticated for repo access.
set -euo pipefail
repo=Primovist/mwrt-mu5250
umask 077
[[ $# == 1 ]] || { echo "Usage: bash upload-stock.sh u60-fw.tar.gz"; exit 1; }
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
if [[ $# -gt 0 ]]; then
  cp "$1" "$tmp/u60-fw.tar.gz"
  tar -tzf "$tmp/u60-fw.tar.gz" > "$tmp/list"
  for file in amss20.bin phy_ucode20.elf bdwlan.elf regdb.bin; do
    awk -F/ -v f="$file" '$NF==f {ok=1} END {exit !ok}' "$tmp/list" || { echo "Missing $file"; exit 1; }
  done
  (cd "$tmp" && shasum -a 256 u60-fw.tar.gz > u60-fw.tar.gz.sha256)
fi
[[ $(gh api user --jq .login) == Primovist ]] || { echo 'Sign in as Primovist'; exit 1; }
key="$HOME/.config/mwrt/stock.key"
mkdir -p "$(dirname "$key")"
if [[ ! -e "$key" ]]; then
  (set -C; openssl rand -hex 32 > "$key")
fi
grep -Eq '^[0-9a-f]{64}$' "$key"
cd "$tmp"
gpg --s2k-count 65011712 --no-autostart --no-symkey-cache --batch --pinentry-mode loopback --passphrase-fd 0 --cipher-algo AES256 --symmetric -o u60-fw.tar.gz.gpg u60-fw.tar.gz < "$key"
if gh release view stock -R "$repo" >/dev/null 2>&1; then
  gh release download stock -R "$repo" -p u60-fw.tar.gz.gpg -O existing.gpg
  gpg --s2k-count 65011712 --no-autostart --no-symkey-cache --batch --pinentry-mode loopback --passphrase-fd 0 --decrypt existing.gpg < "$key" | cmp - u60-fw.tar.gz
else
  gh release create stock -R "$repo" --prerelease --notes 'Encrypted WCN7850 input' u60-fw.tar.gz.gpg
fi
gh secret set MWRT_KEY -R "$repo" < "$key"
awk '{print $1}' u60-fw.tar.gz.sha256 | gh secret set MWRT_SHA256 -R "$repo"
echo "Keep a backup of $key"
echo "https://github.com/$repo/actions/workflows/mu5250.yml"
