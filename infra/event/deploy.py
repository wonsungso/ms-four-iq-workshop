"""Independent event deployment phases. Local state stays in local-only/event-config.

Example: python infra/event/deploy.py validate
Run preflight before backend or vm. configure --component data/fabric/vm is independent.
web-key requires a manually mapped resource ID and a local key file, never a key argument.
web-keys loads keys/web-iq-keys.json by HoL name; --key-dir remains a legacy option.
No phase changes the Azure CLI default subscription or uploads operator credentials.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIRECTORY = Path("local-only") / "event-config"
DEFAULT_MANIFEST = str(CONFIG_DIRECTORY / "hol-subscriptions.json")
DEFAULT_STATE_DIR = str(CONFIG_DIRECTORY / "state")
DEFAULT_KEYS_FILE = str(CONFIG_DIRECTORY / "keys" / "web-iq-keys.json")
OWNER_TAG = "workshop-event-owner"
EXCLUDED = {".git", ".azure", "local-only", "__pycache__", ".venv", "node_modules",
            ".pytest_cache", ".mypy_cache", ".ruff_cache", ".idea"}
SENSITIVE_VALUES = set()


class DeploymentError(RuntimeError):
    pass


class Blocked(DeploymentError):
    pass


def guid(value):
    if not isinstance(value, str):
        raise DeploymentError("Object and subscription IDs must be UUID strings.")
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise DeploymentError("Invalid object or subscription UUID.") from None


def validate_manifest(raw, operator_test=False):
    allowed = {"hostingSubscriptionId", "location", "operatorObjectId", "fabricAdminUpn", "workshopUserName", "participants"}
    if not isinstance(raw, dict) or set(raw) - allowed:
        raise DeploymentError("Invalid manifest fields.")
    result = dict(raw)
    for key in ("hostingSubscriptionId", "operatorObjectId"):
        result[key] = guid(raw.get(key))
    result["location"] = raw.get("location", "swedencentral")
    if result["location"] != "swedencentral":
        raise DeploymentError("This approved pilot is restricted to swedencentral.")
    result["workshopUserName"] = raw.get("workshopUserName", "workshop")
    if not isinstance(result["workshopUserName"], str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,19}", result["workshopUserName"]):
        raise DeploymentError("workshopUserName must be a short lowercase Linux username.")
    if result["workshopUserName"] == "deploymentadmin":
        raise DeploymentError("Workshop user and provisioning administrator must be different.")
    if not isinstance(raw.get("fabricAdminUpn"), str) or not re.fullmatch(r"[^@\s]+@[^@\s]+", raw["fabricAdminUpn"]):
        raise DeploymentError("fabricAdminUpn is required.")
    if not isinstance(raw.get("participants"), list) or not raw["participants"]:
        raise DeploymentError("At least one participant is required.")
    names, subscriptions, participants = set(), set(), []
    for item in raw["participants"]:
        if not isinstance(item, dict) or set(item) - {"name", "subscriptionId", "participantObjectId", "webIqKeyFile"}:
            raise DeploymentError("Invalid participant fields.")
        name = item.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,19}", name):
            raise DeploymentError("Participant name must be a short lowercase Linux username.")
        sub = guid(item.get("subscriptionId"))
        if name in names or sub in subscriptions:
            raise DeploymentError("Duplicate participant name or backend subscription.")
        names.add(name)
        subscriptions.add(sub)
        oid = item.get("participantObjectId")
        if not oid and not operator_test:
            raise DeploymentError("participantObjectId required unless --operator-test is explicit.")
        participant = dict(item, subscriptionId=sub,
                           participantObjectId=guid(oid) if oid else result["operatorObjectId"])
        if "webIqKeyFile" in item and (not isinstance(item["webIqKeyFile"], str) or not Path(item["webIqKeyFile"]).is_absolute()):
            raise DeploymentError("webIqKeyFile must be an absolute ignored local path.")
        participants.append(participant)
    result["participants"] = participants
    return result


def private_path(path, root=ROOT, must_exist=False):
    path = Path(path)
    if not path.is_absolute():
        path = root / path
    if path.is_symlink():
        raise DeploymentError("Secret paths must not be symlinks.")
    path = path.resolve()
    try:
        relative = path.relative_to(root.resolve())
        path.relative_to((root / CONFIG_DIRECTORY).resolve())
    except ValueError:
        raise DeploymentError("Event configuration and runtime paths must be under local-only/event-config.") from None
    rel = relative.as_posix()
    tracked = subprocess.run(["git", "ls-files", "--", rel], cwd=root, capture_output=True, text=True, check=True)
    ignored = subprocess.run(["git", "check-ignore", "--quiet", "--", rel], cwd=root, capture_output=True)
    if tracked.stdout.strip() or ignored.returncode != 0:
        raise DeploymentError("Refusing tracked or nonignored runtime/secret path.")
    if must_exist and (not path.is_file() or path.is_symlink()):
        raise DeploymentError("Required private input file is missing.")
    return path


def secure_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    if path.is_symlink():
        raise DeploymentError("Refusing symlink output.")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(text)
    os.chmod(path, 0o600)
    if os.name == "nt":
        # Windows chmod does not restrict ACLs. Remove inherited access.
        who = subprocess.run(["whoami"], capture_output=True, text=True, check=True).stdout.strip()
        check = subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"{who}:(F)"],
                               capture_output=True, check=False)
        if check.returncode:
            raise DeploymentError("Unable to restrict private file ACL.")


def read_private(path):
    path = private_path(path, must_exist=True)
    if os.name != "nt" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise DeploymentError("Private input file must have mode 0600.")
    value = path.read_text(encoding="utf-8").strip()
    if path.suffix != ".pub" and value:
        SENSITIVE_VALUES.add(value)
    return value


def load_shared_password(path):
    if not path:
        raise DeploymentError("VM configuration requires --password-file with a private local password file.")
    password = read_private(path)
    if (not 8 <= len(password) <= 256 or any(c in password for c in "\r\n\0")
            or not all((any(c.islower() for c in password), any(c.isupper() for c in password),
                        any(c.isdigit() for c in password), any(not c.isalnum() for c in password)))):
        raise DeploymentError("Common password must contain 8 to 256 characters with lowercase, uppercase, digits and symbols.")
    return password


def validate_web_key(key):
    if (not isinstance(key, str) or not key or key == "your-web-iq-key"
            or key.startswith("<") or any(c.isspace() or c == "\0" for c in key)):
        raise DeploymentError("Web IQ keys must be nonempty issued key strings, without whitespace or placeholders.")
    SENSITIVE_VALUES.add(key)
    return key


def load_web_keys(path, known_names, required_names):
    def unique_entries(pairs):
        result = {}
        for name, value in pairs:
            if name in result:
                raise DeploymentError("Duplicate HoL name in Web IQ key JSON.")
            result[name] = value
        return result

    try:
        values = json.loads(read_private(path), object_pairs_hook=unique_entries)
    except json.JSONDecodeError:
        raise DeploymentError("Invalid Web IQ key JSON. Key values are not displayed.") from None
    if not isinstance(values, dict):
        raise DeploymentError("Web IQ key JSON must be an object keyed by HoL subscription-list names.")
    if set(values) - known_names:
        raise DeploymentError("Web IQ key JSON contains a name absent from the HoL subscription list.")
    if required_names - set(values):
        raise DeploymentError("Web IQ key JSON is missing one or more selected HoL names.")
    return {name: validate_web_key(key) for name, key in values.items()}


def redact(text):
    for value in SENSITIVE_VALUES:
        text = text.replace(value, "[REDACTED]")
    return re.sub(
        r'(?i)((?:access_token|refresh_token|x-apikey|password|client_secret)\s*["\']?\s*[:=]\s*["\']?)[^\s,"\'}]+',
        r"\1[REDACTED]", text,
    )


def run(command, *, cwd=ROOT, env=None, timeout=3600):
    try:
        proc = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True,
                              encoding="utf-8", timeout=timeout)
    except OSError as exc:
        raise DeploymentError(f"Command unavailable: {exc.strerror}") from None
    except subprocess.TimeoutExpired:
        raise DeploymentError(f"Command timed out after {timeout} seconds.") from None
    if proc.returncode:
        raise DeploymentError(f"Command failed (exit {proc.returncode}): {redact(proc.stderr or proc.stdout)}")
    return proc.stdout


def az(subscription, *args):
    executable = shutil.which("az")
    if not executable:
        raise DeploymentError("Azure CLI is required.")
    return json.loads(run([executable, *args, "--subscription", subscription,
                           "--only-show-errors", "--output", "json"]))


def assert_owner(group, owner):
    if group.get("tags", {}).get(OWNER_TAG) != owner:
        raise DeploymentError("Resource group ownership collision. Refusing to adopt existing resources.")


def fixture_counts(repo):
    return {index: sum(bool(line.strip()) for line in
                      (repo / "data" / "index-data" / f"{index}-exported.jsonl").read_text(encoding="utf-8").splitlines())
            for index in ("hrdocs", "healthdocs")}


def verify_counts(expected, actual):
    if actual != expected:
        raise DeploymentError("Search fixture document counts do not match. Data setup failed.")


def validate_mapping(expected, supplied):
    if not expected or expected.rstrip("/").casefold() != supplied.rstrip("/").casefold():
        raise DeploymentError("Web IQ resource ID does not match this participant's deployed account.")


def assert_safe_changes(changes, allowed_nsg_id=None):
    if not changes:
        raise DeploymentError("ARM preview returned no change evidence.")
    for change in changes:
        if change.get("changeType") in ("Create", "NoChange", "Ignore"):
            continue
        approved = ({allowed_nsg_id.casefold(),
                     (allowed_nsg_id + "/securityRules/ApprovedSsh").casefold(),
                     (allowed_nsg_id + "/securityRules/PublicWeb").casefold()} if allowed_nsg_id else set())
        if change.get("changeType") == "Modify" and change.get("resourceId", "").casefold() in approved:
            continue
        raise DeploymentError("ARM preview would modify or delete an unapproved resource.")


def ssh_source(value):
    if not value:
        raise Blocked("Provide an explicitly approved --ssh-source IPv4 address or CIDR.")
    try:
        network = ipaddress.ip_network(value, strict=False)
    except ValueError:
        raise DeploymentError("Invalid SSH source IPv4 address or CIDR.") from None
    if network.version != 4:
        raise DeploymentError("The personal VM public endpoint requires an IPv4 SSH source.")
    return str(network)


def parameter_hash(parameters):
    return hashlib.sha256(json.dumps(parameters, sort_keys=True).encode()).hexdigest()


def copy_repository(destination):
    """Prepare a local operator workspace, never an upload source."""
    destination.mkdir(parents=True, exist_ok=True)
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in EXCLUDED and not (Path(base) / d).is_symlink()]
        relative = Path(base).relative_to(ROOT)
        target = destination / relative
        target.mkdir(parents=True, exist_ok=True)
        for name in files:
            source = Path(base) / name
            if name.startswith(".env") or name == "root.env" or source.is_symlink() or name.endswith((".pyc", ".log", ".pem", ".key")):
                continue
            ignored = subprocess.run(["git", "check-ignore", "--quiet", "--", source.relative_to(ROOT).as_posix()],
                                     cwd=ROOT, capture_output=True)
            if ignored.returncode == 0:
                continue
            if source.suffix == ".sh":
                (target / name).write_bytes(source.read_bytes().replace(b"\r\n", b"\n"))
            else:
                shutil.copy2(source, target / name)


VM_SOURCE_PATHS = (
    "README.md", "azure.yaml", "assets", "data", "labs", "workshop-support",
    "infra/create-lakehouse.py", "infra/recreate-fabric-ontology.py",
    "infra/configure-work-iq.py",
    "infra/event/bootstrap-vm.sh", "infra/event/requirements-vm.txt",
    "infra/event/verify_notebooks.py",
)


def build_vm_archive(destination, source_commit, participant_env):
    if not source_commit or not re.fullmatch(r"[a-f0-9]{40}", source_commit):
        raise DeploymentError("Specify a reviewed full Git commit SHA with --source-commit.")
    source = subprocess.run(
        ["git", "archive", "--format=tar", source_commit, "--", *VM_SOURCE_PATHS],
        cwd=ROOT, capture_output=True, check=False,
    )
    if source.returncode:
        raise DeploymentError("Could not archive the reviewed Git commit. Verify that it contains the VM source files.")
    bootstrap = "infra/event/bootstrap-vm.sh"
    with tarfile.open(fileobj=io.BytesIO(source.stdout), mode="r:") as committed:
        expected = (ROOT / bootstrap).read_bytes().replace(b"\r\n", b"\n")
        for member in committed.getmembers():
            path = PurePosixPath(member.name)
            if (path.is_absolute() or ".." in path.parts or "\\" in member.name
                    or not (member.isdir() or member.isfile())):
                raise DeploymentError("Unsafe path or file type in the reviewed Git commit.")
            if (any(part.startswith(".env") or part in EXCLUDED for part in path.parts)
                    or path.suffix.lower() in {".pem", ".key", ".log", ".pyc"}):
                raise DeploymentError("Private or generated path in the reviewed VM source.")
        script = committed.extractfile(bootstrap)
        if script is None or script.read().replace(b"\r\n", b"\n") != expected:
            raise DeploymentError("The reviewed commit must contain the current VM bootstrap.")
        secure_write(destination, "")
        with tarfile.open(destination, mode="w:gz") as archive:
            for member in committed.getmembers():
                if member.name == bootstrap:
                    member.size = len(expected)
                    archive.addfile(member, io.BytesIO(expected))
                elif member.isfile():
                    archive.addfile(member, committed.extractfile(member))
            entry = tarfile.TarInfo(".env")
            entry.mode = 0o600
            entry.size = len(participant_env)
            archive.addfile(entry, io.BytesIO(participant_env))


class Event:
    def __init__(self, args):
        self.args = args
        manifest_path = private_path(args.manifest, must_exist=True)
        self.manifest = validate_manifest(json.loads(manifest_path.read_text(encoding="utf-8")), args.operator_test)
        self.directory = private_path(args.state_dir)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = private_path(self.directory / "state.json")
        fingerprint = hashlib.sha256(json.dumps(self.manifest, sort_keys=True).encode()).hexdigest()
        if self.path.exists():
            self.state = json.loads(self.path.read_text(encoding="utf-8"))
            if self.state["manifestHash"] != fingerprint:
                raise DeploymentError("Manifest changed. Use a new ignored state directory.")
        else:
            self.state = {"manifestHash": fingerprint, "owner": uuid.uuid4().hex[:12], "participants": {}}
        self.owner = self.state["owner"]
        for p in self.manifest["participants"]:
            private_path(self.env_path(p))
            if p.get("webIqKeyFile"):
                private_path(p["webIqKeyFile"], must_exist=True)
            self.state["participants"].setdefault(p["name"], {"phases": {}, "outputs": {}})
        self.save()

    def save(self):
        secure_write(self.path, json.dumps(self.state, indent=2))

    def entry(self, p):
        return self.state["participants"][p["name"]]

    def repo(self, p):
        return self.directory / p["name"] / "repository"

    def env_path(self, p):
        return self.directory / p["name"] / ".env"

    def env_read(self, p):
        from dotenv import dotenv_values
        values = dict(dotenv_values(self.env_path(p))) if self.env_path(p).exists() else {}
        if values.get("WEB_IQ_KEY"):
            SENSITIVE_VALUES.add(values["WEB_IQ_KEY"])
        return values

    def env_write(self, p, values):
        data = self.env_read(p)
        data.update(values)
        secure_write(self.env_path(p), "".join(f"{k}={json.dumps(str(v or ''), ensure_ascii=False)}\n" for k, v in data.items()))

    def phase(self, p, phase, action):
        entry = self.entry(p)
        entry["phases"][phase] = {"status": "running"}
        self.save()
        try:
            action(p)
        except DeploymentError as exc:
            entry["phases"][phase] = {"status": "blocked" if isinstance(exc, Blocked) else "failed", "error": str(exc)}
            self.save()
            raise
        except Exception as exc:
            error = f"{type(exc).__name__}: {redact(str(exc))}"
            entry["phases"][phase] = {"status": "failed", "error": error}
            self.save()
            raise DeploymentError(error) from None
        entry["phases"][phase] = {"status": "succeeded"}
        self.save()

    def require(self, p, phase):
        if self.entry(p)["phases"].get(phase, {}).get("status") != "succeeded":
            raise Blocked(f"Missing gate: successful {phase} phase.")

    def preflight(self):
        subscriptions = {self.manifest["hostingSubscriptionId"]} | {p["subscriptionId"] for p in self.manifest["participants"]}
        accounts = [az(s, "account", "show") for s in sorted(subscriptions)]
        if len({a["tenantId"] for a in accounts}) != 1 or any(a["state"] != "Enabled" for a in accounts):
            raise DeploymentError("Subscriptions must be enabled and in the same tenant.")
        identity = json.loads(run([shutil.which("az"), "ad", "signed-in-user", "show", "--output", "json", "--only-show-errors"]))
        if guid(identity["id"]) != self.manifest["operatorObjectId"]:
            raise DeploymentError("Azure CLI signed-in user must match operatorObjectId.")
        for s in sorted(subscriptions):
            for provider in ("Microsoft.Search", "Microsoft.CognitiveServices", "Microsoft.Fabric", "Microsoft.WebIQ"):
                if az(s, "provider", "show", "--namespace", provider)["registrationState"] != "Registered":
                    raise Blocked(f"Provider {provider} is not registered. Register explicitly outside this tool.")
            usages = az(s, "cognitiveservices", "usage", "list", "--location", self.manifest["location"])
            by_name = {usage["name"]["value"]: usage for usage in usages}
            for model, required in (("gpt-5.4", 200), ("text-embedding-3-large", 30)):
                usage = by_name.get(f"OpenAI.GlobalStandard.{model}")
                if not usage or usage["limit"] - usage["currentValue"] < required:
                    raise Blocked(f"Insufficient or unavailable GlobalStandard quota for {model}.")
        host_subscription = self.manifest["hostingSubscriptionId"]
        skus = az(host_subscription, "vm", "list-skus", "--location", self.manifest["location"],
                  "--resource-type", "virtualMachines", "--size", self.args.vm_size, "--all")
        sku = next((s for s in skus if s["name"] == self.args.vm_size), None)
        if not sku or any(r["type"] == "Location" for r in sku.get("restrictions", [])):
            raise Blocked("Selected VM SKU is unavailable in the hosting subscription and region.")
        capabilities = {c["name"]: c["value"] for c in sku["capabilities"]}
        required_cores = int(capabilities["vCPUs"]) * len(self.manifest["participants"])
        scope = f"/subscriptions/{host_subscription}/providers/Microsoft.Compute/locations/{self.manifest['location']}"
        quotas = {q["name"]: q["properties"]["limit"]["value"]
                  for q in az(host_subscription, "quota", "list", "--scope", scope)}
        usage = {u["name"]: u["properties"]["usages"]["value"]
                 for u in az(host_subscription, "quota", "usage", "list", "--scope", scope)}
        for family in ("cores", sku["family"]):
            if family not in quotas or family not in usage or quotas[family] - usage[family] < required_cores:
                raise Blocked(f"Insufficient or unavailable hosting VM quota for {family}.")
        self.state["preflight"] = {"status": "succeeded", "tenantId": accounts[0]["tenantId"]}
        self.save()

    def group(self, p, kind):
        subscription = self.manifest["hostingSubscriptionId"] if kind == "vm" else p["subscriptionId"]
        recorded = (self.entry(p)["outputs"].get(kind)
                    or self.entry(p)["outputs"].get(f"preview-{kind}"))
        if recorded:
            if recorded["subscriptionId"] != subscription:
                raise DeploymentError("Recorded resource group belongs to a different subscription.")
            name = recorded["resourceGroup"]
        else:
            name = f"rg-event-{self.owner}"
        exists = az(subscription, "group", "exists", "--name", name)
        if exists:
            assert_owner(az(subscription, "group", "show", "--name", name), self.owner)
        else:
            az(subscription, "group", "create", "--name", name, "--location", self.manifest["location"],
               "--tags", f"{OWNER_TAG}={self.owner}", "workshop-track=event")
        return subscription, name

    def deploy(self, p, kind, parameters):
        if self.state.get("preflight", {}).get("status") != "succeeded":
            raise Blocked("Run successful preflight before deployment.")
        self.require(p, f"preview-{kind}")
        preview = self.entry(p)["outputs"].get(f"preview-{kind}", {})
        if (preview.get("parameterHash") != parameter_hash(parameters)
                or preview.get("templateHash") != self.template_hash(kind)):
            raise Blocked("Deployment parameters or template changed. Run the matching preview again.")
        sub, group = self.group(p, "vm" if kind == "network" else kind)
        parameter_file = self.parameter_file(p, kind, parameters)
        result = az(sub, "deployment", "group", "create", "--resource-group", group, "--name", f"event-{kind}-{p['name']}",
                    "--template-file", str(ROOT / "infra" / "event" / f"{kind}.bicep"), "--parameters", f"@{parameter_file}")
        if result["properties"].get("provisioningState") != "Succeeded":
            raise DeploymentError("ARM deployment did not succeed.")
        outputs = {k: v["value"] for k, v in result["properties"]["outputs"].items()}
        self.entry(p)["outputs"][kind] = dict(outputs, resourceGroup=group, subscriptionId=sub)
        self.save()
        return outputs

    def template_hash(self, kind):
        paths = [ROOT / "infra" / "event" / f"{kind}.bicep"]
        if kind == "backend":
            paths.extend([ROOT / "infra" / "main.bicep", ROOT / "infra" / "event" / "participant-roles.bicep"])
        digest = hashlib.sha256()
        for path in paths:
            digest.update(path.name.encode() + b"\0" + path.read_bytes())
        return digest.hexdigest()

    def parameter_file(self, p, kind, parameters):
        parameter_file = private_path(self.directory / p["name"] / f"{kind}-parameters.json")
        secure_write(parameter_file, json.dumps({"$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
                                               "contentVersion": "1.0.0.0", "parameters": {k: {"value": v} for k, v in parameters.items()}}))
        return parameter_file

    def preview(self, p):
        if self.state.get("preflight", {}).get("status") != "succeeded":
            raise Blocked("Run successful preflight before ARM validation.")
        kinds = (self.args.component,) if self.args.component else ("backend", "vm")
        if any(kind not in ("backend", "vm", "network") for kind in kinds):
            raise DeploymentError("Preview component must be backend, vm or network.")
        for kind in kinds:
            def check(participant):
                sub, group = self.group(participant, "vm" if kind == "network" else kind)
                parameters = {
                    "backend": self.backend_parameters, "vm": self.vm_parameters,
                    "network": self.network_parameters,
                }[kind](participant)
                parameter_file = self.parameter_file(participant, kind, parameters)
                arguments = ("--resource-group", group, "--template-file",
                             str(ROOT / "infra" / "event" / f"{kind}.bicep"),
                             "--parameters", f"@{parameter_file}")
                az(sub, "deployment", "group", "validate", *arguments)
                preview = az(sub, "deployment", "group", "what-if", *arguments, "--no-pretty-print")
                allowed_nsg = None
                if kind in ("vm", "network") and self.args.allow_network_update:
                    self.require(participant, "vm")
                    vm = self.entry(participant)["outputs"]["vm"]
                    allowed_nsg = (f"/subscriptions/{sub}/resourceGroups/{group}/providers/"
                                   f"Microsoft.Network/networkSecurityGroups/{vm['vmName']}-nsg")
                assert_safe_changes(preview.get("changes", []), allowed_nsg)
                self.entry(participant)["outputs"][f"preview-{kind}"] = {
                    "resourceGroup": group, "subscriptionId": sub,
                    "changeCount": len(preview.get("changes", [])),
                    "parameterHash": parameter_hash(parameters),
                    "templateHash": self.template_hash(kind),
                }
            self.phase(p, f"preview-{kind}", check)

    def backend_parameters(self, p):
        return {"operatorObjectId": self.manifest["operatorObjectId"],
                "participantObjectId": p["participantObjectId"], "fabricAdminUpn": self.manifest["fabricAdminUpn"],
                "resourcePrefix": f"e{self.owner[:6]}{p['name'].replace('_', '')}", "location": self.manifest["location"]}

    def backend(self, p):
        outputs = self.deploy(p, "backend", self.backend_parameters(p))
        self.env_write(p, outputs["environment"])
        self.entry(p)["phases"].setdefault("web-key", {"status": "blocked", "error": "Developer Portal resource linking and manual key issuance required."})

    def vm_parameters(self, p):
        source = ssh_source(self.args.ssh_source)
        key_path = self.directory / "admin-key"
        if not key_path.exists():
            from paramiko import RSAKey
            key = RSAKey.generate(3072)
            key.write_private_key_file(str(key_path))
            secure_write(key_path, key_path.read_text())
            secure_write(Path(str(key_path) + ".pub"), f"{key.get_name()} {key.get_base64()}")
        public = read_private(Path(str(key_path) + ".pub"))
        return {"vmName": f"vm-{self.owner}-{p['name'].replace('_', '-')}",
                "domainNameLabel": f"event-{self.owner}-{p['name'].replace('_', '-')}",
                "adminSshPublicKey": public, "location": self.manifest["location"], "vmSize": self.args.vm_size,
                "sshSourceAddressPrefix": source}

    def vm(self, p):
        self.deploy(p, "vm", self.vm_parameters(p))

    def network_parameters(self, p):
        self.require(p, "vm")
        vm = self.entry(p)["outputs"]["vm"]
        return {"networkSecurityGroupName": vm["vmName"] + "-nsg",
                "sshSourceAddressPrefix": ssh_source(self.args.ssh_source)}

    def network(self, p):
        self.deploy(p, "network", self.network_parameters(p))

    def destroy(self):
        if self.args.confirm_owner != self.owner:
            raise DeploymentError("Deletion requires --confirm-owner matching this deployment's recorded owner.")
        from azure.identity import AzureCliCredential
        import requests

        groups = {}
        workspaces = {}
        subscriptions = {self.manifest["hostingSubscriptionId"]} | {
            participant["subscriptionId"] for participant in self.manifest["participants"]
        }
        for participant in self.manifest["participants"]:
            entry = self.entry(participant)
            for kind in ("backend", "vm"):
                output = entry["outputs"].get(kind)
                if not output:
                    continue
                subscription, name = output["subscriptionId"], output["resourceGroup"]
                if subscription not in subscriptions or not (name == f"rg-event-{self.owner}" or name.startswith(f"rg-event-{self.owner}-")):
                    raise DeploymentError("Recorded cleanup group is outside this deployment.")
                groups[(subscription, name)] = az(subscription, "group", "exists", "--name", name)
                if groups[(subscription, name)]:
                    assert_owner(az(subscription, "group", "show", "--name", name), self.owner)
            workspace = self.env_read(participant).get("FABRIC_WORKSPACE_ID")
            if workspace:
                workspaces[guid(workspace)] = f"event-{self.owner}-{participant['name']}"
        if not groups:
            raise DeploymentError("No recorded deployment resources to delete.")
        tenant = self.state.get("preflight", {}).get("tenantId")
        if not tenant:
            raise DeploymentError("Recorded deployment tenant is required for cleanup.")
        credential = AzureCliCredential(tenant_id=tenant)
        headers = {"Authorization": "Bearer " + credential.get_token("https://api.fabric.microsoft.com/.default").token}
        session = requests.Session()
        try:
            for workspace, name in workspaces.items():
                response = session.get(f"https://api.fabric.microsoft.com/v1/workspaces/{workspace}",
                                       headers=headers, timeout=60)
                if response.status_code == 404:
                    continue
                response.raise_for_status()
                if response.json().get("displayName") != name:
                    raise DeploymentError("Fabric workspace name does not match the recorded owner. Nothing deleted.")
            self.state["cleanup"] = {"status": "running", "groups": list(name for _, name in groups),
                                     "workspaces": list(workspaces)}
            self.save()
            for workspace in workspaces:
                url = f"https://api.fabric.microsoft.com/v1/workspaces/{workspace}"
                response = session.delete(url, headers=headers, timeout=60)
                if response.status_code not in (200, 202, 204, 404):
                    response.raise_for_status()
                for attempt in range(60):
                    response = session.get(url, headers=headers, timeout=60)
                    if response.status_code == 404:
                        break
                    response.raise_for_status()
                    time.sleep(5)
                else:
                    raise DeploymentError("Fabric workspace deletion was not verified.")
                print("Verified deletion of a recorded pilot Fabric workspace.", flush=True)
            for (subscription, name), exists in groups.items():
                if exists:
                    assert_owner(az(subscription, "group", "show", "--name", name), self.owner)
                    run([shutil.which("az"), "group", "delete", "--subscription", subscription,
                         "--name", name, "--yes", "--no-wait", "--only-show-errors", "--output", "none"])
            for subscription, name in groups:
                for attempt in range(120):
                    if not az(subscription, "group", "exists", "--name", name):
                        break
                    time.sleep(15)
                else:
                    raise DeploymentError("Resource group deletion was not verified.")
                print(f"Verified resource group deletion: {name}", flush=True)
            self.state["cleanup"]["status"] = "succeeded"
            self.save()
        finally:
            session.close()
            credential.close()

    def workshop_ssh(self, p):
        self.require(p, "configure-vm")
        import paramiko
        client = paramiko.SSHClient()
        client.load_host_keys(str(self.directory / p["name"] / "known_hosts"))
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        client.connect(
            self.entry(p)["outputs"]["vm"]["publicHost"],
            username=self.manifest["workshopUserName"],
            password=read_private(self.directory / "ssh-password"),
            allow_agent=False, look_for_keys=False, timeout=30, auth_timeout=30, compress=True,
        )
        return client

    def login(self, p):
        client = self.workshop_ssh(p)
        tenant = self.state["preflight"]["tenantId"]
        try:
            _, identity_output, _ = client.exec_command("az ad signed-in-user show --query id -o tsv", timeout=120)
            existing_identity = identity_output.read().decode().strip()
            if identity_output.channel.recv_exit_status() == 0:
                if guid(existing_identity) != p["participantObjectId"]:
                    raise DeploymentError("Existing VM Azure identity differs from the assigned user. Sign out explicitly first.")
                _, account_output, _ = client.exec_command(
                    "az account set --subscription " + shlex.quote(p["subscriptionId"]), timeout=120,
                )
                if account_output.channel.recv_exit_status():
                    raise DeploymentError("Existing VM Azure identity cannot select the assigned subscription.")
                print(f"{p['name']}: existing VM Azure identity verified.", flush=True)
                return
            command = ("AZURE_CORE_LOGIN_EXPERIENCE_V2=off az login --use-device-code --tenant "
                       + shlex.quote(tenant) + " --output none")
            _, stdout, stderr = client.exec_command(command, timeout=1200)
            channel = stdout.channel
            deadline = time.monotonic() + 1200
            while not channel.exit_status_ready():
                if time.monotonic() > deadline:
                    raise DeploymentError("VM device-code login timed out.")
                if channel.recv_ready():
                    print(channel.recv(65536).decode("utf-8", errors="replace"), end="", flush=True)
                if channel.recv_stderr_ready():
                    print(channel.recv_stderr(65536).decode("utf-8", errors="replace"), end="", flush=True)
                time.sleep(0.1)
            if channel.recv_exit_status():
                raise DeploymentError("VM Azure login failed.")
            command = "az account set --subscription " + shlex.quote(p["subscriptionId"]) + " && az ad signed-in-user show --query id -o tsv"
            _, stdout, stderr = client.exec_command(command, timeout=120)
            identity = stdout.read().decode().strip()
            error = stderr.read().decode()
            if stdout.channel.recv_exit_status():
                raise DeploymentError("VM account selection failed: " + redact(error))
            if guid(identity) != p["participantObjectId"]:
                raise DeploymentError("VM Azure login does not match the assigned test or participant identity.")
        finally:
            client.close()

    def notebooks(self, p):
        self.require(p, "login")
        if 2 in self.args.parts or 5 in self.args.parts:
            self.require(p, "web-key")
        if 3 in self.args.parts or 5 in self.args.parts:
            self.require(p, "configure-fabric")
        client = self.workshop_ssh(p)
        user = self.manifest["workshopUserName"]
        home = f"/home/{user}"
        command = (
            f"AZURE_TOKEN_CREDENTIALS=AzureCliCredential {home}/.venv/bin/python -u "
            f"{home}/workshop/infra/event/verify_notebooks.py --root {home}/workshop "
            f"--output {home}/event-evidence --identity-scope "
            + ("operator" if self.args.operator_test else "participant")
            + " --parts " + " ".join(str(part) for part in self.args.parts)
        )
        try:
            _, stdout, stderr = client.exec_command(command, timeout=7200)
            channel = stdout.channel
            deadline = time.monotonic() + 7200
            while not channel.exit_status_ready():
                if time.monotonic() > deadline:
                    raise DeploymentError("VM notebook verification timed out.")
                if channel.recv_ready():
                    print(redact(channel.recv(65536).decode("utf-8", errors="replace")), end="", flush=True)
                if channel.recv_stderr_ready():
                    print(redact(channel.recv_stderr(65536).decode("utf-8", errors="replace")), end="", flush=True)
                time.sleep(0.1)
            if channel.recv_ready():
                print(redact(channel.recv(65536).decode("utf-8", errors="replace")), end="", flush=True)
            if channel.recv_exit_status():
                raise DeploymentError("VM notebook verification failed. See private remote event-evidence.")
        finally:
            client.close()

    def setup_environment(self, p):
        self.require(p, "backend")
        repo = self.repo(p)
        copy_repository(repo)
        if self.env_path(p).exists():
            secure_write(repo / ".env", self.env_path(p).read_text())
        values = self.entry(p)["outputs"]["backend"]["environment"]
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AZURE_", "FABRIC_", "WEB_IQ", "WORK_IQ"))}
        if "AZURE_CONFIG_DIR" in os.environ:
            env["AZURE_CONFIG_DIR"] = os.environ["AZURE_CONFIG_DIR"]
        env.update({k: str(v) for k, v in values.items()})
        env.update({"AZURE_TOKEN_CREDENTIALS": "AzureCliCredential", "FABRIC_LAB_USER_OID": p["participantObjectId"],
                    "FABRIC_WORKSPACE_NAME": f"event-{self.owner}-{p['name']}"})
        run([sys.executable, str(repo / "infra" / "setup-env.py")], cwd=repo, env=env, timeout=180)
        self.collect_env(p)
        return repo, env

    def collect_env(self, p):
        from dotenv import dotenv_values
        source = self.repo(p) / ".env"
        if source.exists():
            values = dict(dotenv_values(source))
            self.env_write(p, values)
            self.entry(p)["outputs"]["fabric"] = {k: v for k, v in values.items()
                                                 if k in ("FABRIC_WORKSPACE_ID", "FABRIC_ONTOLOGY_ID", "FABRIC_LAKEHOUSE_ID") and v}
            self.save()

    def data(self, p):
        repo, env = self.setup_environment(p)
        run([sys.executable, str(repo / "infra" / "create-knowledge.py")], cwd=repo, env=env)
        from azure.identity import AzureCliCredential
        from azure.search.documents import SearchClient
        credential = AzureCliCredential(tenant_id=self.state["preflight"]["tenantId"])
        expected = fixture_counts(repo)
        for attempt in range(6):
            actual = {}
            for index in expected:
                with SearchClient(env["AZURE_SEARCH_SERVICE_ENDPOINT"], index, credential) as client:
                    actual[index] = client.get_document_count()
            if actual == expected:
                return
            if attempt < 5:
                time.sleep(10)
        verify_counts(expected, actual)

    def fabric(self, p):
        repo, env = self.setup_environment(p)
        from azure.identity import AzureCliCredential
        import requests
        credential = AzureCliCredential(tenant_id=self.state["preflight"]["tenantId"])
        headers = {"Authorization": "Bearer " + credential.get_token("https://api.fabric.microsoft.com/.default").token}
        values = self.env_read(p)
        workspace = values.get("FABRIC_WORKSPACE_ID")
        if not workspace:
            # Existing script creates a random name. Resolve/create the unique named workspace first.
            url = "https://api.fabric.microsoft.com/v1/workspaces"
            workspaces = []
            while url:
                response = requests.get(url, headers=headers, timeout=60)
                if not response.ok:
                    raise Blocked("Fabric workspace listing denied. Check tenant settings and capacity permissions.")
                body = response.json()
                workspaces.extend(body.get("value", []))
                url = body.get("continuationUri")
                if url and not url.startswith("https://api.fabric.microsoft.com/"):
                    raise DeploymentError("Unexpected Fabric pagination origin.")
            name = env["FABRIC_WORKSPACE_NAME"]
            matches = [w for w in workspaces if w["displayName"] == name]
            if len(matches) > 1:
                raise DeploymentError("Fabric workspace ownership/name collision.")
            capacity_output = run(
                [sys.executable, "-c",
                 "import os, runpy; setup = runpy.run_path('infra/create-lakehouse.py'); "
                 "print('EVENT_CAPACITY_ID=' + setup['resolve_capacity_id'](os.environ['FABRIC_CAPACITY_ID']))"],
                cwd=repo, env=env, timeout=180,
            )
            capacity_ids = [line.split("=", 1)[1] for line in capacity_output.splitlines()
                            if line.startswith("EVENT_CAPACITY_ID=")]
            if len(capacity_ids) != 1:
                raise DeploymentError("Existing Fabric setup did not return exactly one capacity GUID.")
            capacity = guid(capacity_ids[0])
            if matches:
                if matches[0].get("capacityId") != capacity:
                    raise DeploymentError("Existing Fabric workspace has a different capacity.")
                workspace = matches[0]["id"]
            else:
                response = requests.post("https://api.fabric.microsoft.com/v1/workspaces", headers=headers,
                                         json={"displayName": name, "capacityId": capacity}, timeout=60)
                if response.status_code not in (200, 201):
                    raise Blocked("Fabric workspace creation denied. Check capacity and tenant settings.")
                workspace = response.json()["id"]
            self.env_write(p, {"FABRIC_WORKSPACE_ID": workspace, "FABRIC_WORKSPACE_NAME": name,
                               "FABRIC_LAB_USER_OID": p["participantObjectId"]})
            secure_write(repo / ".env", self.env_path(p).read_text())
        env.update(self.env_read(p))
        try:
            run([sys.executable, str(repo / "infra" / "create-lakehouse.py")], cwd=repo, env=env, timeout=7200)
        finally:
            self.collect_env(p)
        if not self.env_read(p).get("FABRIC_ONTOLOGY_ID"):
            raise Blocked("Fabric ontology ID missing after setup. Check Fabric preview/tenant gates.")
        role = requests.get(f"https://api.fabric.microsoft.com/v1/workspaces/{workspace}/roleAssignments", headers=headers, timeout=60)
        if not role.ok or not any(r.get("principal", {}).get("id") == p["participantObjectId"]
                                  for r in role.json().get("value", [])):
            raise Blocked("Fabric participant workspace membership not verified.")

    def web_keys(self, p):
        self.require(p, "backend")
        resource_id = self.entry(p)["outputs"]["backend"]["environment"]["WEB_IQ_RESOURCE_ID"]
        if not self.args.key_dir and (self.args.keys_file or not p.get("webIqKeyFile")):
            self.web_key(p, resource_id=resource_id, key_value=self.web_key_values[p["name"]])
            return
        key_file = p.get("webIqKeyFile")
        if self.args.key_dir:
            key_file = private_path(self.args.key_dir) / f"{p['name']}.txt"
        if not key_file:
            raise Blocked("Bulk mapping requires --key-dir or each participant's webIqKeyFile.")
        self.web_key(p, resource_id=resource_id, key_file=key_file)

    def web_key(self, p, *, resource_id=None, key_file=None, key_value=None):
        self.require(p, "backend")
        validate_mapping(self.entry(p)["outputs"]["backend"]["environment"]["WEB_IQ_RESOURCE_ID"],
                         resource_id if resource_id is not None else self.args.resource_id)
        if key_value is None:
            key_file = key_file or self.args.key_file or p.get("webIqKeyFile")
            if not key_file:
                raise Blocked("Supply --key-file after Developer Portal linking and key issuance.")
            key_value = read_private(key_file)
        key = validate_web_key(key_value)
        import requests
        endpoint = "https://api.microsoft.ai/v3/mcp"
        headers = {"x-apikey": key, "Accept": "application/json, text/event-stream", "Content-Type": "application/json"}

        def rpc(method, params, identity=None):
            payload = {"jsonrpc": "2.0", "method": method, "params": params}
            if identity is not None:
                payload["id"] = identity
            response = requests.post(endpoint, headers=headers, json=payload, timeout=60)
            if not response.ok:
                raise DeploymentError(f"Web IQ MCP authentication/initialization failed: HTTP {response.status_code}.")
            session = response.headers.get("Mcp-Session-Id")
            if session:
                headers["Mcp-Session-Id"] = session
            if identity is None:
                return {}
            if "text/event-stream" in response.headers.get("Content-Type", ""):
                messages = [json.loads(line[5:].strip()) for line in response.text.splitlines() if line.startswith("data:")]
                body = next((m for m in messages if m.get("id") == identity), {})
            else:
                body = response.json()
            if "error" in body or "result" not in body:
                raise DeploymentError("Web IQ MCP returned an error or invalid response.")
            return body["result"]

        initialized = rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                         "clientInfo": {"name": "event-preflight", "version": "1"}}, 1)
        if not initialized.get("protocolVersion"):
            raise DeploymentError("Web IQ MCP initialization missing protocol version.")
        headers["MCP-Protocol-Version"] = initialized["protocolVersion"]
        rpc("notifications/initialized", {})
        if not any(tool.get("name") == "web" for tool in rpc("tools/list", {}, 2).get("tools", [])):
            raise DeploymentError("Web IQ MCP tools/list did not expose the required web tool.")
        self.env_write(p, {"WEB_IQ_KEY": key})
        if self.repo(p).exists():
            secure_write(self.repo(p) / ".env", self.env_path(p).read_text())
        if self.entry(p)["phases"].get("configure-vm", {}).get("status") == "succeeded":
            self.entry(p)["phases"]["configure-vm"] = {"status": "blocked", "error": "Updated env requires configure --component vm."}

    def configure_vm(self, p):
        password = load_shared_password(self.args.password_file)
        self.require(p, "backend")
        self.require(p, "vm")
        import paramiko
        vm = self.entry(p)["outputs"]["vm"]
        workshop_user = self.manifest["workshopUserName"]
        host = vm["publicHost"]
        result = az(vm["subscriptionId"], "vm", "run-command", "invoke", "--resource-group", vm["resourceGroup"],
                    "--name", vm["vmName"], "--command-id", "RunShellScript",
                    "--scripts", "cat /etc/ssh/ssh_host_ed25519_key.pub")
        matches = re.findall(r"ssh-ed25519 ([A-Za-z0-9+/=]+)", "\n".join(v.get("message", "") for v in result.get("value", [])))
        if len(set(matches)) != 1:
            raise DeploymentError("Trusted Azure channel did not return exactly one SSH host key.")
        known = self.directory / p["name"] / "known_hosts"
        secure_write(known, f"{host} ssh-ed25519 {matches[0]}\n")
        client = paramiko.SSHClient()
        client.load_host_keys(str(known))
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        client.connect(host, username=vm["adminUserName"], key_filename=str(self.directory / "admin-key"),
                       allow_agent=False, look_for_keys=False, timeout=60, banner_timeout=60, auth_timeout=60,
                       compress=True)
        shared = self.directory / "ssh-password"
        per_vm = self.directory / p["name"] / "jupyter-password"
        bundle = json.dumps({"ssh_password": password, "jupyter_password": password})
        upload_name = f"workshop-upload-{uuid.uuid4().hex}"
        remote = f"/home/{vm['adminUserName']}/{upload_name}"
        local_archive = private_path(self.directory / p["name"] / f"{upload_name}.tar.gz")
        remote_archive = f"{remote}/upload.tar.gz"
        created = False
        try:
            build_vm_archive(local_archive, self.args.source_commit, self.env_path(p).read_bytes())
            _, mkdir, _ = client.exec_command("mkdir -m 700 -- " + shlex.quote(remote), timeout=30)
            if mkdir.channel.recv_exit_status():
                raise DeploymentError("Could not create fresh remote staging directory.")
            created = True
            with client.open_sftp() as sftp:
                sftp.put(str(local_archive), remote_archive)
                sftp.chmod(remote_archive, 0o600)
            command = (
                "tar -xzf " + shlex.quote(remote_archive) + " -C " + shlex.quote(remote)
                + " && rm -f -- " + shlex.quote(remote_archive)
            )
            _, unpacked, _ = client.exec_command(command, timeout=120)
            if unpacked.channel.recv_exit_status():
                raise DeploymentError("Encrypted repository upload extraction failed.")
            local_archive.unlink()
            command = ("sudo -n bash " + shlex.quote(remote + "/infra/event/bootstrap-vm.sh")
                       + " --host " + shlex.quote(host) + " --user " + shlex.quote(workshop_user) + " --repo " + shlex.quote(remote))
            stdin, stdout, stderr = client.exec_command(command, timeout=7200)
            stdin.write(bundle)
            stdin.channel.shutdown_write()
            # Drain both channels to avoid deadlock. Do not persist secret-bearing remote output.
            channel = stdout.channel
            deadline = time.monotonic() + 7200
            remote_tail = ""
            while not channel.exit_status_ready():
                if time.monotonic() > deadline:
                    raise DeploymentError("Remote bootstrap timed out.")
                if channel.recv_ready():
                    remote_tail = (remote_tail + channel.recv(65536).decode("utf-8", errors="replace"))[-12000:]
                if channel.recv_stderr_ready():
                    remote_tail = (remote_tail + channel.recv_stderr(65536).decode("utf-8", errors="replace"))[-12000:]
                time.sleep(0.1)
            if channel.recv_exit_status():
                if channel.recv_ready():
                    remote_tail += channel.recv(65536).decode("utf-8", errors="replace")
                if channel.recv_stderr_ready():
                    remote_tail += channel.recv_stderr(65536).decode("utf-8", errors="replace")
                raise DeploymentError(f"Remote bootstrap failed: {redact(remote_tail[-12000:])}")
            secure_write(shared, password)
            secure_write(per_vm, password)
            self.entry(p)["outputs"]["vmConfigured"] = True
            self.save()
        finally:
            failed = sys.exc_info()[0] is not None
            try:
                local_archive.unlink(missing_ok=True)
            finally:
                try:
                    if created:
                        _, cleanup, _ = client.exec_command("rm -rf -- " + shlex.quote(remote), timeout=120)
                        if cleanup.channel.recv_exit_status():
                            raise DeploymentError("Remote staging cleanup failed.")
                except (OSError, paramiko.SSHException, DeploymentError):
                    if not failed:
                        raise
                    print("Remote staging cleanup failed; remove the private administrator upload directory.", file=sys.stderr)
                finally:
                    client.close()


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("phase", choices=("validate", "preflight", "preview", "backend", "vm", "network", "configure", "web-key", "web-keys", "login", "notebooks", "destroy", "status"))
    p.add_argument("--manifest", default=DEFAULT_MANIFEST, help="Git-ignored HoL subscription list.")
    p.add_argument("--state-dir", default=DEFAULT_STATE_DIR)
    p.add_argument("--operator-test", action="store_true")
    p.add_argument("--participant", help="Single participant, otherwise all participants.")
    p.add_argument("--component", choices=("backend", "data", "fabric", "vm", "network"), help="Required for configure; optional preview selector.")
    p.add_argument("--key-file", help="Ignored local key file. Never supply the key as an argument.")
    key_source = p.add_mutually_exclusive_group()
    key_source.add_argument("--keys-file", help=f"Private JSON mapping HoL names to Web IQ keys. Default: {DEFAULT_KEYS_FILE}")
    key_source.add_argument("--key-dir", help="Legacy private directory containing <participant-name>.txt Web IQ keys.")
    p.add_argument("--password-file", help="Private local file supplying the common fixed SSH and JupyterLab password.")
    p.add_argument("--source-commit", help="Reviewed full Git commit SHA for the participant VM upload.")
    p.add_argument("--confirm-owner", help="Explicit recorded deployment owner required for destructive cleanup.")
    p.add_argument("--resource-id", help="Manual Developer Portal mapping assertion for web-key.")
    p.add_argument("--vm-size", default="Standard_D2s_v5")
    p.add_argument("--ssh-source", help="Explicitly approved IPv4/CIDR for preview and VM deployment.")
    p.add_argument("--allow-network-update", action="store_true",
                   help="Permit only this event-owned VM NSG to be modified in an approved preview.")
    p.add_argument("--parts", type=int, nargs="+", choices=(1, 2, 3, 5), default=[1, 2, 3, 5])
    return p


def execute(args):
    try:
        if args.phase == "configure" and args.component not in ("data", "fabric", "vm"):
            raise DeploymentError("configure requires --component data, fabric or vm.")
        if args.phase == "configure" and args.component == "vm":
            load_shared_password(args.password_file)
            if not args.source_commit or not re.fullmatch(r"[a-f0-9]{40}", args.source_commit):
                raise DeploymentError("Specify a reviewed full Git commit SHA with --source-commit.")
        if args.phase == "web-key" and (not args.participant or not args.resource_id):
            raise DeploymentError("web-key requires --participant and --resource-id.")
        if args.phase == "destroy" and args.participant:
            raise DeploymentError("destroy removes the whole recorded event. Do not pass --participant.")
        event = Event(args)
        if args.phase == "validate":
            print("Manifest and ignored runtime paths validated. No cloud calls.")
            return 0
        if args.phase == "status":
            print(json.dumps(event.state, indent=2))
            return 0
        if args.phase == "destroy":
            try:
                event.destroy()
            except Exception as exc:
                event.state["cleanup"] = {"status": "failed", "error": redact(str(exc))}
                event.save()
                raise DeploymentError(redact(str(exc))) from None
            return 0
        if args.phase == "preflight":
            try:
                event.preflight()
            except DeploymentError as exc:
                event.state["preflight"] = {"status": "blocked" if isinstance(exc, Blocked) else "failed", "error": str(exc)}
                event.save()
                raise
            print("Same-tenant operator, providers, model quota and hosting VM quota/SKU preflight passed.")
            return 0
        participants = [p for p in event.manifest["participants"] if not args.participant or p["name"] == args.participant]
        if not participants:
            raise DeploymentError("Unknown participant.")
        if args.phase == "web-keys" and not args.key_dir:
            json_participants = [p for p in participants if args.keys_file or not p.get("webIqKeyFile")]
            if json_participants:
                event.web_key_values = load_web_keys(
                    args.keys_file or DEFAULT_KEYS_FILE,
                    {p["name"] for p in event.manifest["participants"]},
                    {p["name"] for p in json_participants},
                )
        failures = []
        for participant in participants:
            phase = ("web-key" if args.phase == "web-keys" else args.phase) if args.phase != "configure" else f"configure-{args.component}"
            action = getattr(event, args.phase.replace("-", "_")) if args.phase != "configure" else {
                "data": event.data, "fabric": event.fabric, "vm": event.configure_vm}[args.component]
            try:
                event.phase(participant, phase, action)
            except DeploymentError as exc:
                failures.append(exc)
                print(f"{participant['name']}: {phase}: {exc}", file=sys.stderr)
            else:
                print(f"{participant['name']}: {phase} succeeded. Other phase gates remain independent.")
        return 2 if failures else 0
    except (DeploymentError, OSError, ValueError) as exc:
        message = str(exc) if isinstance(exc, DeploymentError) else "Invalid or unavailable local input."
        print(message, file=sys.stderr)
        return 2


def main(argv=None):
    from filelock import FileLock, Timeout

    args = parser().parse_args(argv)
    try:
        directory = private_path(args.state_dir)
        directory.mkdir(parents=True, exist_ok=True)
        with FileLock(str(directory / "deployment.lock"), timeout=0):
            return execute(args)
    except Timeout:
        print("Another event command is using this state directory. Wait for it to finish.", file=sys.stderr)
        return 2
    except (DeploymentError, OSError) as exc:
        print(redact(str(exc)), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
