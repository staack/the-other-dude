"""Check a disposable OpenBao instance on an isolated GitHub-hosted runner."""

import json
import os
import secrets
import subprocess


def main():
    if os.getenv("RUNNER_ENVIRONMENT") != "github-hosted":
        raise SystemExit("Only run on disposable GitHub-hosted runners")
    project = "tod-test-" + secrets.token_hex(6)
    env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ["HOME"],
        "NATS_API_PASSWORD": secrets.token_hex(32),
        "NATS_POLLER_PASSWORD": secrets.token_hex(32),
        "WINBOX_WORKER_TOKEN": secrets.token_hex(32),
    }
    compose = [
        "docker",
        "compose",
        "-p",
        project,
        "--env-file",
        "/dev/null",
        "-f",
        "docker-compose.yml",
    ]

    def run(*args):
        # Never stream the handoff, token values or potentially sensitive logs.
        return subprocess.check_output(
            [*compose, *args], env=env, timeout=180, text=True
        )

    def start():
        run(
            "up", "--wait", "--wait-timeout", "100", "-d", "--force-recreate", "openbao"
        )

    def execute(*args):
        return run("exec", "-T", "openbao", *args)

    start()
    path = "/run/tod-bootstrap/init.json"
    init = json.loads(execute("cat", path))
    env["OPENBAO_TOKEN"] = init["root_token"]
    env["BAO_UNSEAL_KEY"] = init["unseal_keys_b64"][0]
    logs = run("logs", "openbao")
    if any(value in logs for value in (env["OPENBAO_TOKEN"], env["BAO_UNSEAL_KEY"])):
        raise SystemExit("Bootstrap secret appeared in container logs")
    start()
    execute("rm", "-f", path)
    execute(
        "sh",
        "-ec",
        """
        export BAO_TOKEN="$(cat /run/tod-api/token)"
        test -n "$BAO_TOKEN"
        bao write transit/keys/tenant_ci type=aes256-gcm96 >/dev/null
        cipher=$(bao write -field=ciphertext transit/encrypt/tenant_ci plaintext=dG9k)
        export BAO_TOKEN="$(cat /run/tod-poller/token)"
        test -n "$BAO_TOKEN"
        test "$(bao write -field=plaintext transit/decrypt/tenant_ci ciphertext="$cipher")" = dG9k
    """,
    )
    start()
    execute("test", "!", "-e", path)
    run("down", "--volumes")


if __name__ == "__main__":
    main()
