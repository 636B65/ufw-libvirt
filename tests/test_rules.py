import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "ufw-libvirt.sh"


class UfwTest(unittest.TestCase):
    def test_preexisting_rule_remains_and_backend_failure_is_reported(self):
        with tempfile.TemporaryDirectory() as work:
            tmp = Path(work)
            command = tmp / "ufw"
            command.write_text("""#!/bin/bash
printf '%s\\n' "$*" >>"$MOCK_LOG"
case "$*" in
  status*) echo "Status: inactive";;
  *delete*"port 53 proto tcp"*) echo "backend denied"; exit 1;;
  *delete*) echo "Rule deleted";;
  *"port 53 proto udp"*) echo "Skipping adding existing rule";;
  *) echo "Rule added";;
esac
""")
            command.chmod(0o755)
            virsh = tmp / "virsh"
            virsh.write_text("""#!/bin/bash
echo "<network><bridge name='virbr0'/><ip address='10.24.12.1' prefix='16'/></network>"
""")
            virsh.chmod(0o755)
            log = tmp / "ufw.log"
            env = dict(os.environ, PATH=f"{tmp}:{os.environ['PATH']}", MOCK_LOG=str(log))
            subnet = ["--subnet", "10.24.0.0/16"]

            subprocess.run(["bash", "-n", SCRIPT], check=True)
            subprocess.run(["bash", SCRIPT, "--dry-run", *subnet], env=env, check=True)
            self.assertFalse(log.exists(), "dry-run must not call UFW")

            # Run the production code in a test copy whose two host boundaries
            # (sudo and on-disk state) are replaced with a non-root temp fixture.
            source = SCRIPT.read_text()
            state_line = "state_dir=/var/lib/ufw-libvirt"
            root_check = "if [[ $MODE != dry-run && $EUID -ne 0 ]]; then"
            self.assertEqual(source.count(state_line), 1)
            self.assertEqual(source.count(root_check), 1)
            fixture = tmp / SCRIPT.name
            fixture.write_text(source.replace(state_line, f'state_dir="{tmp}/state"')
                               .replace(root_check, "if false; then"))
            entrypoint = ["bash", fixture, *subnet]
            apply = subprocess.run(entrypoint, env=env, check=True, capture_output=True, text=True)
            self.assertNotIn("but --subnet", apply.stderr, apply.stderr)
            remove = subprocess.run([*entrypoint, "--remove"], env=env, capture_output=True, text=True)
            self.assertEqual(remove.returncode, 1, remove)
            self.assertIn("backend denied", remove.stderr)
            deletes = [line for line in log.read_text().splitlines() if "delete" in line]
            self.assertFalse(any("port 53 proto udp" in line for line in deletes))
            self.assertEqual(len(deletes), 3)
            self.assertEqual(len(list((tmp / "state").iterdir())), 2)  # lock + failed rule

            # Rules that were deleted by hand must not block --remove forever.
            command.write_text("""#!/bin/bash
case "$*" in
  status*) echo "Status: active"; for i in {1..20000}; do echo "rule $i"; done;;
  *delete*) echo "Could not delete non-existent rule";;
  *) echo "Rule added";;
esac
""")
            subprocess.run([*entrypoint, "--remove"], env=env, check=True, capture_output=True, text=True)
            self.assertEqual([p.name for p in (tmp / "state").iterdir()], ["lock"])

            # A long rule list must not make an active firewall look inactive.
            apply = subprocess.run(entrypoint, env=env, check=True, capture_output=True, text=True)
            self.assertIn("Rules are live", apply.stdout)
            self.assertNotIn("INACTIVE", apply.stderr)
