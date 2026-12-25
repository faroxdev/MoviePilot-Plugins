"""无需安装 MoviePilot，隔离运行两个版本的上传与删除流程。"""

import ast
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock


def load_plugin(version):
    path = (
        Path(__file__).resolve().parents[1]
        / f"plugins.v{version}/downloader115fastupload/__init__.py"
    )
    module = ast.parse(path.read_text())
    plugin = next(
        n
        for n in module.body
        if isinstance(n, ast.ClassDef) and n.name == "Downloader115FastUpload"
    )
    plugin.bases = []
    plugin.body = [
        n
        for n in plugin.body
        if isinstance(n, ast.FunctionDef)
        and n.name
        in {
            "_local_content_path",
            "_qb_selection",
            "_upload_selection",
            "_process_torrent",
            "_delete_after_upload",
            "_record_failure",
            "_result_failed_files",
            "_last_output",
        }
    ]
    namespace = dict(Path=Path, tempfile=tempfile, time=time, logger=Mock())
    source = "from __future__ import annotations\n" + ast.unparse(plugin)
    exec(source, namespace)
    return namespace[plugin.name]


class SelectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "Show"
        self.root.mkdir()
        self.torrent = dict(
            hash="test", content_path=str(self.root), save_path=tmp.name
        )
        self.files = []
        for i in range(10):
            name = f"E{i:02}.mkv"
            self.files.append(
                dict(name=f"Show/{name}", priority=int(i == 7), progress=1, size=1)
            )
            (self.root / name).write_bytes(b"x")
        (self.root / "extra.!qB").touch()
        self.qb = Mock()
        self.qb.get_files.return_value = self.files
        self.chain = Mock()
        self.p = self.plugin()
        self.p._tasks = {
            "k": {"failed_files": [{"path": str(self.root / "extra.!qB")}]}
        }
        self.p._downloader = "qb"
        self.p._retry_interval = 3600
        for name in (
            "_append_history",
            "_save_state",
            "_notify_result",
            "_cancel_retry",
            "_schedule_retry",
        ):
            setattr(self.p, name, Mock())
        self.p._run_upload_attempt = Mock(side_effect=self.success)

    def success(self, path, title, cid=None):
        files = list(path.rglob("*")) if path.is_dir() else [path]
        self.assertEqual([p.name for p in files], ["E07.mkv"])
        self.assertEqual(files[0].read_bytes(), b"x")
        return True, "", {"success": [str(files[0])]}

    def process(self):
        self.p._process_torrent(self.chain, self.torrent, "k", self.qb)

    def test_aggregate_size_differs_from_selected_files(self):
        self.torrent["selected_size"] = 16384
        self.process()
        self.chain.remove_torrents.assert_called_once()
        self.assertEqual(self.qb.get_files.call_count, 2)

    def test_old_failure(self):
        self.process()
        self.chain.remove_torrents.assert_called_once_with(
            hashs=["test"], delete_file=True, downloader="qb"
        )
        self.assertFalse(self.p._run_upload_attempt.call_args.args[0].exists())

    def test_change_before_delete(self):
        self.qb.get_files.side_effect = [
            self.files,
            self.files + [dict(name="Show/new", priority=1, progress=0, size=1)],
        ]
        self.process()
        self.chain.remove_torrents.assert_not_called()

    def test_unconfirmed(self):
        for files in (
            None,
            [],
            [dict(self.files[7], progress=0.9)],
            [dict(self.files[7], size=2)],
        ):
            self.qb.get_files.return_value = files
            self.process()
        self.p._run_upload_attempt.assert_not_called()
        self.chain.remove_torrents.assert_not_called()

    def test_single_file(self):
        self.torrent["content_path"] = str(self.root / "E07.mkv")
        self.qb.get_files.return_value = [self.files[7]]
        self.process()
        self.chain.remove_torrents.assert_called_once()

    def test_delete_retry_changed_selection(self):
        self.chain.remove_torrents.return_value = False
        self.process()
        self.files[6]["priority"] = 1
        self.p._delete_after_upload(self.chain, self.torrent, "k", self.qb)
        self.chain.remove_torrents.assert_called_once()
        self.assertEqual(self.p._tasks["k"]["status"], "upload_failed")

    def test_missing_result(self):
        self.p._run_upload_attempt.side_effect = lambda *_: (True, "", None)
        self.process()
        self.chain.remove_torrents.assert_not_called()

    def test_retry(self):
        self.files[8]["priority"] = 1
        self.p._run_upload_attempt.side_effect = lambda path, title: (
            False,
            "",
            {
                "success": [str(path / "E08.mkv")],
                "failed": [{"path": str(path / "E07.mkv"), "cid": 42}],
            },
        )
        self.process()
        self.chain.remove_torrents.assert_not_called()
        self.p._run_upload_attempt.side_effect = self.success
        self.process()
        self.p._run_upload_attempt.assert_called_with(
            self.root / "E07.mkv", "test", cid=42
        )
        self.chain.remove_torrents.assert_called_once()


SelectionTests.plugin = load_plugin(2)


class V3SelectionTests(SelectionTests):
    plugin = load_plugin(3)
