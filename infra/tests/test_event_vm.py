"""Offline checks for the personal VM provisioning boundary."""

import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import types
import unittest
from unittest.mock import mock_open, patch


EVENT = Path(__file__).resolve().parents[1] / "event"
SCRIPT = (EVENT / "bootstrap-vm.sh").read_text(encoding="utf-8")
BICEP = (EVENT / "vm.bicep").read_text(encoding="utf-8")
PYTHON_STAGES = re.findall(r" -c '\n(.*?)\n'", SCRIPT, re.DOTALL)


class EventVmTests(unittest.TestCase):
    def test_secret_bundle_accepts_common_password_and_rejects_weak_inputs_without_leaking(self):
        good = {"ssh_password": "Pilot-SSH-42!long", "jupyter_password": "Pilot-Lab-73!long"}
        cases = [
            (good, True),
            ({**good, "ssh_password": "short"}, False),
            ({**good, "jupyter_password": good["ssh_password"]}, True),
            ({**good, "ssh_password": good["ssh_password"] + "\nInjected"}, False),
            ({**good, "ssh_password": "a" * 20}, False),
            ({**good, "ssh_password": 123}, False),
            ({}, False),
        ]
        for bundle, valid in cases:
            with self.subTest(bundle_keys=list(bundle), valid=valid):
                result = subprocess.run(
                    [sys.executable, "-c", PYTHON_STAGES[0]],
                    input=json.dumps(bundle), text=True, capture_output=True, check=False,
                )
                self.assertEqual(result.returncode == 0, valid)
                for value in bundle.values():
                    if isinstance(value, str):
                        self.assertNotIn(value, result.stdout + result.stderr)
        result = subprocess.run(
            [sys.executable, "-c", PYTHON_STAGES[0]],
            input="malformed-json-private-marker", text=True, capture_output=True, check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("malformed-json-private-marker", result.stderr)

    def test_privileged_ssh_stage_and_unprivileged_jupyter_stage_receive_separate_secrets(self):
        secrets = {"ssh_password": "Pilot-SSH-42!long", "jupyter_password": "Pilot-Lab-73!long"}
        auth = types.ModuleType("jupyter_server.auth")
        auth.passwd = lambda value: "argon2:private-hash" if value == secrets["jupyter_password"] else None
        opened = mock_open()
        jupyter_input = io.StringIO()
        with patch.object(sys, "stdin", io.StringIO(json.dumps(secrets))), patch.object(sys, "stdout", jupyter_input):
            exec(compile(PYTHON_STAGES[1], "extract-jupyter-secret", "exec"), {})
        self.assertEqual(jupyter_input.getvalue(), secrets["jupyter_password"])
        ssh_input = io.StringIO()
        with patch.object(sys, "stdin", io.StringIO(json.dumps(secrets))), patch.object(sys, "stdout", ssh_input), \
                patch.object(sys, "argv", ["bootstrap", "participant"]):
            exec(compile(PYTHON_STAGES[3], "extract-ssh-secret", "exec"), {})
        self.assertEqual(ssh_input.getvalue(), f"participant:{secrets['ssh_password']}\n")
        with patch.dict(sys.modules, {"jupyter_server.auth": auth}), \
                patch.object(sys, "stdin", io.StringIO(jupyter_input.getvalue())), \
                patch.object(sys, "argv", ["bootstrap", "/home/participant", "pilot.swedencentral.cloudapp.azure.com"]), \
                patch("builtins.open", opened), patch("os.chmod") as chmod:
            exec(compile(PYTHON_STAGES[2], "unprivileged-jupyter-config", "exec"), {})
        config_text = "".join(call.args[0] for call in opened().write.call_args_list)
        for value in secrets.values():
            self.assertNotIn(value, config_text)
        config = json.loads(config_text)
        self.assertEqual(config["ServerApp"]["ip"], "127.0.0.1")
        self.assertEqual(config["ServerApp"]["port_retries"], 0)
        self.assertEqual(config["IdentityProvider"]["token"], "")
        self.assertTrue(config["PasswordIdentityProvider"]["password_required"])
        self.assertEqual(config["PasswordIdentityProvider"]["hashed_password"], "argon2:private-hash")
        chmod.assert_called_once_with("/home/participant/.jupyter/jupyter_server_config.json", 0o600)
        self.assertIn('runuser -u "$workshop_user" -- "$home/.venv/bin/python" -I -c', SCRIPT)
        self.assertIn("| /usr/sbin/chpasswd", SCRIPT)

    def test_boot_and_network_do_not_expose_secrets_identity_or_jupyter(self):
        boot = BICEP.split("var bootConfig = '''", 1)[1].split("'''", 1)[0]
        self.assertNotRegex(boot, r"(?i)password:|ssh_password|jupyter_password|github")
        self.assertIn("customData: base64(bootConfig)", BICEP)
        self.assertIn("disablePasswordAuthentication: true", BICEP)
        self.assertNotRegex(BICEP, r"(?m)^\s*identity\s*:")
        self.assertNotIn("adminPassword:", BICEP)
        ports = re.search(r"destinationPortRanges:\s*\[(.*?)\]", BICEP, re.DOTALL).group(1)
        self.assertEqual(re.findall(r"'(\d+)'", ports), ["80", "443"])
        self.assertIn("destinationPortRange: '22'", BICEP)
        self.assertIn("sourceAddressPrefix: sshSourceAddressPrefix", BICEP)
        self.assertNotIn("sourceAddressPrefix: '0.0.0.0/0'", BICEP)
        self.assertIn("name: 'DenyOtherInbound'", BICEP)
        self.assertIn("access: 'Deny'", BICEP)
        self.assertIn("param location string = resourceGroup().location", BICEP)

    def test_workshop_ssh_and_daemon_are_not_administrator_sessions(self):
        ssh = SCRIPT.split("cat > /etc/ssh/sshd_config.d/00-event.conf <<EOF\n", 1)[1].split("\nEOF", 1)[0]
        global_config, match = ssh.split("Match User $workshop_user", 1)
        self.assertIn("PermitRootLogin no", global_config)
        self.assertIn("AllowAgentForwarding no", global_config)
        self.assertIn("PasswordAuthentication no", global_config)
        self.assertIn("AuthenticationMethods password", match)
        self.assertIn("AllowTcpForwarding no", match)
        self.assertIn("MaxStartups 10:30:30", global_config)
        self.assertIn('id -Gn "$workshop_user"', SCRIPT)
        self.assertNotIn("usermod -aG sudo", SCRIPT)
        unit = SCRIPT.split("cat > /etc/systemd/system/workshop-jupyter.service <<EOF\n", 1)[1].split("\nEOF", 1)[0]
        self.assertIn("User=$workshop_user", unit)
        self.assertIn("WantedBy=multi-user.target", unit)
        self.assertIn("NoNewPrivileges=true", unit)
        self.assertNotIn("ssh.service", unit)
        self.assertIn("reverse_proxy 127.0.0.1:8888", SCRIPT)
        self.assertIn("cloud-init status --wait", SCRIPT)
        self.assertIn("systemctl is-active --quiet workshop-jupyter caddy fail2ban", SCRIPT)

    def test_uploaded_requirements_are_staged_at_the_correct_depth(self):
        requirements = (EVENT / "requirements-vm.txt").read_text(encoding="utf-8")
        include = next(line[3:] for line in requirements.splitlines() if line.startswith("-r "))
        stage = EVENT.parents[1] / ".workshop" / "vm" / "bootstrap"
        self.assertEqual((stage / include).resolve(), EVENT.parents[1] / "workshop-support" / "requirements.txt")
        self.assertIn('stage="$repo/.workshop/vm/bootstrap"', SCRIPT)
        self.assertIn('tar -C "$source_repo" -cf - .', SCRIPT)
        self.assertIn('runuser -u "$workshop_user" -- tar -C "$repo"', SCRIPT)
        self.assertIn("Bootstrap requires a trusted administrator staging directory.", SCRIPT)
        self.assertNotIn("chown -R", SCRIPT)
        self.assertNotRegex(SCRIPT, r"(?i)git clone|raw\.githubusercontent|github\.com/.*/archive")
        self.assertIn("set +x", SCRIPT)
        self.assertIn("set -euo pipefail", SCRIPT)
        self.assertIn("https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt", SCRIPT)
        self.assertNotIn("curl -s ", SCRIPT)
        self.assertIn("Secrets file must have mode 0600.", SCRIPT)

    def test_bootstrap_distinguishes_recoverable_cloud_init_warnings_from_failures(self):
        windows_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
        bash = str(windows_bash) if windows_bash.exists() else shutil.which("bash")
        if not bash:
            self.skipTest("Bash is not installed")
        wait_stage = SCRIPT.split("cloud_init_status=0\n", 1)[1].split("source /etc/os-release", 1)[0]
        code = (
            'set -euo pipefail\n'
            'die() { printf "%s\\n" "$1" >&2; exit 1; }\n'
            'cloud-init() { printf "cloud-init diagnostic\\n"; return "$CLOUD_INIT_TEST_STATUS"; }\n'
        )
        for result, continues in ((0, True), (2, True), (1, False), (127, False)):
            with self.subTest(cloud_init_status=result):
                command = f"CLOUD_INIT_TEST_STATUS={result}\n{code}cloud_init_status=0\n{wait_stage}echo ready\n"
                process = subprocess.run([bash, "-s"], input=command, capture_output=True, text=True, check=False)
                self.assertIn("cloud-init diagnostic", process.stderr)
                self.assertEqual(process.returncode == 0, continues)
                self.assertEqual("ready" in process.stdout, continues)
                if result == 2:
                    self.assertIn("recoverable errors", process.stderr)
                if not continues:
                    self.assertIn(f"exit status {result}", process.stderr)

    def test_bash_syntax_when_git_bash_is_available(self):
        bash = Path(r"C:\Program Files\Git\bin\bash.exe")
        if not bash.exists():
            self.skipTest("Git Bash is not installed")
        result = subprocess.run(
            [str(bash), "-n", str(EVENT / "bootstrap-vm.sh")],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
