# test_revert.py -- Tests for porcelain revert
# Copyright (C) 2026 Jelmer Vernooij <jelmer@jelmer.uk>
#
# SPDX-License-Identifier: Apache-2.0 OR GPL-2.0-or-later
# Dulwich is dual-licensed under the Apache License, Version 2.0 and the GNU
# General Public License as published by the Free Software Foundation; version 2.0
# or (at your option) any later version. You can redistribute it and/or
# modify it under the terms of either of these two licenses.
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# You should have received a copy of the licenses; if not, see
# <http://www.gnu.org/licenses/> for a copy of the GNU General Public License
# and <http://www.apache.org/licenses/LICENSE-2.0> for a copy of the Apache
# License, Version 2.0.
#

"""Tests for porcelain revert."""

import importlib.util
import os
import unittest

from dulwich import porcelain
from dulwich.repo import Repo

from . import DependencyMissing, PorcelainTestCase


class RevertRenameTests(PorcelainTestCase):
    """Revert follows renames and records conflicts the way git does."""

    def setUp(self) -> None:
        super().setUp()
        if importlib.util.find_spec("merge3") is None:
            raise DependencyMissing("merge3")

    def _write(self, name: str, content: bytes) -> None:
        path = os.path.join(self.repo.path, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(content)

    def _read(self, name: str) -> bytes:
        with open(os.path.join(self.repo.path, name), "rb") as f:
            return f.read()

    def _commit(self, message: bytes) -> bytes:
        porcelain.add(self.repo, paths=[self.repo.path])
        return porcelain.commit(
            self.repo,
            message=message,
            committer=b"Jane <jane@example.com>",
            author=b"John <john@example.com>",
        )

    def _index_paths(self) -> list[bytes]:
        index = self.repo.open_index()
        return sorted(path for path, _ in index.iteritems())

    def test_revert_follows_rename(self) -> None:
        """Reverting a change to a file that was renamed applies it there."""
        self._write("dir/f.txt", b"10\n20\n30\n40\n")
        self._write("dir/o.txt", b"keep\n")
        self._commit(b"base")

        # The commit to revert changes dir/f.txt.
        self._write("dir/f.txt", b"10\nT\n30\n40\n")
        change = self._commit(b"change f")

        # Afterwards the file is renamed, and another file changes too, so the
        # revert cannot be applied without a three-way merge.
        porcelain.mv(self.repo, "dir/f.txt", "dir/g.txt")
        self._write("dir/o.txt", b"keep\nand more\n")
        self._commit(b"rename f to g")

        porcelain.revert(self.repo, [change])

        self.assertEqual([b"dir/g.txt", b"dir/o.txt"], self._index_paths())
        # The change is undone at the name the file moved to.
        self.assertEqual(b"10\n20\n30\n40\n", self._read("dir/g.txt"))
        self.assertEqual(b"keep\nand more\n", self._read("dir/o.txt"))

    def test_revert_conflict_records_index_stages(self) -> None:
        """A revert that conflicts leaves the three sides in the index."""

        def commit_bytes(content: bytes) -> bytes:
            self._write("foo", content)
            return self._commit(b"update foo")

        commit_bytes(b"initial\n")
        change_sha = commit_bytes(b"change\n")
        commit_bytes(b"later\n")

        self.assertRaises(porcelain.Error, porcelain.revert, self.repo, [change_sha])

        from dulwich.index import ConflictedIndexEntry

        entry = self.repo.open_index()[b"foo"]
        self.assertIsInstance(entry, ConflictedIndexEntry)
        assert isinstance(entry, ConflictedIndexEntry)
        self.assertIsNotNone(entry.ancestor)
        self.assertIsNotNone(entry.this)
        self.assertIsNotNone(entry.other)
        # A revert is not a merge, so no merge state is left behind.
        self.assertFalse(
            os.path.exists(os.path.join(self.repo.controldir(), "MERGE_HEAD"))
        )

    def test_revert_renames_off_from_config(self) -> None:
        """merge.renames=false makes a revert conflict at the old name."""
        self._write("dir/f.txt", b"10\n20\n30\n40\n")
        self._commit(b"base")
        self._write("dir/f.txt", b"10\nT\n30\n40\n")
        change = self._commit(b"change f")
        porcelain.mv(self.repo, "dir/f.txt", "dir/g.txt")
        self._commit(b"rename f to g")

        with Repo(self.repo.path) as r:
            config = r.get_config()
            config.set((b"merge",), b"renames", "false")
            config.write_to_path()

        self.assertRaises(porcelain.Error, porcelain.revert, self.repo, [change])

        # Without rename following the revert cannot be applied at all: the
        # old name is gone and the new one is untouched.
        self.assertEqual([b"dir/f.txt", b"dir/g.txt"], self._index_paths())


if __name__ == "__main__":
    unittest.main()
