"""Verify personal VM login, browser notebook execution and persistence."""

import argparse
import json
from pathlib import Path
import shlex
import sys
import uuid

from deploy import DEFAULT_STATE_DIR, DeploymentError, private_path, read_private, redact, secure_write


def verify(directory: Path, participant: str, user: str) -> dict:
    import paramiko
    from playwright.sync_api import sync_playwright, TimeoutError as BrowserTimeoutError
    import requests

    directory = private_path(directory)
    state = json.loads((directory / "state.json").read_text(encoding="utf-8"))
    entry = state["participants"][participant]
    if entry["phases"].get("configure-vm", {}).get("status") != "succeeded":
        raise DeploymentError("VM configuration must succeed before runtime verification.")
    host = entry["outputs"]["vm"]["publicHost"]
    ssh_password = read_private(directory / "ssh-password")
    jupyter_password = read_private(directory / participant / "jupyter-password")
    known_hosts = directory / participant / "known_hosts"
    marker = "EVENT_BROWSER_" + uuid.uuid4().hex
    notebook_name = f"event-check-{uuid.uuid4().hex}.ipynb"
    text_name = notebook_name.removesuffix(".ipynb") + ".txt"
    client = paramiko.SSHClient()
    client.load_host_keys(str(known_hosts))
    client.set_missing_host_key_policy(paramiko.RejectPolicy())
    result = {"host": host, "status": "failed", "checks": {}}
    created = False
    browser_cookies = []
    try:
        try:
            client.connect(host, username=user, password=ssh_password + "-invalid",
                           allow_agent=False, look_for_keys=False, timeout=30, auth_timeout=30)
        except paramiko.AuthenticationException:
            result["checks"]["invalid_ssh_password"] = "passed"
        else:
            raise DeploymentError("SSH accepted an incorrect password.")
        client.close()
        client.connect(host, username=user, password=ssh_password,
                       allow_agent=False, look_for_keys=False, timeout=30, auth_timeout=30)
        _, stdout, _ = client.exec_command("id -un")
        if stdout.read().decode().strip() != user or stdout.channel.recv_exit_status():
            raise DeploymentError("SSH did not authenticate the assigned workshop user.")
        _, stdout, _ = client.exec_command("sudo -n true")
        if stdout.channel.recv_exit_status() == 0:
            raise DeploymentError("Workshop user unexpectedly has administrator permissions.")
        result["checks"]["password_ssh_without_sudo"] = "passed"
        response = requests.get(f"https://{host}/api/contents", allow_redirects=False, timeout=30)
        if response.status_code not in (302, 401, 403):
            raise DeploymentError("Unauthenticated Jupyter API access was not rejected.")
        result["checks"]["https_and_unauthenticated_rejection"] = "passed"
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context()
            page = context.new_page()
            page.goto(f"https://{host}/lab", wait_until="domcontentloaded", timeout=90000)
            password_input = page.locator('input[name="password"]')
            password_input.fill(jupyter_password)
            password_input.press("Enter")
            page.wait_for_selector(".jp-LabShell", timeout=90000)
            cookies = context.cookies()
            browser_cookies = cookies
            xsrf = next((cookie["value"] for cookie in cookies if cookie["name"] == "_xsrf"), None)
            if not xsrf:
                raise DeploymentError("Authenticated Jupyter browser session has no XSRF cookie.")
            headers = {"X-XSRFToken": xsrf}
            code = (
                "from pathlib import Path\n"
                f"Path({text_name!r}).write_text({marker!r}, encoding='utf-8')\n"
                f"print({marker!r})"
            )
            notebook = {
                "nbformat": 4, "nbformat_minor": 5,
                "metadata": {"kernelspec": {"name": "python3", "display_name": "Python 3", "language": "python"}},
                "cells": [{"id": uuid.uuid4().hex, "cell_type": "code", "metadata": {},
                           "source": code, "execution_count": None, "outputs": []}],
            }
            put = context.request.put(
                f"https://{host}/api/contents/{notebook_name}",
                data={"type": "notebook", "content": notebook}, headers=headers,
            )
            if put.status not in (200, 201):
                raise DeploymentError(f"Authenticated notebook creation failed: HTTP {put.status}.")
            created = True
            page.goto(f"https://{host}/lab/workspaces/{uuid.uuid4().hex}/tree/{notebook_name}",
                      wait_until="domcontentloaded", timeout=90000)
            page.wait_for_selector(".jp-Notebook .jp-CodeCell .cm-content", timeout=90000)
            status_selector = f'[title="Change kernel for {notebook_name}"]'
            page.wait_for_function(
                "(selector) => {const e=document.querySelector(selector); "
                "return e && !/Initializing|Connecting/.test(e.textContent);}",
                arg=status_selector, timeout=60000,
            )
            page.locator('[title="Switch kernel"]').click()
            kernel_dialog = page.get_by_role("dialog").filter(has_text="Select Kernel")
            kernel_dialog.wait_for(state="visible", timeout=30000)
            kernel_dialog.locator("select").select_option(label="Python 3 (ipykernel)")
            kernel_dialog.locator("button.jp-mod-accept").click()
            kernel_dialog.wait_for(state="hidden", timeout=30000)
            page.locator(status_selector).filter(has_text="Idle").wait_for(timeout=60000)
            editor = page.locator(".jp-Notebook .jp-CodeCell .cm-content").first
            editor.click()
            page.get_by_role("menuitem", name="Run", exact=True).click()
            page.get_by_role("menuitem", name="Run All Cells", exact=True).click()
            try:
                page.locator(".jp-OutputArea-output").filter(has_text=marker).wait_for(timeout=90000)
            except BrowserTimeoutError:
                dialogs = page.get_by_role("dialog").all_text_contents()
                notebook_text = page.locator(".jp-Notebook").inner_text()[:2000]
                sessions = context.request.get(f"https://{host}/api/sessions").json()
                raise DeploymentError(
                    f"Browser cell did not produce output. Dialogs: {dialogs[:4]!r}. "
                    f"Notebook: {notebook_text!r}. Sessions: {sessions!r}"
                ) from None
            page.keyboard.press("Control+s")
            read_back = context.request.get(f"https://{host}/api/contents/{text_name}")
            if read_back.status != 200 or read_back.json().get("content") != marker:
                raise DeploymentError("Browser kernel output was not persisted on disk.")
            result["checks"]["browser_login_notebook_kernel_write_read"] = "passed"
            browser.close()
        client.close()
        client.connect(host, username=user, password=ssh_password,
                       allow_agent=False, look_for_keys=False, timeout=30, auth_timeout=30)
        _, stdout, _ = client.exec_command("cat -- " + shlex.quote(f"/home/{user}/workshop/{text_name}"))
        if stdout.read().decode() != marker or stdout.channel.recv_exit_status():
            raise DeploymentError("Saved notebook data did not survive SSH reconnection.")
        result["checks"]["ssh_reconnect_persistence"] = "passed"
        result["status"] = "passed"
        return result
    finally:
        if created and browser_cookies:
            with requests.Session() as session:
                for cookie in browser_cookies:
                    session.cookies.set(cookie["name"], cookie["value"], domain=cookie["domain"], path=cookie["path"])
                response = session.get(f"https://{host}/api/sessions", timeout=30)
                response.raise_for_status()
                for item in response.json():
                    if item.get("path") == notebook_name:
                        deleted = session.delete(
                            f"https://{host}/api/sessions/{item['id']}",
                            headers={"X-XSRFToken": xsrf}, timeout=30,
                        )
                        deleted.raise_for_status()
        if created and client.get_transport() and client.get_transport().is_active():
            paths = [f"/home/{user}/workshop/{name}" for name in (notebook_name, text_name)]
            _, stdout, _ = client.exec_command("rm -f -- " + " ".join(shlex.quote(path) for path in paths))
            if stdout.channel.recv_exit_status():
                print("Runtime verification temporary-file cleanup failed.", file=sys.stderr)
        client.close()


def main() -> int:
    import paramiko
    from playwright.sync_api import Error as BrowserError
    import requests

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=Path(DEFAULT_STATE_DIR))
    parser.add_argument("--participant", required=True)
    parser.add_argument("--user", default="workshop")
    args = parser.parse_args()
    report_path = private_path(args.state_dir / args.participant / "vm-verification.json")
    try:
        report = verify(args.state_dir, args.participant, args.user)
    except (DeploymentError, paramiko.SSHException, BrowserError, requests.RequestException, OSError, ValueError, KeyError) as exc:
        error = redact(f"{type(exc).__name__}: {exc}")
        secure_write(report_path, json.dumps({"status": "failed", "error": error}, indent=2))
        print(f"FAIL VM runtime verification: {error}", file=sys.stderr)
        return 1
    secure_write(report_path, json.dumps(report, indent=2))
    print(f"PASS {args.participant}: SSH, HTTPS, browser notebook kernel and persistence.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
