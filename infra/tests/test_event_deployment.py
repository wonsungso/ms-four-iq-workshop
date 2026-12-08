import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

SPEC = importlib.util.spec_from_file_location("event_deploy", Path(__file__).parents[1] / "event" / "deploy.py")
deploy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(deploy)


class EventDeploymentTests(unittest.TestCase):
    def manifest(self):
        return json.loads((deploy.ROOT / "infra" / "event" / "participants.example.json").read_text())

    def test_setup_environment_reuses_cli_profile_without_inheriting_other_azure_settings(self):
        event = Mock()
        event.repo.return_value = Path("isolated-repository")
        event.env_path.return_value.exists.return_value = False
        event.entry.return_value = {"outputs": {"backend": {"environment": {"AZURE_SUBSCRIPTION_ID": "expected"}}}}
        event.owner = "owner"
        participant = {"name": "presenter", "participantObjectId": "presenter-id"}
        with patch.dict(os.environ, {"AZURE_CONFIG_DIR": "presenter-profile", "AZURE_SUBSCRIPTION_ID": "other",
                                     "AZURE_CLIENT_SECRET": "unrelated"}, clear=True), \
             patch.object(deploy, "copy_repository"), patch.object(deploy, "run") as run:
            _, env = deploy.Event.setup_environment(event, participant)
        self.assertEqual(env["AZURE_CONFIG_DIR"], "presenter-profile")
        self.assertEqual(env["AZURE_SUBSCRIPTION_ID"], "expected")
        self.assertNotIn("AZURE_CLIENT_SECRET", env)
        self.assertEqual(run.call_args.kwargs["env"], env)

    def test_vm_archive_uses_only_reviewed_commit_and_current_participant_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script = root / "infra/event/bootstrap-vm.sh"
            script.parent.mkdir(parents=True)
            script.write_bytes(b"#!/bin/bash\n")
            labs = root / "labs"
            labs.mkdir()
            lab = labs / "lab.txt"
            lab.write_bytes(b"reviewed")

            def git(*args):
                return subprocess.check_output(["git", *args], cwd=root).decode().strip()

            git("init", "--quiet")
            git("add", "infra", "labs")
            git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "Reviewed")
            commit = git("rev-parse", "HEAD")
            lab.write_bytes(b"uncommitted")
            (labs / "operator-only.txt").write_bytes(b"untracked")
            (root / ".env").write_bytes(b"operator environment")
            archive = root / "upload.tar.gz"
            archive.write_bytes(b"old staging")
            with patch.object(deploy, "ROOT", root), patch.object(
                deploy, "VM_SOURCE_PATHS", ("infra/event/bootstrap-vm.sh", "labs")
            ):
                deploy.build_vm_archive(archive, commit, b"PARTICIPANT=one\n")
                with tarfile.open(archive, mode="r:gz") as result:
                    self.assertEqual(set(result.getnames()), {
                        "infra/event/bootstrap-vm.sh", "labs/lab.txt", ".env",
                    })
                    self.assertEqual(result.extractfile("labs/lab.txt").read(), b"reviewed")
                    self.assertEqual(result.extractfile("infra/event/bootstrap-vm.sh").read(), b"#!/bin/bash\n")
                    self.assertEqual(result.extractfile(".env").read(), b"PARTICIPANT=one\n")
                    self.assertEqual(result.getmember(".env").mode, 0o600)
                script.write_bytes(b"#!/bin/bash\n# newer operator bootstrap\n")
                with self.assertRaisesRegex(deploy.DeploymentError, "current VM bootstrap"):
                    deploy.build_vm_archive(archive, commit, b"PARTICIPANT=one\n")

    def test_reviewed_vm_archive_includes_work_iq_setup(self):
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=deploy.ROOT, text=True).strip()
        with tempfile.TemporaryDirectory() as directory, patch.object(deploy, "secure_write"):
            destination = Path(directory) / "vm.tar.gz"
            deploy.build_vm_archive(destination, commit, b"")
            with tarfile.open(destination, "r:gz") as archive:
                self.assertTrue(archive.getmember("infra/configure-work-iq.py").isfile())

    def test_default_paths_keep_new_runs_separate_from_historical_pilots(self):
        args = deploy.parser().parse_args(["validate"])
        self.assertEqual(Path(args.manifest), Path("local-only/event-config/hol-subscriptions.json"))
        self.assertEqual(Path(args.state_dir), Path("local-only/event-config/state"))
        self.assertNotIn("history", Path(args.state_dir).parts)

    def test_manifest_outside_event_config_is_rejected_before_cloud_access(self):
        args = deploy.parser().parse_args(["validate", "--manifest", "infra/event/participants.example.json"])
        with patch.object(deploy, "az") as azure:
            with self.assertRaises(deploy.DeploymentError):
                deploy.Event(args)
            azure.assert_not_called()

    def test_invalid_and_duplicate_manifest(self):
        for field, value in (("hostingSubscriptionId", "bad"), ("location", "eastus"), ("participants", [])):
            raw = self.manifest()
            raw[field] = value
            with self.subTest(field=field), self.assertRaises(deploy.DeploymentError):
                deploy.validate_manifest(raw)
        raw = self.manifest()
        raw["participants"][1]["subscriptionId"] = raw["participants"][0]["subscriptionId"]
        with self.assertRaises(deploy.DeploymentError):
            deploy.validate_manifest(raw)
        raw = self.manifest()
        raw["participants"][1]["name"] = raw["participants"][0]["name"]
        with self.assertRaises(deploy.DeploymentError):
            deploy.validate_manifest(raw)

    def test_operator_test_is_explicit(self):
        raw = self.manifest()
        del raw["participants"][0]["participantObjectId"]
        with self.assertRaises(deploy.DeploymentError):
            deploy.validate_manifest(raw)
        self.assertEqual(deploy.validate_manifest(raw, True)["participants"][0]["participantObjectId"], raw["operatorObjectId"])

    def test_common_workshop_user_is_not_the_provisioning_administrator(self):
        raw = self.manifest()
        self.assertEqual(deploy.validate_manifest(raw)["workshopUserName"], "workshop")
        raw["workshopUserName"] = "deploymentadmin"
        with self.assertRaises(deploy.DeploymentError):
            deploy.validate_manifest(raw)

    def test_fixed_password_is_loaded_from_private_file_without_random_generation(self):
        password = "Fake1!ab"
        with patch.object(deploy, "read_private", return_value=password) as read:
            self.assertEqual(deploy.load_shared_password("local-only/event-config/shared-password.txt"), password)
        read.assert_called_once_with("local-only/event-config/shared-password.txt")

    def test_cleanup_rejects_wrong_owner_before_any_cloud_call(self):
        event = deploy.Event.__new__(deploy.Event)
        event.owner = "recorded"
        event.args = type("Args", (), {"confirm_owner": "different"})()
        with patch.object(deploy, "az") as azure:
            with self.assertRaises(deploy.DeploymentError):
                event.destroy()
            azure.assert_not_called()

    def test_partial_cleanup_selector_is_rejected_before_cloud_access(self):
        args = deploy.parser().parse_args([
            "destroy", "--manifest", "unused.json", "--participant", "one", "--confirm-owner", "owner",
        ])
        with patch.object(deploy, "Event") as event:
            self.assertEqual(deploy.execute(args), 2)
            event.assert_not_called()

    def test_bulk_keys_use_distinct_operator_files_and_own_resource_ids(self):
        event = deploy.Event.__new__(deploy.Event)
        event.args = deploy.parser().parse_args([
            "web-keys", "--manifest", "unused.json", "--key-dir", "local-only/event-config/keys",
        ])
        participants = self.manifest()["participants"]
        event.state = {"participants": {
            p["name"]: {"phases": {"backend": {"status": "succeeded"}}, "outputs": {
                "backend": {"environment": {"WEB_IQ_RESOURCE_ID": f"/test/{p['name']}/webiq"}}
            }} for p in participants
        }}
        with patch.object(event, "web_key") as apply, \
             patch.object(deploy, "private_path", return_value=Path("private-keys")):
            for participant in participants:
                event.web_keys(participant)
        self.assertEqual(len(apply.call_args_list), 2)
        for participant, call in zip(participants, apply.call_args_list):
            self.assertEqual(call.args[0], participant)
            self.assertEqual(call.kwargs["resource_id"], f"/test/{participant['name']}/webiq")
            self.assertEqual(call.kwargs["key_file"], Path("private-keys") / f"{participant['name']}.txt")

    def test_key_json_rejects_missing_unknown_duplicate_and_invalid_values(self):
        cases = [
            '{"one":"fictional-key"}',
            '{"one":"fictional-key","two":"second-key","unknown":"other-key"}',
            '{"one":"fictional-key","one":"replacement-key","two":"second-key"}',
            '{"one":"fictional-key","two":""}',
            '{"one":"fictional-key","two":"<key-placeholder>"}',
            '{"one":"fictional-key","two":null}',
            '{"one":"fictional-key","two":"key with spaces"}',
            '["fictional-key","second-key"]',
            '{"one":"fictional-key"',
        ]
        for content in cases:
            with self.subTest(case=cases.index(content)), \
                 patch.object(deploy, "read_private", return_value=content):
                with self.assertRaises(deploy.DeploymentError) as raised:
                    deploy.load_web_keys("unused.json", {"one", "two"}, {"one", "two"})
                self.assertNotIn("fictional-key", str(raised.exception))

    def test_single_json_applies_each_key_to_its_own_resource_and_keeps_vm_sync_gate(self):
        args = deploy.parser().parse_args(["web-keys", "--manifest", "unused.json"])
        event = deploy.Event.__new__(deploy.Event)
        event.args = args
        event.manifest = self.manifest()
        participants = event.manifest["participants"]
        keys = {p["name"]: f"fictional-key-{index}" for index, p in enumerate(participants)}
        event.state = {"participants": {
            p["name"]: {"phases": {"backend": {"status": "succeeded"}, "configure-vm": {"status": "succeeded"}},
                        "outputs": {"backend": {"environment": {"WEB_IQ_RESOURCE_ID": f"/test/{p['name']}/webiq"}}}}
            for p in participants
        }}

        def response(*unused, **kwargs):
            payload = kwargs["json"]
            result = {"protocolVersion": "2025-03-26"} if payload["method"] == "initialize" else {"tools": [{"name": "web"}]}
            return Mock(ok=True, headers={"Content-Type": "application/json"},
                        json=Mock(return_value={"result": result, "id": payload.get("id")}))

        with patch.object(deploy, "Event", return_value=event), \
             patch.object(deploy, "read_private", return_value=json.dumps(keys)) as read, \
             patch("requests.post", side_effect=response) as post, \
             patch.object(event, "save"), patch.object(event, "env_write") as write, \
             patch.object(event, "repo", return_value=Mock(exists=Mock(return_value=False))), \
             patch.object(deploy, "az") as azure:
            self.assertEqual(deploy.execute(args), 0)
        read.assert_called_once_with(deploy.DEFAULT_KEYS_FILE)
        self.assertEqual([call.kwargs["headers"]["x-apikey"] for call in post.call_args_list],
                         [keys[p["name"]] for p in participants for _ in range(3)])
        self.assertEqual([(call.args[0]["name"], call.args[1]["WEB_IQ_KEY"]) for call in write.call_args_list],
                         [(p["name"], keys[p["name"]]) for p in participants])
        for participant in participants:
            self.assertEqual(event.entry(participant)["phases"]["web-key"]["status"], "succeeded")
            self.assertEqual(event.entry(participant)["phases"]["configure-vm"]["status"], "blocked")
        azure.assert_not_called()

    def test_invalid_key_json_fails_before_mapping_any_subscription(self):
        args = deploy.parser().parse_args(["web-keys", "--manifest", "unused.json"])
        event = deploy.Event.__new__(deploy.Event)
        event.manifest = self.manifest()
        with patch.object(deploy, "Event", return_value=event), \
             patch.object(deploy, "read_private", return_value="{}"), patch.object(event, "phase") as phase:
            self.assertEqual(deploy.execute(args), 2)
            phase.assert_not_called()

    def test_bulk_key_auth_failure_is_not_saved_as_success_or_uploaded(self):
        participant = self.manifest()["participants"][0]
        event = deploy.Event.__new__(deploy.Event)
        event.args = deploy.parser().parse_args([
            "web-keys", "--manifest", "unused.json", "--key-dir", "local-only/event-config/keys",
        ])
        event.state = {"participants": {participant["name"]: {
            "phases": {"backend": {"status": "succeeded"}},
            "outputs": {"backend": {"environment": {"WEB_IQ_RESOURCE_ID": "/test/webiq"}}},
        }}}
        with patch.object(event, "save"), patch.object(event, "env_write") as write, \
             patch.object(deploy, "private_path", return_value=Path("private-keys")), \
             patch.object(deploy, "read_private", return_value="fictional-key"), \
             patch("requests.post", return_value=Mock(ok=False, status_code=401)), \
             patch.object(event, "configure_vm") as upload:
            with self.assertRaisesRegex(deploy.DeploymentError, "HTTP 401"):
                event.phase(participant, "web-key", event.web_keys)
            write.assert_not_called()
            upload.assert_not_called()
            self.assertEqual(event.entry(participant)["phases"]["web-key"]["status"], "failed")

    def test_bulk_command_records_the_gate_required_by_notebook_execution(self):
        args = deploy.parser().parse_args(["web-keys", "--manifest", "unused.json", "--key-dir", "local-only/event-config/keys"])
        event = deploy.Event.__new__(deploy.Event)
        event.manifest = self.manifest()
        event.state = {"participants": {p["name"]: {"phases": {}} for p in event.manifest["participants"]}}
        with patch.object(deploy, "Event", return_value=event), \
             patch.object(event, "web_keys") as apply, patch.object(event, "save"):
            self.assertEqual(deploy.execute(args), 0)
        self.assertEqual(apply.call_count, len(event.manifest["participants"]))
        for participant in event.manifest["participants"]:
            self.assertEqual(event.entry(participant)["phases"]["web-key"]["status"], "succeeded")

    def test_cleanup_deletes_shared_hosting_group_once_and_verifies_absence(self):
        event = deploy.Event.__new__(deploy.Event)
        event.owner = "owner"
        event.args = type("Args", (), {"confirm_owner": "owner"})()
        event.manifest = self.manifest()
        event.manifest["hostingSubscriptionId"] = event.manifest["participants"][0]["subscriptionId"]
        event.state = {"preflight": {"tenantId": "11111111-1111-1111-1111-111111111111"},
                       "participants": {}}
        for participant in event.manifest["participants"]:
            event.state["participants"][participant["name"]] = {"outputs": {
                "backend": {"subscriptionId": participant["subscriptionId"], "resourceGroup": "rg-event-owner"},
                "vm": {"subscriptionId": event.manifest["hostingSubscriptionId"], "resourceGroup": "rg-event-owner"},
            }}
        existing = {p["subscriptionId"] for p in event.manifest["participants"]}
        deleted = set()

        def azure(subscription, *command):
            if command[:2] == ("group", "exists"):
                return subscription in existing - deleted
            if command[:2] == ("group", "show"):
                return {"tags": {deploy.OWNER_TAG: "owner"}}
            self.fail(f"Unexpected Azure command: {command}")

        def delete(command):
            self.assertIn("delete", command)
            deleted.add(command[command.index("--subscription") + 1])
            return ""

        with patch.object(deploy, "az", side_effect=azure), \
             patch.object(deploy, "run", side_effect=delete) as remove, \
             patch.object(event, "env_read", return_value={}), patch.object(event, "save"), \
             patch("azure.identity.AzureCliCredential") as credential, patch("requests.Session"):
            credential.return_value.get_token.return_value.token = "fictional-token"
            event.destroy()
        self.assertEqual(remove.call_count, 2)
        self.assertEqual(deleted, existing)
        self.assertEqual(event.state["cleanup"]["status"], "succeeded")

    def test_invalid_or_missing_shared_password_fails_before_deployment(self):
        for password in ("short", "a" * 24, "Fictional-Test-Password-42!\nextra"):
            with self.subTest(length=len(password)), patch.object(deploy, "read_private", return_value=password):
                with self.assertRaises(deploy.DeploymentError) as raised:
                    deploy.load_shared_password("local-only/event-config/shared-password.txt")
                self.assertNotIn(password, str(raised.exception))
        args = deploy.parser().parse_args(["configure", "--component", "vm", "--manifest", "unused.json"])
        with patch.object(deploy, "Event") as event:
            self.assertEqual(deploy.execute(args), 2)
            event.assert_not_called()

    def test_command_failure_keeps_error_details_without_private_values(self):
        with patch.object(deploy, "SENSITIVE_VALUES", {"example-private-key"}), \
             patch.object(deploy.subprocess, "run", return_value=type(
                 "Result", (), {"returncode": 1, "stderr": "AuthorizationFailed example-private-key", "stdout": ""}
             )()):
            with self.assertRaisesRegex(deploy.DeploymentError, "AuthorizationFailed") as raised:
                deploy.run(["az", "deployment"])
        self.assertNotIn("example-private-key", str(raised.exception))
        self.assertIn("[REDACTED]", str(raised.exception))

    def test_wrong_web_key_mapping(self):
        with self.assertRaises(deploy.DeploymentError):
            deploy.validate_mapping("/subscriptions/first/resourceGroups/a/providers/Microsoft.WebIQ/accounts/a",
                                    "/subscriptions/second/resourceGroups/b/providers/Microsoft.WebIQ/accounts/b")

    def test_distinct_environment_paths(self):
        event = deploy.Event.__new__(deploy.Event)
        event.directory = deploy.ROOT / "local-only" / "event-config" / "state"
        first, second = self.manifest()["participants"]
        self.assertNotEqual(event.env_path(first), event.env_path(second))
        self.assertNotEqual(event.repo(first), event.repo(second))
        self.assertNotEqual(event.env_path(first), deploy.ROOT / ".env")

    def test_owner_collision(self):
        for group in ({}, {"tags": {deploy.OWNER_TAG: "another"}}):
            with self.assertRaises(deploy.DeploymentError):
                deploy.assert_owner(group, "ours")
        deploy.assert_owner({"tags": {deploy.OWNER_TAG: "ours"}}, "ours")

    def test_new_deployments_share_one_group_per_subscription(self):
        event = deploy.Event.__new__(deploy.Event)
        event.manifest = self.manifest()
        first, second = event.manifest["participants"]
        event.manifest["hostingSubscriptionId"] = first["subscriptionId"]
        event.owner = "ours"
        event.state = {"participants": {p["name"]: {"outputs": {}} for p in (first, second)}}
        with patch.object(deploy, "az", side_effect=lambda *args: False if args[2] == "exists" else {}):
            first_backend = event.group(first, "backend")
            self.assertEqual(event.group(first, "vm"), first_backend)
            self.assertEqual(event.group(second, "vm"), first_backend)
            self.assertEqual(event.group(second, "backend")[1], first_backend[1])
            self.assertNotEqual(event.group(second, "backend")[0], first_backend[0])

    def test_recorded_groups_are_preserved_without_resource_moves(self):
        event = deploy.Event.__new__(deploy.Event)
        event.manifest = self.manifest()
        participant = event.manifest["participants"][0]
        event.owner = "ours"
        event.state = {"participants": {participant["name"]: {"outputs": {
            "backend": {"subscriptionId": participant["subscriptionId"], "resourceGroup": "rg-original"}
        }}}}
        with patch.object(deploy, "az", side_effect=lambda *args: True if args[2] == "exists" else {
            "tags": {deploy.OWNER_TAG: "ours"}
        }):
            self.assertEqual(event.group(participant, "backend"), (participant["subscriptionId"], "rg-original"))

    def test_preview_refuses_existing_resource_changes_or_missing_evidence(self):
        deploy.assert_safe_changes([{"changeType": "Create"}, {"changeType": "NoChange"}])
        for changes in ([], [{"changeType": "Modify"}], [{"changeType": "Delete"}]):
            with self.subTest(changes=changes), self.assertRaises(deploy.DeploymentError):
                deploy.assert_safe_changes(changes)

    def test_approved_network_update_cannot_modify_other_resources(self):
        nsg = "/subscriptions/test/resourceGroups/owned/providers/Microsoft.Network/networkSecurityGroups/vm-nsg"
        deploy.assert_safe_changes([{"changeType": "Modify", "resourceId": nsg}], nsg)
        deploy.assert_safe_changes([{"changeType": "Modify", "resourceId": nsg + "/securityRules/ApprovedSsh"}], nsg)
        for change in (
            {"changeType": "Delete", "resourceId": nsg},
            {"changeType": "Modify", "resourceId": nsg + "-other"},
            {"changeType": "Modify", "resourceId": nsg + "/securityRules/DenyOtherInbound"},
        ):
            with self.subTest(change=change), self.assertRaises(deploy.DeploymentError):
                deploy.assert_safe_changes([change], nsg)

    def test_ssh_source_requires_explicit_ipv4_and_normalizes_single_address(self):
        self.assertEqual(deploy.ssh_source("192.0.2.10"), "192.0.2.10/32")
        for value in (None, "not-a-network", "::1"):
            with self.subTest(value=value), self.assertRaises(deploy.DeploymentError):
                deploy.ssh_source(value)

    def test_changed_template_or_parameters_cannot_reuse_a_successful_preview(self):
        event = deploy.Event.__new__(deploy.Event)
        participant = {"name": "one"}
        approved = {"sshSourceAddressPrefix": "192.0.2.10/32"}
        event.state = {"preflight": {"status": "succeeded"}, "participants": {"one": {
            "phases": {"preview-vm": {"status": "succeeded"}},
            "outputs": {"preview-vm": {
                "parameterHash": deploy.parameter_hash(approved), "templateHash": "approved-template"
            }},
        }}}
        for parameters, template in (
            ({"sshSourceAddressPrefix": "0.0.0.0/0"}, "approved-template"),
            (approved, "changed-template"),
        ):
            with self.subTest(template=template), patch.object(event, "template_hash", return_value=template), \
                 patch.object(deploy, "az") as azure:
                with self.assertRaises(deploy.Blocked):
                    event.deploy(participant, "vm", parameters)
                azure.assert_not_called()

    def test_failure_propagates_and_is_persisted(self):
        event = deploy.Event.__new__(deploy.Event)
        event.state = {"participants": {"one": {"phases": {}}}}
        participant = {"name": "one"}
        with patch.object(event, "save") as save:
            def fail(_):
                raise deploy.DeploymentError("data failed")
            with self.assertRaises(deploy.DeploymentError):
                event.phase(participant, "configure-data", fail)
            self.assertEqual(event.entry(participant)["phases"]["configure-data"]["status"], "failed")
            self.assertEqual(save.call_count, 2)

    def test_zero_exit_does_not_mask_missing_documents(self):
        with self.assertRaises(deploy.DeploymentError):
            deploy.verify_counts({"hrdocs": 20, "healthdocs": 10}, {"hrdocs": 20, "healthdocs": 0})

    def test_nonignored_or_external_secrets_rejected(self):
        with self.assertRaises(deploy.DeploymentError):
            deploy.private_path(deploy.ROOT / "infra" / "event" / "secret.json")
        with self.assertRaises(deploy.DeploymentError):
            deploy.private_path(deploy.ROOT.parent / "secret.json")
        self.assertTrue(deploy.private_path("local-only/event-config/state/private.json").is_absolute())
        with self.assertRaises(deploy.DeploymentError):
            deploy.private_path("local-only/outside-event-config.json")

    def test_windows_bash_scripts_are_normalized_only_in_uploaded_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "source"
            root.mkdir()
            source = root / "bootstrap.sh"
            original = b"#!/usr/bin/env bash\r\nset -euo pipefail\r\n"
            source.write_bytes(original)
            destination = Path(directory) / "upload"
            with patch.object(deploy, "ROOT", root), \
                 patch.object(deploy.subprocess, "run", return_value=type("Result", (), {"returncode": 1})()):
                deploy.copy_repository(destination)
            self.assertNotIn(b"\r", (destination / "bootstrap.sh").read_bytes())
            self.assertEqual(source.read_bytes(), original)

    def test_concurrent_commands_cannot_overwrite_shared_deployment_state(self):
        from filelock import FileLock

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            with FileLock(str(path / "deployment.lock")), \
                 patch.object(deploy, "private_path", return_value=path), \
                 patch.object(deploy, "execute") as execute:
                status = deploy.main(["status", "--manifest", "unused.json"])
            self.assertEqual(status, 2)
            execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
