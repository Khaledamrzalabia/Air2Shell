"""
Automated unit & integration tests for Air2Shell core services, security guards,
shell config loading, and simulation/defense endpoints.
"""

import os
import sys
import json
import stat
import tempfile
import subprocess
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
LAB_ROOT = os.path.join(REPO_ROOT, "lab")
if LAB_ROOT not in sys.path:
    sys.path.insert(0, LAB_ROOT)

from core.config_store import ConfigStore
from core.process_manager import ALLOWED_ENV_OVERRIDES, ProcessManager
from core.error_log import ErrorManager
from core.dependencies import DependencyChecker
from core.site_cloner import clone_target_url
from core.kill_chain import KillChain, ChainState


class TestConfigStore(unittest.TestCase):
    def test_roundtrip_no_double_escaping(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ConfigStore(tmp)
            val = 'Lab "Test" \\ Path'
            store.update_config({"TARGET_SSID": val})
            self.assertEqual(store.read_config()["TARGET_SSID"], val)
            # Second update must not double-escape
            store.update_config({"TARGET_CHANNEL": "6"})
            self.assertEqual(store.read_config()["TARGET_SSID"], val)

    def test_rejects_unsafe_shell_chars_and_bad_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ConfigStore(tmp)
            with self.assertRaises(ValueError):
                store.update_config({"bad-key": "1"})
            with self.assertRaises(ValueError):
                store.update_config({"TARGET_SSID": "$(id)"})
            with self.assertRaises(ValueError):
                store.update_config({"TARGET_SSID": "foo`whoami`"})


class TestSiteClonerSafeAwareness(unittest.TestCase):
    def test_generates_neutral_awareness_portal_no_forms(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = clone_target_url("http://portal.lab", lab_root=tmp)
            self.assertTrue(res["ok"])
            self.assertEqual(res["domain"], "portal.lab")
            self.assertEqual(res["forms_rewritten"], 0)
            self.assertEqual(res["target_ip"], "192.168.4.1")
            with open(res["file_path"], "r", encoding="utf-8") as f:
                content = f.read()
            self.assertIn("AIR2SHELL // ISOLATED ACADEMIC LAB", content)
            self.assertNotIn("<form", content.lower())

    def test_rejects_invalid_domain(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = clone_target_url('bad"domain<script>', lab_root=tmp)
            self.assertFalse(res["ok"])


class TestProcessManagerHardening(unittest.TestCase):
    def test_env_override_allowlist_blocks_dangerous_vars(self):
        self.assertNotIn("PATH", ALLOWED_ENV_OVERRIDES)
        self.assertNotIn("LD_PRELOAD", ALLOWED_ENV_OVERRIDES)
        self.assertNotIn("BASH_ENV", ALLOWED_ENV_OVERRIDES)
        self.assertIn("TARGET_CLIENT_IP", ALLOWED_ENV_OVERRIDES)
        self.assertIn("TARGET_SSID", ALLOWED_ENV_OVERRIDES)

    def test_bounded_log_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ConfigStore(tmp)
            err_mgr = ErrorManager(tmp)
            dep = DependencyChecker()
            pm = ProcessManager(tmp, store, err_mgr, dep)
            try:
                log_path = os.path.join(pm.logs_dir, "test_mod.log")
                with open(log_path, "w", encoding="utf-8") as f:
                    for i in range(5000):
                        f.write(f"line-{i:05d} " + ("x" * 40) + "\n")
                tail = pm._read_log_tail("test_mod", lines=5)
                lines = tail.splitlines()
                self.assertEqual(len(lines), 5)
                self.assertTrue(lines[-1].startswith("line-04999"))
            finally:
                pm._running = False


class TestKillChain(unittest.TestCase):
    def test_abort_is_idempotent(self):
        class DummyPM:
            def __init__(self):
                self.stopped = []
            def stop(self, mid):
                self.stopped.append(mid)
        with tempfile.TemporaryDirectory() as tmp:
            pm = DummyPM()
            kc = KillChain(pm, ConfigStore(tmp))
            res = kc.abort()
            self.assertTrue(res["ok"])
            self.assertEqual(kc.state, ChainState.ABORTED)
            # Idle abort should not spam stop calls
            self.assertEqual(pm.stopped, [])


class TestShellScripts(unittest.TestCase):
    def test_all_shell_scripts_are_executable_and_valid_syntax(self):
        for root, _, files in os.walk(LAB_ROOT):
            for fn in files:
                if fn.endswith(".sh"):
                    full = os.path.join(root, fn)
                    mode = os.stat(full).st_mode
                    self.assertTrue(mode & stat.S_IXUSR, f"Script missing +x: {full}")
                    r = subprocess.run(["bash", "-n", full], capture_output=True, text=True)
                    self.assertEqual(r.returncode, 0, f"Syntax error in {full}: {r.stderr}")

    def test_a2s_load_config_preserves_env_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = os.path.join(tmp, "config.env")
            with open(cfg, "w", encoding="utf-8") as f:
                f.write('TARGET_CLIENT_IP=""\nTARGET_SSID="FromFile"\nGATEWAY_IP="192.168.4.1"\n')
            cmd = (
                f'CONFIG_FILE="{cfg}" TARGET_CLIENT_IP="192.168.4.55" '
                f'bash -c \'. "{LAB_ROOT}/core/lib.sh"; a2s_load_config; '
                f'echo "$TARGET_CLIENT_IP|$TARGET_SSID|$GATEWAY_IP"\''
            )
            r = subprocess.run(cmd, shell=True, capture_output=True, text=True, check=True)
            self.assertEqual(r.stdout.strip(), "192.168.4.55|FromFile|192.168.4.1")


if __name__ == "__main__":
    unittest.main()
