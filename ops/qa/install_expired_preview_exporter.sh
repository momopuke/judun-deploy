#!/usr/bin/env bash
set -euo pipefail
umask 077
dir=/opt/judun-feature-qa
file=$dir/feature_terminal_hold_delivery.py
unit=judun-stage-feature-delivery.service
old=214433c560d005c6c3a20b4f7ba9df6763e09e9cd0942a018b60fa952e62ea17
new=6df023ad7a559307b81640acfb2f04dc57d0b4770a3b167daea3879eedd57d14
rev=bb447e1fc4b0dbb4f23aa95c8ed8b125cc9a77e2
trap 'echo "HOLD：第 $LINENO 行失敗，請貼回這一行與上一行錯誤。" >&2' ERR
[[ $EUID == 0 && $(realpath -e "$file") == "$file" && -f $file && $(stat -c %u:%h "$file") == 0:1 ]]
[[ $(stat -c %u "$dir") == 0 ]]
(( (8#$(stat -c %a "$dir") & 077) == 0 && (8#$(stat -c %a "$file") & 077) == 0 ))
systemctl is-active --quiet judun-stage-feature-delivery.timer
[[ $(systemctl show "$unit" -p ExecStartPost --value) == *"/usr/bin/python3 -I -B $file"* ]]
[[ $(systemctl show "$unit" -p ProtectSystem --value) == strict ]]
tmp=$(mktemp)
stage=
trap 'rm -f -- "$tmp"; if [[ -n $stage ]]; then rm -f -- "$stage"; fi' EXIT
curl -fsSL --proto '=https' --tlsv1.2 --retry 2 --max-time 45 "https://raw.githubusercontent.com/momopuke/judun-deploy/$rev/p3/feature_terminal_hold_delivery.py" -o "$tmp"
echo "$new  $tmp" | sha256sum -c -
exec 7</var/lib/judun-staging-pull/.lock 8</srv/judun-staging/.lock 9</var/lib/judun-stage-business-qa/qa.lock
for fd in 7 8 9; do flock -x -w 20 "$fd"; done
current=$(sha256sum "$file" | cut -d' ' -f1)
[[ $current == "$old" || $current == "$new" ]]
if [[ $current == "$old" ]]; then
  stage=$(mktemp "$dir/.hold-update.XXXXXXXX")
  install -o root -g root -m "$(stat -c %a "$file")" "$tmp" "$stage"
  echo "$new  $stage" | sha256sum -c -
  sync -f "$stage"
  mv -T -- "$stage" "$file"
  stage=
  sync -f "$dir"
fi
echo "$new  $file" | sha256sum -c -
echo FEATURE_HOLD_EXPORTER_INSTALLED
