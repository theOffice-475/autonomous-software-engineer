import base64
import io
import os
import tarfile
import unittest
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory

from sandbox import runner, worker


def archive(entries):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, content, kind in entries:
            info = tarfile.TarInfo(name)
            info.type = kind
            info.size = len(content) if kind == tarfile.REGTYPE else 0
            if kind == tarfile.SYMTYPE:
                info.linkname = "/etc"
            tar.addfile(info, io.BytesIO(content) if info.size else None)
    return buffer.getvalue()


class ArchiveTests(unittest.TestCase):
    def test_extracts_regular_files(self):
        data = archive([("snapshot/test.py", b"pass\n", tarfile.REGTYPE)])
        with TemporaryDirectory() as root:
            source = Path(root) / "snapshot.tar.gz"
            target = Path(root) / "source"
            target.mkdir()
            source.write_bytes(data)
            runner.extract_snapshot(source, target)
            self.assertEqual((target / "test.py").read_text(), "pass\n")

    def test_rejects_traversal_and_links(self):
        for name, kind in [("snapshot/../escape", tarfile.REGTYPE), ("snapshot/link", tarfile.SYMTYPE)]:
            with self.subTest(name=name), TemporaryDirectory() as root:
                source = Path(root) / "snapshot.tar.gz"
                target = Path(root) / "source"
                target.mkdir()
                source.write_bytes(archive([(name, b"data", kind)]))
                with self.assertRaises(runner.InvalidArchive):
                    runner.extract_snapshot(source, target)
                self.assertFalse((Path(root) / "escape").exists())

    def test_rejects_oversized_snapshot_file(self):
        data = archive([("snapshot/file", b"12345", tarfile.REGTYPE)])
        with TemporaryDirectory() as root:
            source = Path(root) / "snapshot.tar.gz"
            source.write_bytes(data)
            previous = runner.MAX_FILE_BYTES
            runner.MAX_FILE_BYTES = 4
            try:
                with self.assertRaises(runner.InvalidArchive):
                    runner.extract_snapshot(source, Path(root))
            finally:
                runner.MAX_FILE_BYTES = previous


@unittest.skipUnless(os.getenv("FORGE_DOCKER_SMOKE") == "1", "Requires the local Docker runner image")
class DockerSmokeTests(unittest.TestCase):
    def test_applies_diff_and_runs_without_network_or_credentials(self):
        source = b"VALUE = 1\n"
        test = b"""import os
import socket
import pytest
from value import VALUE

def test_change():
    assert VALUE == 2
    assert os.geteuid() != 0
    assert not os.path.exists('/var/run/docker.sock')
    assert not any(key.startswith(('GITHUB_', 'LLM_', 'AWS_')) for key in os.environ)
    with pytest.raises(OSError):
        socket.create_connection(('1.1.1.1', 443), timeout=1)
    with pytest.raises(OSError):
        open('/input/proposal.diff', 'w')
"""
        data = archive([
            ("snapshot/value.py", source, tarfile.REGTYPE),
            ("snapshot/test_value.py", test, tarfile.REGTYPE),
        ])
        diff = "--- a/value.py\n+++ b/value.py\n@@ -1 +1 @@\n-VALUE = 1\n+VALUE = 2\n"
        status, output = worker.execute({
            "id": uuid.uuid4().hex,
            "snapshot": base64.b64encode(data).decode(),
            "diff": diff,
        })
        self.assertEqual(status, "passed", output)
        self.assertIn("1 passed", output)

    def test_rejects_unapplicable_patch(self):
        data = archive([("snapshot/value.py", b"VALUE = 1\n", tarfile.REGTYPE)])
        status, output = worker.execute({
            "id": uuid.uuid4().hex,
            "snapshot": base64.b64encode(data).decode(),
            "diff": "--- a/value.py\n+++ b/value.py\n@@ -1 +1 @@\n-VALUE = 9\n+VALUE = 2\n",
        })
        self.assertEqual(status, "rejected", output)

    def test_applies_diff_for_files_without_final_newlines(self):
        data = archive([
            ("snapshot/value.py", b"VALUE = 1", tarfile.REGTYPE),
            ("snapshot/test_value.py", b"from value import VALUE\ndef test_value(): assert VALUE == 2\n", tarfile.REGTYPE),
        ])
        diff = (
            "--- a/value.py\n+++ b/value.py\n@@ -1 +1 @@\n"
            "-VALUE = 1\n\\ No newline at end of file\n"
            "+VALUE = 2\n\\ No newline at end of file\n"
        )
        status, output = worker.execute({
            "id": uuid.uuid4().hex,
            "snapshot": base64.b64encode(data).decode(),
            "diff": diff,
        })
        self.assertEqual(status, "passed", output)

    def test_applies_new_test_file(self):
        data = archive([("snapshot/value.py", b"VALUE = 2\n", tarfile.REGTYPE)])
        diff = (
            "--- /dev/null\n+++ b/test_value.py\n@@ -0,0 +1,2 @@\n"
            "+from value import VALUE\n+def test_value(): assert VALUE == 2\n"
        )
        status, output = worker.execute({
            "id": uuid.uuid4().hex,
            "snapshot": base64.b64encode(data).decode(),
            "diff": diff,
        })
        self.assertEqual(status, "passed", output)
        self.assertIn("1 passed", output)


if __name__ == "__main__":
    unittest.main()
