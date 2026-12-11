#!/usr/bin/env bash
set -euo pipefail
umask 077

usage() { printf 'Usage: %s <40-character-release-sha>\n' "$0" >&2; exit 2; }
[[ $# == 1 && "$1" =~ ^[0-9a-f]{40}$ ]] || usage
sha="$1"
home="${HOME:?HOME must be set}"
deploy_root="${QUANTEDGE_DEPLOY_ROOT:-$home/quantedge-preview}"
release="$deploy_root/releases/$sha"
unit_dir="$home/.config/systemd/user"
snapshot_dir="$home/trading-factory-closure/quantedge/universe-snapshots"
systemctl_bin="${SYSTEMCTL_BIN:-systemctl}"
files=(
  "quantedge-universe-capture-europe@.service"
  "quantedge-universe-capture-europe@.timer"
  "quantedge-universe-capture-us@.service"
  "quantedge-universe-capture-us@.timer"
)
timers=("quantedge-universe-capture-europe@$sha.timer" "quantedge-universe-capture-us@$sha.timer")
[[ -d "$release" ]] || { echo "release is not installed" >&2; exit 1; }
for file in "${files[@]}"; do
  [[ -f "$release/systemd/$file" ]] || { echo "release unit is missing: $file" >&2; exit 1; }
done

mkdir -p "$deploy_root/backups" "$unit_dir" "$snapshot_dir"
chmod 700 "$snapshot_dir"
backup="$(mktemp -d "$deploy_root/backups/universe-capture.XXXXXXXX")"
chmod 700 "$backup"
had=()
for index in "${!files[@]}"; do
  target="$unit_dir/${files[$index]}"
  if [[ -e "$target" || -L "$target" ]]; then
    had[$index]=1
    cp -a "$target" "$backup/file.$index"
  else
    had[$index]=0
  fi
done
enabled=()
active=()
for index in "${!timers[@]}"; do
  if "$systemctl_bin" --user is-enabled "${timers[$index]}" >/dev/null 2>&1; then enabled[$index]=1; else enabled[$index]=0; fi
  if "$systemctl_bin" --user is-active "${timers[$index]}" >/dev/null 2>&1; then active[$index]=1; else active[$index]=0; fi
done
{
  printf 'release_sha=%s\n' "$sha"
  for index in "${!files[@]}"; do printf 'had_%s=%s\n' "$index" "${had[$index]}"; done
  for index in "${!timers[@]}"; do
    printf 'timer_%s_enabled=%s\ntimer_%s_active=%s\n' "$index" "${enabled[$index]}" "$index" "${active[$index]}"
  done
} > "$backup/state"
chmod 600 "$backup/state"
(cd "$backup"; for index in "${!files[@]}"; do if [[ "${had[$index]}" == 1 ]]; then sha256sum "file.$index"; fi; done > SHA256SUMS)
chmod 600 "$backup/SHA256SUMS"

changed=0
rollback() {
  rc=$?
  trap - EXIT
  if (( rc != 0 && changed )); then
    for index in "${!timers[@]}"; do
      (( ${active[$index]} )) || "$systemctl_bin" --user stop "${timers[$index]}" >/dev/null 2>&1 || true
      (( ${enabled[$index]} )) || "$systemctl_bin" --user disable "${timers[$index]}" >/dev/null 2>&1 || true
    done
    for index in "${!files[@]}"; do
      target="$unit_dir/${files[$index]}"
      if (( had[$index] )); then cp -a "$backup/file.$index" "$target"; else rm -f "$target"; fi
    done
    "$systemctl_bin" --user daemon-reload >/dev/null 2>&1 || true
    for index in "${!timers[@]}"; do
      (( ${enabled[$index]} )) && "$systemctl_bin" --user enable "${timers[$index]}" >/dev/null 2>&1 || true
      (( ${active[$index]} )) && "$systemctl_bin" --user start "${timers[$index]}" >/dev/null 2>&1 || true
    done
  fi
  exit "$rc"
}
trap rollback EXIT
for index in "${!files[@]}"; do
  source="$release/systemd/${files[$index]}"
  target="$unit_dir/${files[$index]}"
  if [[ -e "$target" || -L "$target" ]]; then
    cmp -s "$source" "$target" || { echo "existing unit differs and was preserved: $target" >&2; exit 1; }
  else
    install -m 0644 "$source" "$target"
    changed=1
  fi
done
"$systemctl_bin" --user daemon-reload
changed=1
for timer in "${timers[@]}"; do "$systemctl_bin" --user enable --now "$timer"; done
for timer in "${timers[@]}"; do
  "$systemctl_bin" --user is-enabled --quiet "$timer"
  "$systemctl_bin" --user is-active --quiet "$timer"
done
trap - EXIT
printf 'Forward-only universe capture timers enabled; snapshots remain pending approval; PAPER stays disabled; backup=%s\n' "$backup"
