"""Tests for how `heavy` reads free memory inside a cgroup v2 limit. Run: python3 -m unittest discover tests"""
import contextlib
import importlib.machinery
import importlib.util
import io
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HEAVY = os.path.join(os.path.dirname(__file__), "..", "bin", "heavy")
MB = 2**20
HOST = 64 * 1024 * MB


def load_heavy():
    sys.dont_write_bytecode = True
    loader = importlib.machinery.SourceFileLoader("heavy", HEAVY)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


Q = load_heavy()


class CgroupMemoryTest(unittest.TestCase):
    """A fake /sys/fs/cgroup tree; this process sits in /agents/job."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.fs = os.path.join(self.root, "cgroup")
        self.self_cgroup = os.path.join(self.root, "self_cgroup")
        self.member_of("0::/agents/job\n")

    def member_of(self, text):
        with open(self.self_cgroup, "w") as f:
            f.write(text)

    def group(self, path, limit=None, current=None, stat=None):
        d = os.path.join(self.fs, path)
        os.makedirs(d, exist_ok=True)
        for name, value in (("memory.max", limit), ("memory.current", current), ("memory.stat", stat)):
            if value is not None:
                with open(os.path.join(d, name), "w") as f:
                    f.write(f"{value}\n")

    def read(self):
        return Q.cgroup_memory(HOST, fs=self.fs, self_cgroup=self.self_cgroup)

    def test_limit_on_own_cgroup(self):
        self.group("agents/job", limit=1024 * MB, current=900 * MB, stat=f"anon {900 * MB}\nfile 0")
        self.assertEqual(self.read(), (12, 1024 * MB))

    def test_inactive_page_cache_counts_as_available(self):
        self.group("agents/job", limit=1024 * MB, current=900 * MB,
                   stat=f"anon {200 * MB}\nactive_file {200 * MB}\ninactive_file {500 * MB}")
        self.assertEqual(self.read(), (60, 1024 * MB))  # 1024 - (900 - 500)

    def test_ancestor_filled_by_a_sibling(self):
        self.group("agents/job", limit="max", current=50 * MB)
        self.group("agents/other", limit="max", current=900 * MB)
        self.group("agents", limit=1024 * MB, current=950 * MB)
        self.assertEqual(self.read(), (7, 1024 * MB))

    def test_lowest_free_share_wins_not_smallest_limit(self):
        self.group("agents/job", limit=1024 * MB, current=512 * MB)  # 50%
        self.group("agents", limit=8192 * MB, current=7373 * MB)  # 9%
        self.assertEqual(self.read(), (9, 8192 * MB))

    def test_no_limit(self):
        self.group("agents/job", limit="max", current=900 * MB)
        self.group("agents", limit="max", current=900 * MB)
        self.assertIsNone(self.read())

    def test_limit_at_host_ram_is_ignored(self):
        self.group("agents/job", limit=HOST, current=HOST - MB)
        self.assertIsNone(self.read())

    def test_usage_over_limit_is_zero_free(self):
        self.group("agents/job", limit=1000 * MB, current=1100 * MB)
        self.assertEqual(self.read(), (0, 1000 * MB))

    def test_cache_over_usage_is_all_free(self):
        self.group("agents/job", limit=1000 * MB, current=100 * MB, stat=f"inactive_file {200 * MB}")
        self.assertEqual(self.read(), (100, 1000 * MB))

    def test_zero_limit_has_nothing_free(self):
        self.group("agents/job", limit=0, current=0)
        self.assertEqual(self.read(), (0, 0))

    def test_missing_stat_uses_raw_usage(self):
        self.group("agents/job", limit=1000 * MB, current=600 * MB)
        self.assertEqual(self.read(), (40, 1000 * MB))

    def test_missing_and_garbage_files_are_skipped(self):
        self.group("agents/job", limit="garbage", current=10 * MB)
        self.group("agents", limit=1000 * MB)  # no memory.current
        self.group("", limit=1000 * MB, current="", stat="")
        self.assertIsNone(self.read())

    def test_path_kept_verbatim(self):
        for name in ("job ", "job\r"):  # cgroup names may end in a space or a carriage return
            with self.subTest(name=name):
                self.member_of(f"0::/agents/{name}\n")
                self.group(f"agents/{name}", limit=1000 * MB, current=950 * MB)
                self.group("agents/job", limit=1000 * MB, current=100 * MB)
                self.assertEqual(self.read(), (5, 1000 * MB))

    @unittest.skipUnless(sys.platform.startswith("linux"), "file names must be UTF-8 on macOS")
    def test_path_with_non_utf8_bytes(self):
        with open(self.self_cgroup, "wb") as f:
            f.write(b"0::/agents/caf\xe9\n")
        self.group(os.fsdecode(b"agents/caf\xe9"), limit=1000 * MB, current=990 * MB)
        self.assertEqual(self.read(), (1, 1000 * MB))

    def test_path_not_visible_walks_up_to_root(self):
        self.member_of("0::/docker/abc123\n")
        self.group("", limit=1000 * MB, current=900 * MB)
        self.assertEqual(self.read(), (10, 1000 * MB))

    def test_path_outside_namespace_is_not_read(self):
        self.group("", limit=1000 * MB, current=900 * MB)
        for path in ("/../../x", "/../cgroup"):  # e.g. nsenter into a container: its limits are not ours
            with self.subTest(path=path):
                self.member_of(f"0::{path}\n")
                self.assertIsNone(self.read())

    def test_cgroup_v1_is_not_read(self):
        self.member_of("12:memory:/docker/abc123\n1:name=systemd:/docker/abc123\n")
        self.group("", limit=1000 * MB, current=900 * MB)
        self.assertIsNone(self.read())


class ReadIntsTest(unittest.TestCase):
    def test_meminfo_and_memory_stat_formats(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        p = os.path.join(d, "f")
        with open(p, "w") as f:
            f.write("MemTotal:       16384 kB\nMemAvailable:    4096 kB\nHugePages_Total:       0\n"
                    "inactive_file 5\nbroken line\n")
        self.assertEqual(Q.read_ints(p), {"MemTotal": 16384, "MemAvailable": 4096, "HugePages_Total": 0,
                                          "inactive_file": 5})


class MemInfoTest(unittest.TestCase):
    """mem_info() on Linux with a fixed /proc/meminfo (kB): 40% available."""

    def setUp(self):
        meminfo = {"MemTotal": 10000000, "MemAvailable": 4000000}
        for p in (mock.patch.object(Q.sys, "platform", "linux"),
                  mock.patch.object(Q, "read_ints", return_value=meminfo)):
            p.start()
            self.addCleanup(p.stop)

    def test_cgroup_gets_host_ram_in_bytes(self):
        with mock.patch.object(Q, "cgroup_memory", return_value=None) as cg:
            self.assertEqual(Q.mem_info(), (40, None))
        cg.assert_called_once_with(10000000 * 1024)

    def test_lower_cgroup_share_wins_and_is_named(self):
        with mock.patch.object(Q, "cgroup_memory", return_value=(19, 1024 * MB)):
            self.assertEqual(Q.mem_info(), (19, "cgroup limit 1.0 GB"))
        with mock.patch.object(Q, "cgroup_memory", return_value=(5, 512 * MB)):
            self.assertEqual(Q.mem_info(), (5, "cgroup limit 512 MB"))

    def test_higher_cgroup_share_keeps_host(self):
        with mock.patch.object(Q, "cgroup_memory", return_value=(60, 1024 * MB)):
            self.assertEqual(Q.mem_info(), (40, None))

    def test_cgroup_still_read_without_meminfo(self):
        with mock.patch.object(Q, "read_ints", side_effect=OSError), \
                mock.patch.object(Q, "cgroup_memory", return_value=(19, 1024 * MB)) as cg:
            self.assertEqual(Q.mem_info(), (19, "cgroup limit 1.0 GB"))
        cg.assert_called_once_with(float("inf"))
        with mock.patch.object(Q, "read_ints", side_effect=OSError), \
                mock.patch.object(Q, "cgroup_memory", return_value=None):
            self.assertEqual(Q.mem_info(), (100, None))

    def test_cgroup_error_falls_back_to_host(self):
        with mock.patch.object(Q, "cgroup_memory", side_effect=OSError):
            self.assertEqual(Q.mem_info(), (40, None))

    def test_status_names_the_limit(self):
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state)
        out = io.StringIO()
        env = {k: v for k, v in os.environ.items() if k not in ("HEAVY_SLOTS", "HEAVY_MIN_FREE")}
        with mock.patch.object(Q, "STATE", state), mock.patch.object(Q, "SLOTS_DIR", state), \
                mock.patch.object(Q, "WAIT_DIR", state), mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(Q, "cgroup_memory", return_value=(19, 1024 * MB)), \
                contextlib.redirect_stdout(out):
            Q.status()
        self.assertIn("free memory: 19% of cgroup limit 1.0 GB  (min to start: 25%)", out.getvalue())


if __name__ == "__main__":
    unittest.main()
