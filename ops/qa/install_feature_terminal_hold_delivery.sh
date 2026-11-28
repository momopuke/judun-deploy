#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
[[ $(id -u) == 0 && $# == 0 ]]
D=$(mktemp -d)
T=/opt/judun-feature-qa
U=judun-stage-feature-delivery.service
DIR=/etc/systemd/system/$U.d
DROP=$DIR/96-terminal-hold.conf
FILE=$T/feature_terminal_hold_delivery.py
NEW_FILE=0; NEW_DROP=0; NEW_DIR=0; KEEP=0
cleanup(){
  rc=$?
  trap - EXIT
  if [[ $KEEP == 0 ]]; then
    [[ $NEW_DROP == 0 ]] || rm -f "$DROP"
    [[ $NEW_FILE == 0 ]] || rm -f "$FILE"
    [[ $NEW_DIR == 0 ]] || rmdir "$DIR"
    [[ $NEW_DROP == 0 ]] || systemctl daemon-reload
  fi
  rm -rf "$D"; exit "$rc"
}
trap cleanup EXIT
curl -fsSL --proto '=https' --tlsv1.2 --retry 2 --max-time 45 'https://raw.githubusercontent.com/momopuke/judun-deploy/27ebcd3ecb64d5b9b7947cb643b4b9f1ce92e27c/ops/qa/feature_terminal_hold_delivery.py' -o "$D/tool.py"
[[ $(git hash-object "$D/tool.py") == 0b3abfd70fd092adbf1e66fc0f5f70388aed5374 ]]
python3 -m py_compile "$D/tool.py"
python3 - "$T" "$DIR" "$DROP" "$FILE" <<'PY'
import pathlib,stat,hashlib,sys
t,dr,drop,file=map(pathlib.Path,sys.argv[1:])
def safe(p,kind,mode):
 s=p.lstat()
 if not(kind(s.st_mode) and s.st_uid==0 and not(s.st_mode&mode) and (kind!=stat.S_ISREG or s.st_nlink==1)):raise SystemExit('HOLD:UNSAFE_PATH')
safe(t,stat.S_ISDIR,0o077)
u=pathlib.Path('/etc/systemd/system/judun-stage-feature-delivery.service')
safe(u,stat.S_ISREG,0o022)
if hashlib.sha256(u.read_bytes()).hexdigest()!='0c39687712c6d0c9d93aea79b965e7c4ac783923c5828ce6ed58ef801d34420d':raise SystemExit('HOLD:ORIGINAL_UNIT_PIN')
for p,k,mode in ((dr,stat.S_ISDIR,0o022),(drop,stat.S_ISREG,0o022),(file,stat.S_ISREG,0o077)):
 if p.exists() or p.is_symlink():safe(p,k,mode)
PY
case "$(systemctl show "$U" -p ActiveState --value)" in inactive|failed) ;; *) echo 'HOLD:DELIVERY_ACTIVE'; exit 2;; esac
systemctl is-active --quiet judun-stage-feature-delivery.timer
systemctl show "$U" -p ExecStart --value | grep -Fq '/opt/judun-feature-qa/feature_delivery_worker.py'
systemctl show "$U" -p ProtectSystem --value | grep -qx strict
systemctl show "$U" -p NoNewPrivileges --value | grep -qx yes
cat > "$D/drop" <<'UNIT'
[Service]
ExecStartPost=-/usr/bin/python3 -I -B /opt/judun-feature-qa/feature_terminal_hold_delivery.py
UNIT
if [[ -e "$FILE" ]]; then cmp -s "$FILE" "$D/tool.py"; else install -o root -g root -m 700 "$D/tool.py" "$FILE"; NEW_FILE=1; fi
if [[ ! -d "$DIR" ]]; then install -d -o root -g root -m 755 "$DIR"; NEW_DIR=1; fi
if [[ -e "$DROP" ]]; then cmp -s "$DROP" "$D/drop"; else install -o root -g root -m 644 "$D/drop" "$DROP"; NEW_DROP=1; fi
systemd-analyze verify "$U"
systemctl daemon-reload
systemctl show "$U" -p ExecStart --value | grep -Fq '/opt/judun-feature-qa/feature_delivery_worker.py'
systemctl show "$U" -p ExecStartPost --value | grep -Fq '/opt/judun-feature-qa/feature_terminal_hold_delivery.py'
systemctl show "$U" -p ProtectSystem --value | grep -qx strict
systemctl show "$U" -p NoNewPrivileges --value | grep -qx yes
KEEP=1
echo 'FEATURE_TERMINAL_HOLD_HOOK_INSTALLED_NO_BUSINESS_QA'
echo 'FEATURE_HOLD_REMOTE_EXPORT_NOT_YET_VERIFIED'
