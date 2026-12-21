#!/bin/bash
# Run with GitHub CLI authenticated for repo and workflow.
set -euo pipefail
repo=Primovist/mwrt-firmware
src=Primovist/mwrt-mu5250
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
gh repo view "$repo" >/dev/null 2>&1 || gh repo create "$repo" --private --add-readme
[[ $(gh api "repos/$repo" --jq .visibility) == private ]] || { echo 'Private repository required'; exit 1; }
path=.github/workflows/mu5250.yml
if ! gh api "repos/$repo/contents/$path" >/dev/null 2>&1; then
  gh api "repos/$src/contents/ci/mu5250.yml" --jq .content > "$tmp/base64"
  gh api -X PUT "repos/$repo/contents/$path" -f message='Add private MU5250 build' -f content="$(tr -d '\n' < "$tmp/base64")" --silent
fi
if [[ $# -gt 0 ]]; then
  gh release create stock -R "$repo" --prerelease --notes 'Private WCN7850 input' "$tmp/u60-fw.tar.gz" "$tmp/u60-fw.tar.gz.sha256"
fi
echo "https://github.com/$repo/actions/workflows/mu5250.yml"
