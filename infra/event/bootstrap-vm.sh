#!/usr/bin/env bash
# 관리자의 SSH 키로 전체 저장소와 .env를 SFTP 업로드한 뒤 root로 실행합니다.
# sudo bash bootstrap-vm.sh --host <publicHost> --user <workshop-user> \
#   --repo /home/deploymentadmin/uploaded-repository --secrets-file /home/deploymentadmin/secrets.json
# 비밀 파일은 mode 0600의 일반 파일이며 ssh_password와 jupyter_password 문자열을 담는 JSON입니다.
# --secrets-file을 생략하면 동일한 JSON을 stdin으로 읽습니다. 비밀번호를 인수나 run-command에 넣지 않습니다.
# `/home/<user>/workshop`에 쓰는 작업은 참가자 권한으로만 실행합니다.
set +x
set -euo pipefail
umask 077

die() { printf '%s\n' "$1" >&2; exit 1; }
host='' workshop_user='' source_repo='' secrets_file=''
while (($#)); do
    (($# >= 2)) || die 'Each option requires a value.'
    case "$1" in
        --host) host=$2 ;;
        --user) workshop_user=$2 ;;
        --repo) source_repo=$2 ;;
        --secrets-file) secrets_file=$2 ;;
        *) die 'Unknown option.' ;;
    esac
    shift 2
done
[[ $EUID == 0 ]] || die 'Run as root through the separate SSH provisioning administrator.'
[[ $workshop_user =~ ^[a-z][a-z0-9_]{0,30}$ ]] || die 'Invalid workshop username.'
[[ $host =~ ^[a-z0-9][a-z0-9.-]+[a-z0-9]$ && $host == *.cloudapp.azure.com ]] || die 'Use the Azure public IP DNS FQDN.'
[[ $source_repo == /* && -d $source_repo && -f $source_repo/workshop-support/requirements.txt \
    && -f $source_repo/infra/event/requirements-vm.txt && -f $source_repo/.env ]] \
    || die 'Upload the complete repository and backend-specific .env first.'
if [[ -n $secrets_file ]]; then
    [[ $secrets_file == /* && -f $secrets_file && ! -L $secrets_file ]] || die 'Invalid secrets file.'
    [[ $(stat -c '%a' "$secrets_file") == 600 ]] || die 'Secrets file must have mode 0600.'
    [[ $(realpath "$secrets_file") != "$(realpath "$source_repo")/"* ]] \
        || die 'Keep the provisioning secret bundle outside the uploaded repository.'
    secret_json=$(cat -- "$secrets_file")
else
    secret_json=$(cat)
fi
trap 'unset secret_json' EXIT

# Validate before package installation or account mutation. Errors never include secret values.
printf '%s' "$secret_json" | /usr/bin/python3 -I -c '
import json, sys
try:
    data = json.load(sys.stdin)
    passwords = [data[key] for key in ("ssh_password", "jupyter_password")]
    if any(not isinstance(p, str) or len(p) < 8 or len(p) > 256 or
           any(c in p for c in "\r\n\0") or
           not all((any(c.islower() for c in p), any(c.isupper() for c in p),
                    any(c.isdigit() for c in p), any(not c.isalnum() for c in p)))
           for p in passwords):
        raise ValueError()
except (KeyError, TypeError, ValueError):
    sys.exit("Invalid secret bundle. Use passwords of 8 to 256 characters with mixed character classes.")
'

cloud_init_status=0
cloud-init status --wait >&2 || cloud_init_status=$?
case "$cloud_init_status" in
    0) ;;
    2) printf '%s\n' 'cloud-init completed with recoverable errors. Continuing with VM bootstrap checks.' >&2 ;;
    *) die "cloud-init failed with exit status $cloud_init_status." ;;
esac
source /etc/os-release
[[ $ID == ubuntu && $VERSION_ID == 24.04 ]] || die 'Ubuntu 24.04 is required.'
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3.12 python3.12-venv curl ca-certificates gnupg fail2ban
install -d -m 0755 /usr/share/keyrings
curl -fsSL https://dl.cloudsmith.io/public/caddy/stable/gpg.key \
    | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -fsSL https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt \
    -o /etc/apt/sources.list.d/caddy-stable.list
curl -fsSL https://packages.microsoft.com/keys/microsoft.asc \
    | gpg --dearmor --yes -o /usr/share/keyrings/microsoft-azure-cli.gpg
chmod 0644 /usr/share/keyrings/caddy-stable-archive-keyring.gpg \
    /usr/share/keyrings/microsoft-azure-cli.gpg /etc/apt/sources.list.d/caddy-stable.list
printf '%s\n' "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/microsoft-azure-cli.gpg] https://packages.microsoft.com/repos/azure-cli/ noble main" \
    > /etc/apt/sources.list.d/azure-cli.list
chmod 0644 /etc/apt/sources.list.d/azure-cli.list
apt-get update -qq
apt-get install -y -qq azure-cli caddy

home="/home/$workshop_user"
repo="$home/workshop"
if id "$workshop_user" >/dev/null 2>&1; then
    [[ $(id -u "$workshop_user") -ge 1000 && $(getent passwd "$workshop_user" | cut -d: -f6) == "$home" ]] \
        || die 'Refusing a system account or unexpected home.'
    [[ $(id -Gn "$workshop_user") == "$workshop_user" ]] \
        || die 'Existing workshop account must have only its private group, never administrator groups.'
else
    useradd --create-home --user-group --shell /bin/bash "$workshop_user"
fi
[[ $(realpath "$source_repo") != "$home" && $(realpath "$source_repo") != "$home/"* ]] \
    || die 'Bootstrap requires a trusted administrator staging directory.'
runuser -u "$workshop_user" -- chmod 0700 "$home"
runuser -u "$workshop_user" -- install -d -m 0700 "$repo"
tar -C "$source_repo" -cf - . \
    | runuser -u "$workshop_user" -- tar -C "$repo" --no-same-owner --no-same-permissions -xf -
runuser -u "$workshop_user" -- chmod 0600 "$repo/.env"
stage="$repo/.workshop/vm/bootstrap"
runuser -u "$workshop_user" -- install -d -m 0700 "$stage"
runuser -u "$workshop_user" -- install -m 0600 "$repo/infra/event/requirements-vm.txt" "$stage/requirements-vm.txt"
runuser -u "$workshop_user" -- python3.12 -m venv "$home/.venv"
runuser -u "$workshop_user" -- "$home/.venv/bin/python" -m pip install --quiet -r "$stage/requirements-vm.txt"
runuser -u "$workshop_user" -- install -d -m 0700 "$home/.jupyter"

printf '%s' "$secret_json" | /usr/bin/python3 -I -c '
import json, sys
sys.stdout.write(json.load(sys.stdin)["jupyter_password"])
' | runuser -u "$workshop_user" -- "$home/.venv/bin/python" -I -c '
import json, os, sys
from jupyter_server.auth import passwd
home, host = sys.argv[1:]
config = {
    "PasswordIdentityProvider": {"hashed_password": passwd(sys.stdin.read()), "password_required": True},
    "IdentityProvider": {"token": ""},
    "ServerApp": {"ip": "127.0.0.1", "port": 8888, "port_retries": 0,
                  "open_browser": False, "allow_remote_access": True,
                  "trust_xheaders": True, "root_dir": home + "/workshop",
                  "allow_origin": "https://" + host},
}
path = home + "/.jupyter/jupyter_server_config.json"
with open(path, "w", encoding="utf-8") as stream:
    json.dump(config, stream)
os.chmod(path, 0o600)
' "$home" "$host"
printf '%s' "$secret_json" | /usr/bin/python3 -I -c '
import json, sys
print(sys.argv[1] + ":" + json.load(sys.stdin)["ssh_password"])
' "$workshop_user" | /usr/sbin/chpasswd
unset secret_json

cat > /etc/ssh/sshd_config.d/00-event.conf <<EOF
PermitRootLogin no
AllowAgentForwarding no
PasswordAuthentication no
KbdInteractiveAuthentication no
MaxAuthTries 3
MaxStartups 10:30:30
Match User $workshop_user
    PasswordAuthentication yes
    AuthenticationMethods password
    AllowTcpForwarding no
    X11Forwarding no
    PermitTunnel no
Match all
EOF
sshd -t
sshd -T -C "user=$workshop_user,host=$host,addr=192.0.2.1" \
    | grep -x 'passwordauthentication yes' >/dev/null || die 'Workshop password SSH configuration failed.'
sshd -T -C "user=root,host=$host,addr=192.0.2.1" \
    | grep -x 'permitrootlogin no' >/dev/null || die 'Root SSH must remain disabled.'
sshd -T -C "user=$workshop_user,host=$host,addr=192.0.2.1" \
    | grep -x 'allowagentforwarding no' >/dev/null || die 'SSH agent forwarding must remain disabled.'
systemctl reload ssh
cat > /etc/fail2ban/jail.d/event.local <<'EOF'
[sshd]
enabled = true
backend = systemd
maxretry = 5
findtime = 10m
bantime = 15m
EOF
systemctl enable --now fail2ban
systemctl restart fail2ban

cat > /etc/systemd/system/workshop-jupyter.service <<EOF
[Unit]
Description=Personal workshop JupyterLab
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=$workshop_user
Group=$workshop_user
WorkingDirectory=$repo
Environment=HOME=$home
Environment=PATH=$home/.venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin
Environment=AZURE_TOKEN_CREDENTIALS=AzureCliCredential
ExecStart=$home/.venv/bin/jupyter lab --config=$home/.jupyter/jupyter_server_config.json
Restart=on-failure
RestartSec=5
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
[Install]
WantedBy=multi-user.target
EOF
cat > /etc/caddy/Caddyfile <<EOF
$host {
    reverse_proxy 127.0.0.1:8888
}
EOF
chmod 0644 /etc/systemd/system/workshop-jupyter.service /etc/caddy/Caddyfile
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
systemctl daemon-reload
systemctl enable workshop-jupyter caddy
systemctl restart workshop-jupyter caddy
for attempt in {1..60}; do
    if curl -fsS --max-time 5 http://127.0.0.1:8888/login >/dev/null; then break; fi
    sleep 2
done
curl -fsS --max-time 5 http://127.0.0.1:8888/login >/dev/null
systemctl is-active --quiet workshop-jupyter caddy fail2ban
# ACME may take time. Do not report success before the public certificate is usable.
curl -fsS --retry 20 --retry-delay 5 --retry-all-errors --max-time 15 "https://$host/login" >/dev/null
printf 'Ready: https://%s (workshop user: %s)\n' "$host" "$workshop_user"
