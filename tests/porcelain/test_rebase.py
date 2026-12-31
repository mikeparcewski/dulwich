# test_rebase.py -- tests for porcelain rebase
# Copyright (C) 2025 Dulwich contributors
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

"""Tests for porcelain rebase functions."""

import importlib.util
import os
import shutil
import tempfile

from dulwich import porcelain
from dulwich.repo import Repo

from . import DependencyMissing, PorcelainTestCase, TestCase


class RebasePorcelainTestCase(TestCase):
    """Tests for the porcelain rebase function."""

    def setUp(self):
        """Set up test repository."""
        super().setUp()
        self.test_dir = tempfile.mkdtemp()
        self.repo = Repo.init(self.test_dir)

        # Create initial commit
        with open(os.path.join(self.test_dir, "README.md"), "wb") as f:
            f.write(b"# Test Repository\n")

        self.repo.get_worktree().stage(["README.md"])
        self.initial_commit = self.repo.get_worktree().commit(
            message=b"Initial commit",
            committer=b"Test User <test@example.com>",
            author=b"Test User <test@example.com>",
        )

    def tearDown(self):
        """Clean up test directory."""
        shutil.rmtree(self.test_dir)

    def test_porcelain_rebase(self):
        """Test rebase through porcelain interface."""
        # Create and checkout feature branch
        self.repo.refs[b"refs/heads/feature"] = self.initial_commit
        porcelain.checkout(self.repo, "feature")

        # Add commit to feature branch
        with open(os.path.join(self.test_dir, "feature.txt"), "wb") as f:
            f.write(b"Feature file\n")

        porcelain.add(self.repo, ["feature.txt"])
        porcelain.commit(
            self.repo,
            message="Add feature",
            author="Test User <test@example.com>",
            committer="Test User <test@example.com>",
        )

        # Switch to main and add different commit
        porcelain.checkout(self.repo, "master")

        with open(os.path.join(self.test_dir, "main.txt"), "wb") as f:
            f.write(b"Main file\n")

        porcelain.add(self.repo, ["main.txt"])
        porcelain.commit(
            self.repo,
            message="Main update",
            author="Test User <test@example.com>",
            committer="Test User <test@example.com>",
        )

        # Switch back to feature and rebase
        porcelain.checkout(self.repo, "feature")

        # Perform rebase
        new_shas = porcelain.rebase(self.repo, "master")

        # Should have rebased one commit
        self.assertEqual(len(new_shas), 1)

        # Check that the rebased commit has the correct parent and tree
        feature_head = self.repo.refs[b"refs/heads/feature"]
        feature_commit_obj = self.repo[feature_head]

        # Should have master as parent
        master_head = self.repo.refs[b"refs/heads/master"]
        self.assertEqual(feature_commit_obj.parents, [master_head])

        # Tree should have both files
        tree = self.repo[feature_commit_obj.tree]
        self.assertIn(b"feature.txt", tree)
        self.assertIn(b"main.txt", tree)
        self.assertIn(b"README.md", tree)


class RebaseRenameTests(PorcelainTestCase):
    """Rebasing follows renames, as git's rebase does."""

    def setUp(self) -> None:
        super().setUp()
        self.repo_path = os.path.join(self.test_dir, "repo")
        shutil.rmtree(self.repo_path, ignore_errors=True)
        self.repo = Repo.init(self.repo_path, mkdir=True)
        self.addCleanup(self.repo.close)

    def _write(self, name: str, content: bytes) -> None:
        path = os.path.join(self.repo_path, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(content)

    def _read(self, name: str) -> bytes:
        with open(os.path.join(self.repo_path, name), "rb") as f:
            return f.read()

    def _commit(self, message: bytes) -> bytes:
        porcelain.add(self.repo, paths=[self.repo_path])
        return porcelain.commit(
            self.repo,
            message=message,
            committer=b"Jane <jane@example.com>",
            author=b"John <john@example.com>",
        )

    def test_rebase_follows_rename(self) -> None:
        """A commit that edits a renamed file is rebased onto the new name."""
        if importlib.util.find_spec("merge3") is None:
            raise DependencyMissing("merge3")

        self._write("dir/f.txt", b"10\n20\n30\n40\n")
        self._write("dir/o.txt", b"keep\n")
        self._commit(b"base")

        # The feature commit edits dir/f.txt.
        porcelain.branch_create(self.repo_path, "feature")
        porcelain.checkout(self.repo_path, "feature")
        self._write("dir/f.txt", b"10\nT\n30\n40\n")
        porcelain.add(self.repo, paths=["dir"])
        porcelain.commit(
            self.repo,
            message=b"edit f",
            committer=b"Jane <jane@example.com>",
            author=b"John <john@example.com>",
        )

        # Meanwhile master renames the file and changes another one.
        porcelain.checkout(self.repo_path, "master")
        porcelain.mv(self.repo, "dir/f.txt", "dir/g.txt")
        self._write("dir/o.txt", b"keep\nand more\n")
        porcelain.add(self.repo, paths=["dir"])
        self._commit(b"rename f to g")

        porcelain.checkout(self.repo_path, "feature")
        new_shas = porcelain.rebase(self.repo_path, "master")

        self.assertEqual(1, len(new_shas))

        # The rebased commit carries the edit at the name the file moved to.
        # (porcelain.rebase does not refresh the working tree; that is a
        # separate gap, so the commit is what is checked here.)
        head = self.repo.refs[b"refs/heads/feature"]
        files = {}

        def collect(tree, prefix: str = "") -> None:
            for path, _mode, sha in tree.iteritems():
                obj = self.repo.object_store[sha]
                if hasattr(obj, "iteritems"):
                    collect(obj, prefix + path.decode() + "/")
                else:
                    files[prefix + path.decode()] = obj.as_raw_string()

        collect(self.repo[self.repo[head].tree])
        self.assertEqual(
            {"dir/g.txt": b"10\nT\n30\n40\n", "dir/o.txt": b"keep\nand more\n"},
            files,
        )
