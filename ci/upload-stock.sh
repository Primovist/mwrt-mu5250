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
cd "$tmp"
echo 'This publishes the ORIGINAL archive to a PUBLIC GitHub release.'
read -r -p 'Type PUBLIC to proceed: ' answer
[[ "$answer" == PUBLIC ]] || exit 1
gh release create stock -R "$repo" --prerelease --notes 'MU5250 WCN7850 build input' u60-fw.tar.gz u60-fw.tar.gz.sha256
echo "https://github.com/$repo/actions/workflows/mu5250.yml"
