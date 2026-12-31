# test_porcelain_merge.py -- Tests for porcelain merge functionality
# Copyright (C) 2024 Jelmer Vernooij <jelmer@jelmer.uk>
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

"""Tests for porcelain merge functionality."""

import importlib.util
import os
import shutil
import stat
import tempfile
import unittest

from dulwich import porcelain
from dulwich.index import InvalidPathError
from dulwich.objects import ZERO_SHA, Blob, Commit, Tree
from dulwich.repo import Repo

from .. import DependencyMissing, TestCase


class PorcelainMergeTests(TestCase):
    """Tests for the porcelain merge functionality."""

    def test_merge_fast_forward(self):
        """Test fast-forward merge."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)

            # Create initial commit
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Initial content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Initial commit")

            # Create a branch
            porcelain.branch_create(tmpdir, "feature")
            porcelain.checkout(tmpdir, "feature")

            # Add a file on feature branch
            with open(os.path.join(tmpdir, "file2.txt"), "w") as f:
                f.write("Feature content\n")
            porcelain.add(tmpdir, paths=["file2.txt"])
            feature_commit = porcelain.commit(tmpdir, message=b"Add feature")

            # Go back to master
            porcelain.checkout(tmpdir, "master")

            # Merge feature branch (should fast-forward)
            merge_commit, conflicts = porcelain.merge(tmpdir, "feature")

            self.assertEqual(merge_commit, feature_commit)
            self.assertEqual(conflicts, [])

            # Check that file2.txt exists
            self.assertTrue(os.path.exists(os.path.join(tmpdir, "file2.txt")))

    def test_merge_already_up_to_date(self):
        """Test merge when already up to date."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)

            # Create initial commit
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Initial content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Initial commit")

            # Try to merge the same commit
            merge_commit, conflicts = porcelain.merge(tmpdir, "HEAD")

            self.assertIsNone(merge_commit)
            self.assertEqual(conflicts, [])

    def test_merge_no_ff(self):
        """Test merge with --no-ff flag."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)

            # Create initial commit
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Initial content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Initial commit")

            # Create a branch
            porcelain.branch_create(tmpdir, "feature")
            porcelain.checkout(tmpdir, "feature")

            # Add a file on feature branch
            with open(os.path.join(tmpdir, "file2.txt"), "w") as f:
                f.write("Feature content\n")
            porcelain.add(tmpdir, paths=["file2.txt"])
            feature_commit = porcelain.commit(tmpdir, message=b"Add feature")

            # Go back to master
            porcelain.checkout(tmpdir, "master")

            # Merge feature branch with no-ff
            merge_commit, conflicts = porcelain.merge(tmpdir, "feature", no_ff=True)

            # Should create a new merge commit
            self.assertIsNotNone(merge_commit)
            self.assertNotEqual(merge_commit, feature_commit)
            self.assertEqual(conflicts, [])

            # Check that it's a merge commit with two parents
            with Repo(tmpdir) as repo:
                commit = repo[merge_commit]
                self.assertEqual(len(commit.parents), 2)

    def test_merge_three_way(self):
        """Test three-way merge without conflicts."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)

            # Create initial commit
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Initial content\n")
            with open(os.path.join(tmpdir, "file2.txt"), "w") as f:
                f.write("Initial file2\n")
            porcelain.add(tmpdir, paths=["file1.txt", "file2.txt"])
            porcelain.commit(tmpdir, message=b"Initial commit")

            # Create a branch and modify file1
            porcelain.branch_create(tmpdir, "feature")
            porcelain.checkout(tmpdir, "feature")
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Feature content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Modify file1 in feature")

            # Go back to master and modify file2
            porcelain.checkout(tmpdir, "master")
            with open(os.path.join(tmpdir, "file2.txt"), "w") as f:
                f.write("Master file2\n")
            porcelain.add(tmpdir, paths=["file2.txt"])
            porcelain.commit(tmpdir, message=b"Modify file2 in master")

            # Merge feature branch
            merge_commit, conflicts = porcelain.merge(tmpdir, "feature")

            self.assertIsNotNone(merge_commit)
            self.assertEqual(conflicts, [])

            # Check both modifications are present
            with open(os.path.join(tmpdir, "file1.txt")) as f:
                self.assertEqual(f.read(), "Feature content\n")
            with open(os.path.join(tmpdir, "file2.txt")) as f:
                self.assertEqual(f.read(), "Master file2\n")

    def test_merge_with_conflicts(self):
        # Check if merge3 module is available
        if importlib.util.find_spec("merge3") is None:
            raise DependencyMissing("merge3")

        """Test merge with conflicts."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)

            # Create initial commit
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Initial content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Initial commit")

            # Create a branch and modify file1
            porcelain.branch_create(tmpdir, "feature")
            porcelain.checkout(tmpdir, "feature")
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Feature content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Modify file1 in feature")

            # Go back to master and modify file1 differently
            porcelain.checkout(tmpdir, "master")
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Master content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Modify file1 in master")

            # Merge feature branch - should have conflicts
            merge_commit, conflicts = porcelain.merge(tmpdir, "feature")

            self.assertIsNone(merge_commit)
            self.assertEqual(len(conflicts), 1)
            self.assertEqual(conflicts[0], b"file1.txt")

            # Check conflict markers in file
            with open(os.path.join(tmpdir, "file1.txt"), "rb") as f:
                content = f.read()
                self.assertIn(b"<<<<<<< HEAD", content)
                self.assertIn(b"=======", content)
                self.assertIn(b">>>>>>> feature", content)

            # Index carries stage 1/2/3 entries and MERGE_HEAD/MERGE_MSG are
            # written so `git commit` can finish the merge.
            from dulwich.index import ConflictedIndexEntry

            with Repo(tmpdir) as r:
                entry = r.open_index()[b"file1.txt"]
                self.assertIsInstance(entry, ConflictedIndexEntry)
                assert isinstance(entry, ConflictedIndexEntry)
                self.assertIsNotNone(entry.ancestor)
                self.assertIsNotNone(entry.this)
                self.assertIsNotNone(entry.other)
                self.assertTrue(
                    os.path.exists(os.path.join(r.controldir(), "MERGE_HEAD"))
                )
                self.assertTrue(
                    os.path.exists(os.path.join(r.controldir(), "MERGE_MSG"))
                )
                with open(os.path.join(r.controldir(), "MERGE_LABELS"), "rb") as f:
                    self.assertEqual(b"base\nHEAD\nfeature\n", f.read())

            # Committing the resolution clears MERGE_LABELS
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Resolved content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Merge feature")
            self.assertFalse(
                os.path.exists(os.path.join(tmpdir, ".git", "MERGE_LABELS"))
            )

    def test_merge_no_commit(self):
        """Test merge with no_commit flag."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)

            # Create initial commit
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Initial content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Initial commit")

            # Create a branch
            porcelain.branch_create(tmpdir, "feature")
            porcelain.checkout(tmpdir, "feature")

            # Add a file on feature branch
            with open(os.path.join(tmpdir, "file2.txt"), "w") as f:
                f.write("Feature content\n")
            porcelain.add(tmpdir, paths=["file2.txt"])
            porcelain.commit(tmpdir, message=b"Add feature")

            # Go back to master and add another file
            porcelain.checkout(tmpdir, "master")
            with open(os.path.join(tmpdir, "file3.txt"), "w") as f:
                f.write("Master content\n")
            porcelain.add(tmpdir, paths=["file3.txt"])
            master_commit = porcelain.commit(tmpdir, message=b"Add file3")

            # Merge feature branch with no_commit
            merge_commit, conflicts = porcelain.merge(tmpdir, "feature", no_commit=True)

            self.assertIsNone(merge_commit)
            self.assertEqual(conflicts, [])

            # Check that files are merged but no commit was created
            self.assertTrue(os.path.exists(os.path.join(tmpdir, "file2.txt")))
            self.assertTrue(os.path.exists(os.path.join(tmpdir, "file3.txt")))

            # HEAD should still point to master_commit
            with Repo(tmpdir) as repo:
                self.assertEqual(repo.refs[b"HEAD"], master_commit)

    def test_merge_no_head(self):
        """Test merge with no HEAD reference."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo without any commits
            porcelain.init(tmpdir)

            # Try to merge - should fail with no HEAD
            self.assertRaises(porcelain.Error, porcelain.merge, tmpdir, "nonexistent")

    def test_merge_invalid_commit(self):
        """Test merge with invalid commit reference."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)

            # Create initial commit
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Initial content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Initial commit")

            # Try to merge nonexistent commit
            self.assertRaises(porcelain.Error, porcelain.merge, tmpdir, "nonexistent")

    def test_octopus_merge_three_branches(self):
        """Test octopus merge with three branches."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)

            # Create initial commit with three files
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("File 1 content\n")
            with open(os.path.join(tmpdir, "file2.txt"), "w") as f:
                f.write("File 2 content\n")
            with open(os.path.join(tmpdir, "file3.txt"), "w") as f:
                f.write("File 3 content\n")
            porcelain.add(tmpdir, paths=["file1.txt", "file2.txt", "file3.txt"])
            porcelain.commit(tmpdir, message=b"Initial commit")

            # Create branch1 and modify file1
            porcelain.branch_create(tmpdir, "branch1")
            porcelain.checkout(tmpdir, "branch1")
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Branch1 modified file1\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Branch1 modifies file1")

            # Create branch2 and modify file2
            porcelain.checkout(tmpdir, "master")
            porcelain.branch_create(tmpdir, "branch2")
            porcelain.checkout(tmpdir, "branch2")
            with open(os.path.join(tmpdir, "file2.txt"), "w") as f:
                f.write("Branch2 modified file2\n")
            porcelain.add(tmpdir, paths=["file2.txt"])
            porcelain.commit(tmpdir, message=b"Branch2 modifies file2")

            # Create branch3 and modify file3
            porcelain.checkout(tmpdir, "master")
            porcelain.branch_create(tmpdir, "branch3")
            porcelain.checkout(tmpdir, "branch3")
            with open(os.path.join(tmpdir, "file3.txt"), "w") as f:
                f.write("Branch3 modified file3\n")
            porcelain.add(tmpdir, paths=["file3.txt"])
            porcelain.commit(tmpdir, message=b"Branch3 modifies file3")

            # Go back to master and octopus merge all three branches
            porcelain.checkout(tmpdir, "master")
            merge_commit, conflicts = porcelain.merge(
                tmpdir, ["branch1", "branch2", "branch3"]
            )

            # Should succeed with no conflicts
            self.assertIsNotNone(merge_commit)
            self.assertEqual(conflicts, [])

            # Check that the merge commit has 4 parents (master + 3 branches)
            with Repo(tmpdir) as repo:
                commit = repo[merge_commit]
                self.assertEqual(len(commit.parents), 4)

            # Check that all modifications are present
            with open(os.path.join(tmpdir, "file1.txt")) as f:
                self.assertEqual(f.read(), "Branch1 modified file1\n")
            with open(os.path.join(tmpdir, "file2.txt")) as f:
                self.assertEqual(f.read(), "Branch2 modified file2\n")
            with open(os.path.join(tmpdir, "file3.txt")) as f:
                self.assertEqual(f.read(), "Branch3 modified file3\n")

    def test_octopus_merge_with_conflicts(self):
        # Check if merge3 module is available
        if importlib.util.find_spec("merge3") is None:
            raise DependencyMissing("merge3")

        """Test that octopus merge refuses to proceed with conflicts."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)

            # Create initial commit
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Initial content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Initial commit")

            # Create branch1 and modify file1
            porcelain.branch_create(tmpdir, "branch1")
            porcelain.checkout(tmpdir, "branch1")
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Branch1 content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Branch1 modifies file1")

            # Create branch2 and modify file1 differently
            porcelain.checkout(tmpdir, "master")
            porcelain.branch_create(tmpdir, "branch2")
            porcelain.checkout(tmpdir, "branch2")
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Branch2 content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Branch2 modifies file1")

            # Go back to master and try octopus merge - should fail
            porcelain.checkout(tmpdir, "master")
            merge_commit, conflicts = porcelain.merge(tmpdir, ["branch1", "branch2"])

            # Should have conflicts and no merge commit
            self.assertIsNone(merge_commit)
            self.assertEqual(len(conflicts), 1)
            self.assertEqual(conflicts[0], b"file1.txt")

    def test_octopus_merge_no_commit_flag(self):
        """Test octopus merge with no_commit flag."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)

            # Create initial commit
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("File 1 content\n")
            with open(os.path.join(tmpdir, "file2.txt"), "w") as f:
                f.write("File 2 content\n")
            porcelain.add(tmpdir, paths=["file1.txt", "file2.txt"])
            master_commit = porcelain.commit(tmpdir, message=b"Initial commit")

            # Create branch1 and modify file1
            porcelain.branch_create(tmpdir, "branch1")
            porcelain.checkout(tmpdir, "branch1")
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Branch1 modified file1\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Branch1 modifies file1")

            # Create branch2 and modify file2
            porcelain.checkout(tmpdir, "master")
            porcelain.branch_create(tmpdir, "branch2")
            porcelain.checkout(tmpdir, "branch2")
            with open(os.path.join(tmpdir, "file2.txt"), "w") as f:
                f.write("Branch2 modified file2\n")
            porcelain.add(tmpdir, paths=["file2.txt"])
            porcelain.commit(tmpdir, message=b"Branch2 modifies file2")

            # Go back to master and octopus merge with no_commit
            porcelain.checkout(tmpdir, "master")
            merge_commit, conflicts = porcelain.merge(
                tmpdir, ["branch1", "branch2"], no_commit=True
            )

            # Should not create commit
            self.assertIsNone(merge_commit)
            self.assertEqual(conflicts, [])

            # Check that files are merged but no commit was created
            with open(os.path.join(tmpdir, "file1.txt")) as f:
                self.assertEqual(f.read(), "Branch1 modified file1\n")
            with open(os.path.join(tmpdir, "file2.txt")) as f:
                self.assertEqual(f.read(), "Branch2 modified file2\n")

            # HEAD should still point to master_commit
            with Repo(tmpdir) as repo:
                self.assertEqual(repo.refs[b"HEAD"], master_commit)

    def test_octopus_merge_single_branch(self):
        """Test that octopus merge with single branch falls back to regular merge."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)

            # Create initial commit
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Initial content\n")
            with open(os.path.join(tmpdir, "file2.txt"), "w") as f:
                f.write("Initial file2\n")
            porcelain.add(tmpdir, paths=["file1.txt", "file2.txt"])
            porcelain.commit(tmpdir, message=b"Initial commit")

            # Create branch and modify file1
            porcelain.branch_create(tmpdir, "branch1")
            porcelain.checkout(tmpdir, "branch1")
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Branch1 content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Branch1 changes")

            # Go back to master and modify file2 to prevent fast-forward
            porcelain.checkout(tmpdir, "master")
            with open(os.path.join(tmpdir, "file2.txt"), "w") as f:
                f.write("Master file2\n")
            porcelain.add(tmpdir, paths=["file2.txt"])
            porcelain.commit(tmpdir, message=b"Master changes")

            # Merge with list containing one branch
            merge_commit, conflicts = porcelain.merge(tmpdir, ["branch1"])

            # Should create a regular merge commit
            self.assertIsNotNone(merge_commit)
            self.assertEqual(conflicts, [])

            # Check the merge commit (should have 2 parents for regular merge)
            with Repo(tmpdir) as repo:
                commit = repo[merge_commit]
                self.assertEqual(len(commit.parents), 2)

    def _commit_tree(self, repo, tree, parents):
        repo.object_store.add_object(tree)
        commit = Commit()
        commit.tree = tree.id
        commit.parents = parents
        commit.author = commit.committer = b"Test <test@example.com>"
        commit.author_time = commit.commit_time = 1
        commit.author_timezone = commit.commit_timezone = 0
        commit.message = b"test"
        repo.object_store.add_object(commit)
        return commit.id

    def test_merge_fast_forward_applies_eol_attribute(self):
        """Fast-forward merge applies eol=crlf from .gitattributes."""
        with tempfile.TemporaryDirectory() as tmpdir:
            porcelain.init(tmpdir)

            with open(os.path.join(tmpdir, ".gitattributes"), "wb") as f:
                f.write(b"*.bat text eol=crlf\n")
            with open(os.path.join(tmpdir, "README"), "wb") as f:
                f.write(b"base\n")
            porcelain.add(tmpdir, paths=[".gitattributes", "README"])
            porcelain.commit(tmpdir, message=b"base")

            porcelain.branch_create(tmpdir, "feature")
            with open(os.path.join(tmpdir, "new.bat"), "wb") as f:
                f.write(b"echo new\n")
            porcelain.add(tmpdir, paths=["new.bat"])
            porcelain.commit(tmpdir, message=b"add new.bat")

            porcelain.checkout(tmpdir, "feature", force=True)
            self.assertFalse(os.path.exists(os.path.join(tmpdir, "new.bat")))

            _, conflicts = porcelain.merge(tmpdir, "master")
            self.assertEqual(conflicts, [])
            with open(os.path.join(tmpdir, "new.bat"), "rb") as f:
                self.assertEqual(f.read(), b"echo new\r\n")

    def test_merge_fast_forward_uses_incoming_attributes(self):
        """Fast-forward merge applies .gitattributes added by the merged commit."""
        with tempfile.TemporaryDirectory() as tmpdir:
            porcelain.init(tmpdir)

            with open(os.path.join(tmpdir, ".gitattributes"), "wb") as f:
                f.write(b"*.bat -text\n")
            porcelain.add(tmpdir, paths=[".gitattributes"])
            porcelain.commit(tmpdir, message=b"base")

            porcelain.branch_create(tmpdir, "feature")
            with open(os.path.join(tmpdir, ".gitattributes"), "wb") as f:
                f.write(b"*.bat text eol=crlf\n")
            with open(os.path.join(tmpdir, "new.bat"), "wb") as f:
                f.write(b"echo new\n")
            porcelain.add(tmpdir, paths=[".gitattributes", "new.bat"])
            porcelain.commit(tmpdir, message=b"add new.bat")

            porcelain.checkout(tmpdir, "feature", force=True)
            self.assertFalse(os.path.exists(os.path.join(tmpdir, "new.bat")))

            _, conflicts = porcelain.merge(tmpdir, "master")
            self.assertEqual(conflicts, [])
            with open(os.path.join(tmpdir, "new.bat"), "rb") as f:
                self.assertEqual(f.read(), b"echo new\r\n")

    def test_merge_three_way_applies_eol_attribute(self):
        """Three-way merge applies eol=crlf from .gitattributes."""
        if importlib.util.find_spec("merge3") is None:
            raise DependencyMissing("merge3")

        with tempfile.TemporaryDirectory() as tmpdir:
            porcelain.init(tmpdir)

            with open(os.path.join(tmpdir, ".gitattributes"), "wb") as f:
                f.write(b"*.bat text eol=crlf\n")
            with open(os.path.join(tmpdir, "README"), "wb") as f:
                f.write(b"base\n")
            porcelain.add(tmpdir, paths=[".gitattributes", "README"])
            porcelain.commit(tmpdir, message=b"base")

            porcelain.branch_create(tmpdir, "feature")
            with open(os.path.join(tmpdir, "new.bat"), "wb") as f:
                f.write(b"echo new\n")
            porcelain.add(tmpdir, paths=["new.bat"])
            porcelain.commit(tmpdir, message=b"add new.bat")

            porcelain.checkout(tmpdir, "feature", force=True)
            with open(os.path.join(tmpdir, "feature.txt"), "wb") as f:
                f.write(b"feature\n")
            porcelain.add(tmpdir, paths=["feature.txt"])
            porcelain.commit(tmpdir, message=b"feature change")

            _, conflicts = porcelain.merge(tmpdir, "master")
            self.assertEqual(conflicts, [])
            with open(os.path.join(tmpdir, "new.bat"), "rb") as f:
                self.assertEqual(f.read(), b"echo new\r\n")

    def test_merge_rejects_ntfs_dotgit_alias(self):
        """A fast-forward merge honors core.protectNTFS for the new tree."""
        with tempfile.TemporaryDirectory() as tmpdir:
            with Repo.init(tmpdir) as repo:
                repo.get_config().set((b"core",), b"protectNTFS", b"true")
                repo.get_config().write_to_path()

                blob = Blob.from_string(b"base\n")
                repo.object_store.add_object(blob)
                base_tree = Tree()
                base_tree.add(b"ok.txt", stat.S_IFREG | 0o644, blob.id)
                base = self._commit_tree(repo, base_tree, [])
                repo.refs[b"refs/heads/master"] = base
                repo.refs.set_symbolic_ref(b"HEAD", b"refs/heads/master")
                repo.get_worktree().reset_index(base_tree.id)

                payload = Blob.from_string(b"payload\n")
                repo.object_store.add_object(payload)
                attack_tree = Tree()
                attack_tree.add(b"ok.txt", stat.S_IFREG | 0o644, blob.id)
                # ``git~1`` is the NTFS 8.3 short-name alias for ``.git``.
                attack_tree.add(b"git~1", stat.S_IFREG | 0o755, payload.id)
                attack = self._commit_tree(repo, attack_tree, [base])

                # The alias aborts the merge checkout rather than being
                # silently skipped.
                self.assertRaises(InvalidPathError, porcelain.merge, repo, attack)
                # Check the directory listing rather than os.path.exists: on
                # Windows the latter resolves the ``git~1`` 8.3 short name onto
                # the real ``.git`` directory and would report a phantom hit.
                self.assertNotIn(
                    "git~1",
                    os.listdir(tmpdir),
                    "merge materialized an NTFS .git alias despite protectNTFS",
                )


class PorcelainMergeTreeTests(TestCase):
    """Tests for the porcelain merge_tree functionality."""

    def test_merge_tree_no_conflicts(self):
        """Test merge_tree with no conflicts."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)
            repo = Repo(tmpdir)
            self.addCleanup(repo.close)

            # Create base tree
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Base content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            base_commit = porcelain.commit(tmpdir, message=b"Base commit")

            # Create our branch
            porcelain.branch_create(tmpdir, "ours")
            porcelain.checkout(tmpdir, "ours")
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Our content\n")
            with open(os.path.join(tmpdir, "file2.txt"), "w") as f:
                f.write("Our new file\n")
            porcelain.add(tmpdir, paths=["file1.txt", "file2.txt"])
            our_commit = porcelain.commit(tmpdir, message=b"Our commit")

            # Create their branch
            porcelain.checkout(tmpdir, b"master")
            porcelain.branch_create(tmpdir, "theirs")
            porcelain.checkout(tmpdir, "theirs")
            with open(os.path.join(tmpdir, "file3.txt"), "w") as f:
                f.write("Their new file\n")
            porcelain.add(tmpdir, paths=["file3.txt"])
            their_commit = porcelain.commit(tmpdir, message=b"Their commit")

            # Perform merge_tree
            merged_tree_id, conflicts = porcelain.merge_tree(
                tmpdir, base_commit, our_commit, their_commit
            )

            # Should have no conflicts
            self.assertEqual(conflicts, [])

            # Check merged tree contains all files
            merged_tree = repo[merged_tree_id]
            self.assertIn(b"file1.txt", merged_tree)
            self.assertIn(b"file2.txt", merged_tree)
            self.assertIn(b"file3.txt", merged_tree)

    def test_merge_tree_with_conflicts(self):
        # Check if merge3 module is available
        if importlib.util.find_spec("merge3") is None:
            raise DependencyMissing("merge3")

        """Test merge_tree with conflicts."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)
            repo = Repo(tmpdir)
            self.addCleanup(repo.close)

            # Create base tree
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Base content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            base_commit = porcelain.commit(tmpdir, message=b"Base commit")

            # Create our branch with changes
            porcelain.branch_create(tmpdir, "ours")
            porcelain.checkout(tmpdir, "ours")
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Our content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            our_commit = porcelain.commit(tmpdir, message=b"Our commit")

            # Create their branch with conflicting changes
            porcelain.checkout(tmpdir, b"master")
            porcelain.branch_create(tmpdir, "theirs")
            porcelain.checkout(tmpdir, "theirs")
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Their content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            their_commit = porcelain.commit(tmpdir, message=b"Their commit")

            # Perform merge_tree
            merged_tree_id, conflicts = porcelain.merge_tree(
                tmpdir, base_commit, our_commit, their_commit
            )

            # Should have conflicts
            self.assertEqual(conflicts, [b"file1.txt"])

            # Check merged tree exists and contains conflict markers
            merged_tree = repo[merged_tree_id]
            self.assertIn(b"file1.txt", merged_tree)

            # Get the merged blob content
            _file_mode, file_sha = merged_tree[b"file1.txt"]
            merged_blob = repo[file_sha]
            content = merged_blob.data

            # Should contain conflict markers
            self.assertIn(b"<<<<<<< ours", content)
            self.assertIn(b"=======", content)
            self.assertIn(b">>>>>>> theirs", content)

    def test_merge_tree_no_base(self):
        """Test merge_tree without a base commit."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)
            repo = Repo(tmpdir)
            self.addCleanup(repo.close)

            # Create our tree
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Our content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            our_commit = porcelain.commit(tmpdir, message=b"Our commit")

            # Create their tree (independent)
            os.remove(os.path.join(tmpdir, "file1.txt"))
            with open(os.path.join(tmpdir, "file2.txt"), "w") as f:
                f.write("Their content\n")
            porcelain.add(tmpdir, paths=["file2.txt"])
            their_commit = porcelain.commit(tmpdir, message=b"Their commit")

            # Perform merge_tree without base
            merged_tree_id, conflicts = porcelain.merge_tree(
                tmpdir, None, our_commit, their_commit
            )

            # Should have no conflicts (different files)
            self.assertEqual(conflicts, [])

            # Check merged tree contains both files
            merged_tree = repo[merged_tree_id]
            self.assertIn(b"file1.txt", merged_tree)
            self.assertIn(b"file2.txt", merged_tree)

    def test_merge_tree_with_tree_objects(self):
        # Check if merge3 module is available
        if importlib.util.find_spec("merge3") is None:
            raise DependencyMissing("merge3")

        """Test merge_tree with tree objects instead of commits."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)
            repo = Repo(tmpdir)
            self.addCleanup(repo.close)

            # Create base tree
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Base content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            base_commit_id = porcelain.commit(tmpdir, message=b"Base commit")
            base_tree_id = repo[base_commit_id].tree

            # Create our tree
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Our content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            our_commit_id = porcelain.commit(tmpdir, message=b"Our commit")
            our_tree_id = repo[our_commit_id].tree

            # Create their tree
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Their content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            their_commit_id = porcelain.commit(tmpdir, message=b"Their commit")
            their_tree_id = repo[their_commit_id].tree

            # Perform merge_tree with tree SHAs
            _merged_tree_id, conflicts = porcelain.merge_tree(
                tmpdir,
                base_tree_id if base_tree_id else None,
                our_tree_id,
                their_tree_id,
            )

            # Should have conflicts
            self.assertEqual(conflicts, [b"file1.txt"])

    def test_merge_tree_invalid_object(self):
        """Test merge_tree with invalid object reference."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)

            # Create a commit
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            commit_id = porcelain.commit(tmpdir, message=b"Commit")

            # Try to merge with nonexistent object
            self.assertRaises(
                KeyError,
                porcelain.merge_tree,
                tmpdir,
                None,
                commit_id,
                ZERO_SHA,
            )


BASE_FILE = b"10\n20\n30\n40\n50\n60\n70\n80\n"
EDITED_FILE = b"10\n20\n30\n40\nT\n60\n70\n80\n"


def _write(path: str, content: bytes) -> None:
    """Write content to path, creating its directory."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(content)


class PorcelainMergeRenameTests(TestCase):
    """Merges through porcelain.merge follow renames, as git's do."""

    def _repo_with_base(self) -> str:
        """Return a repository whose single commit has dir/f.txt and dir/o.txt."""
        tmpdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmpdir)
        porcelain.init(tmpdir)
        _write(os.path.join(tmpdir, "dir", "f.txt"), BASE_FILE)
        _write(os.path.join(tmpdir, "dir", "o.txt"), BASE_FILE)
        porcelain.add(tmpdir, paths=["dir"])
        porcelain.commit(tmpdir, message=b"base")
        return tmpdir

    def _edit_on_branch(self, tmpdir: str, content: bytes) -> bytes:
        """Create branch `theirs`, set dir/f.txt to content, return its commit."""
        porcelain.branch_create(tmpdir, "theirs")
        porcelain.checkout(tmpdir, "theirs")
        _write(os.path.join(tmpdir, "dir", "f.txt"), content)
        porcelain.add(tmpdir, paths=["dir"])
        theirs = porcelain.commit(tmpdir, message=b"edit on theirs")
        porcelain.checkout(tmpdir, "master")
        return theirs

    def _rename_on_master(self, tmpdir: str) -> None:
        """Rename dir/f.txt to dir/g.txt on the current branch."""
        porcelain.mv(tmpdir, "dir/f.txt", "dir/g.txt")
        porcelain.commit(tmpdir, message=b"rename on master")

    def _set_config(self, tmpdir: str, section: bytes, name: bytes, value: str) -> None:
        with Repo(tmpdir) as r:
            config = r.get_config()
            config.set((section,), name, value)
            config.write_to_path()

    def _index_paths(self, tmpdir: str) -> list[bytes]:
        with Repo(tmpdir) as r:
            return sorted(path for path, _ in r.open_index().iteritems())

    def _worktree_paths(self, tmpdir: str) -> list[str]:
        paths = []
        for root, dirs, files in os.walk(os.path.join(tmpdir, "dir")):
            dirs.sort()
            for name in sorted(files):
                paths.append(os.path.relpath(os.path.join(root, name), tmpdir))
        return sorted(paths)

    def _read(self, tmpdir: str, path: str) -> bytes:
        with open(os.path.join(tmpdir, path), "rb") as f:
            return f.read()

    def test_merge_follows_rename(self):
        """A file renamed on one side and edited on the other merges once."""
        tmpdir = self._repo_with_base()
        theirs = self._edit_on_branch(tmpdir, EDITED_FILE)
        self._rename_on_master(tmpdir)

        commit, conflicts = porcelain.merge(tmpdir, theirs)

        self.assertEqual([], conflicts)
        self.assertIsNotNone(commit)
        self.assertEqual([b"dir/g.txt", b"dir/o.txt"], self._index_paths(tmpdir))
        self.assertEqual(["dir/g.txt", "dir/o.txt"], self._worktree_paths(tmpdir))
        self.assertEqual(EDITED_FILE, self._read(tmpdir, "dir/g.txt"))

    def test_merge_rename_delete_conflict_is_at_the_new_name(self):
        """A rename against a deletion conflicts at the name it moved to."""
        tmpdir = self._repo_with_base()
        porcelain.branch_create(tmpdir, "theirs")
        porcelain.checkout(tmpdir, "theirs")
        porcelain.rm(tmpdir, ["dir/f.txt"])
        theirs = porcelain.commit(tmpdir, message=b"delete")
        porcelain.checkout(tmpdir, "master")
        self._rename_on_master(tmpdir)

        commit, conflicts = porcelain.merge(tmpdir, theirs)

        self.assertIsNone(commit)
        self.assertEqual([b"dir/g.txt"], conflicts)
        self.assertEqual([b"dir/g.txt", b"dir/o.txt"], self._index_paths(tmpdir))
        # The content of the deleted file is still there to be resolved.
        self.assertEqual(BASE_FILE, self._read(tmpdir, "dir/g.txt"))
        from dulwich.index import ConflictedIndexEntry

        with Repo(tmpdir) as r:
            entry = r.open_index()[b"dir/g.txt"]
            self.assertIsInstance(entry, ConflictedIndexEntry)
            assert isinstance(entry, ConflictedIndexEntry)
            # Ancestor and the renamed side; the deleting side has no blob.
            self.assertIsNotNone(entry.ancestor)
            self.assertIsNotNone(entry.this)
            self.assertIsNone(entry.other)
            self.assertTrue(os.path.exists(os.path.join(r.controldir(), "MERGE_HEAD")))

    def test_merge_renames_disabled_by_merge_renames(self):
        """merge.renames=false turns rename following off, as in git."""
        tmpdir = self._repo_with_base()
        theirs = self._edit_on_branch(tmpdir, EDITED_FILE)
        self._rename_on_master(tmpdir)
        self._set_config(tmpdir, b"merge", b"renames", "false")

        commit, conflicts = porcelain.merge(tmpdir, theirs)

        self.assertIsNone(commit)
        self.assertEqual([b"dir/f.txt"], conflicts)
        self.assertEqual(
            [b"dir/f.txt", b"dir/g.txt", b"dir/o.txt"], self._index_paths(tmpdir)
        )

    def test_merge_diff_renames_disabled(self):
        """diff.renames=false is used when merge.renames says nothing."""
        tmpdir = self._repo_with_base()
        theirs = self._edit_on_branch(tmpdir, EDITED_FILE)
        self._rename_on_master(tmpdir)
        self._set_config(tmpdir, b"diff", b"renames", "no")

        commit, conflicts = porcelain.merge(tmpdir, theirs)

        self.assertIsNone(commit)
        self.assertEqual([b"dir/f.txt"], conflicts)

    def test_merge_renames_true_beats_diff_renames_false(self):
        """merge.renames=true wins over diff.renames=false, as in git."""
        tmpdir = self._repo_with_base()
        theirs = self._edit_on_branch(tmpdir, EDITED_FILE)
        self._rename_on_master(tmpdir)
        self._set_config(tmpdir, b"diff", b"renames", "false")
        self._set_config(tmpdir, b"merge", b"renames", "true")

        commit, conflicts = porcelain.merge(tmpdir, theirs)

        self.assertEqual([], conflicts)
        self.assertIsNotNone(commit)
        self.assertEqual([b"dir/g.txt", b"dir/o.txt"], self._index_paths(tmpdir))

    def test_merge_strategy_option_no_renames_beats_config(self):
        """-X no-renames overrides the configuration."""
        tmpdir = self._repo_with_base()
        theirs = self._edit_on_branch(tmpdir, EDITED_FILE)
        self._rename_on_master(tmpdir)
        self._set_config(tmpdir, b"merge", b"renames", "true")

        commit, conflicts = porcelain.merge(
            tmpdir, theirs, strategy_options=["no-renames"]
        )

        self.assertIsNone(commit)
        self.assertEqual([b"dir/f.txt"], conflicts)

    def test_merge_strategy_option_find_renames_beats_config(self):
        """-X find-renames turns renames on over merge.renames=false."""
        tmpdir = self._repo_with_base()
        theirs = self._edit_on_branch(tmpdir, EDITED_FILE)
        self._rename_on_master(tmpdir)
        self._set_config(tmpdir, b"merge", b"renames", "false")

        commit, conflicts = porcelain.merge(
            tmpdir, theirs, strategy_options=["find-renames"]
        )

        self.assertEqual([], conflicts)
        self.assertIsNotNone(commit)
        self.assertEqual([b"dir/g.txt", b"dir/o.txt"], self._index_paths(tmpdir))

    def test_merge_strategy_option_threshold(self):
        """-X find-renames=<n> lowers the similarity needed to follow a rename."""
        # Ours both moves and rewrites the file, keeping three of its eight
        # lines, so following it needs the content to be compared.  At git's
        # default of 50 percent this is not a rename; at 10 percent it is.
        moved = b"10\n20\n30\nXX\nYY\nZZ\nWW\nVV\n"
        edited = b"10\nT\n30\n40\n50\n60\n70\n80\n"

        tmpdir = self._repo_with_base()
        theirs = self._edit_on_branch(tmpdir, edited)
        self._rename_and_edit_on_master(tmpdir, moved)
        commit, conflicts = porcelain.merge(tmpdir, theirs)
        self.assertIsNone(commit)
        self.assertEqual([b"dir/f.txt"], conflicts)

        other = self._repo_with_base()
        theirs = self._edit_on_branch(other, edited)
        self._rename_and_edit_on_master(other, moved)
        commit, conflicts = porcelain.merge(
            other, theirs, strategy_options=["find-renames=10"]
        )
        self.assertEqual([], conflicts)
        self.assertIsNotNone(commit)
        self.assertEqual([b"dir/g.txt", b"dir/o.txt"], self._index_paths(other))
        self.assertEqual(
            b"10\nT\n30\nXX\nYY\nZZ\nWW\nVV\n", self._read(other, "dir/g.txt")
        )

    def test_merge_strategy_option_invalid_threshold(self):
        """A threshold that is not a percentage is refused."""
        tmpdir = self._repo_with_base()
        with self.assertRaises(ValueError):
            porcelain.merge(tmpdir, "master", strategy_options=["find-renames=0"])

    def test_merge_rename_limit_from_config(self):
        """merge.renameLimit bounds how much content is compared."""
        base_f = b"f1\nf2\nf3\nf4\nf5\nf6\nf7\nf8\n"
        base_h = b"h1\nh2\nh3\nh4\nh5\nh6\nh7\nh8\n"
        edited_f = b"f1\nT\nf3\nf4\nf5\nf6\nf7\nf8\n"
        edited_h = b"h1\nT\nh3\nh4\nh5\nh6\nh7\nh8\n"
        moved_f = b"f1\nf2\nf3\nf4\nf5\nf6\nf7\nX\n"
        moved_h = b"h1\nh2\nh3\nh4\nh5\nh6\nh7\nX\n"

        def scenario() -> tuple[str, bytes]:
            """Two files on master that are moved and edited, and two that
            theirs edits; returns the repository and theirs' commit."""
            tmpdir = self._repo_with_base()
            _write(os.path.join(tmpdir, "dir", "f.txt"), base_f)
            _write(os.path.join(tmpdir, "dir", "h.txt"), base_h)
            porcelain.add(tmpdir, paths=["dir"])
            porcelain.commit(tmpdir, message=b"two files")

            porcelain.branch_create(tmpdir, "theirs")
            porcelain.checkout(tmpdir, "theirs")
            _write(os.path.join(tmpdir, "dir", "f.txt"), edited_f)
            _write(os.path.join(tmpdir, "dir", "h.txt"), edited_h)
            porcelain.add(tmpdir, paths=["dir"])
            theirs = porcelain.commit(tmpdir, message=b"edits on theirs")
            porcelain.checkout(tmpdir, "master")

            porcelain.mv(tmpdir, "dir/f.txt", "dir/g.txt")
            porcelain.mv(tmpdir, "dir/h.txt", "dir/i.txt")
            _write(os.path.join(tmpdir, "dir", "g.txt"), moved_f)
            _write(os.path.join(tmpdir, "dir", "i.txt"), moved_h)
            porcelain.add(tmpdir, paths=["dir"])
            porcelain.commit(tmpdir, message=b"renames and edits on master")
            return tmpdir, theirs

        tmpdir, theirs = scenario()
        commit, conflicts = porcelain.merge(tmpdir, theirs)
        self.assertEqual([], conflicts)
        self.assertIsNotNone(commit)
        self.assertEqual(
            [b"dir/g.txt", b"dir/i.txt", b"dir/o.txt"], self._index_paths(tmpdir)
        )
        self.assertEqual(
            b"f1\nT\nf3\nf4\nf5\nf6\nf7\nX\n", self._read(tmpdir, "dir/g.txt")
        )
        self.assertEqual(
            b"h1\nT\nh3\nh4\nh5\nh6\nh7\nX\n", self._read(tmpdir, "dir/i.txt")
        )

        tmpdir, theirs = scenario()
        self._set_config(tmpdir, b"merge", b"renameLimit", "1")
        commit, conflicts = porcelain.merge(tmpdir, theirs)
        self.assertIsNone(commit)
        self.assertEqual([b"dir/f.txt", b"dir/h.txt"], sorted(conflicts))

    def test_octopus_merge_honours_the_rename_settings(self):
        """Merging several commits honours the rename settings too.

        Git's own octopus strategy gives up on this shape of merge instead of
        following the rename, so the expectation here is dulwich's own: the
        option has to reach the merge, whichever strategy runs it.
        """
        tmpdir = self._repo_with_base()
        porcelain.branch_create(tmpdir, "renames")
        porcelain.checkout(tmpdir, "renames")
        porcelain.mv(tmpdir, "dir/f.txt", "dir/g.txt")
        porcelain.commit(tmpdir, message=b"rename on a side branch")
        porcelain.checkout(tmpdir, "master")
        theirs = self._edit_on_branch(tmpdir, EDITED_FILE)

        commit, conflicts = porcelain.merge(tmpdir, ["renames", theirs])

        self.assertEqual([], conflicts)
        self.assertIsNotNone(commit)
        self.assertEqual([b"dir/g.txt", b"dir/o.txt"], self._index_paths(tmpdir))

        other = self._repo_with_base()
        porcelain.branch_create(other, "renames")
        porcelain.checkout(other, "renames")
        porcelain.mv(other, "dir/f.txt", "dir/g.txt")
        porcelain.commit(other, message=b"rename on a side branch")
        porcelain.checkout(other, "master")
        theirs = self._edit_on_branch(other, EDITED_FILE)

        commit, conflicts = porcelain.merge(
            other, ["renames", theirs], strategy_options=["no-renames"]
        )

        self.assertIsNone(commit)
        self.assertEqual([b"dir/f.txt"], conflicts)

    def _tree_files(self, tmpdir: str, tree_id) -> dict[bytes, bytes]:
        """Return every blob in a tree, keyed by its full path."""
        with Repo(tmpdir) as r:
            files = {}

            def walk(tree, prefix=b""):
                for name, _mode, sha in tree.iteritems():
                    obj = r.object_store[sha]
                    if isinstance(obj, Tree):
                        walk(obj, prefix + name + b"/")
                    else:
                        files[prefix + name] = obj.as_raw_string()

            walk(r.object_store[tree_id])
            return files

    def test_merge_tree_follows_rename(self):
        """porcelain.merge_tree follows renames, as the merge itself does."""
        tmpdir = self._repo_with_base()
        with Repo(tmpdir) as r:
            base = r.refs[b"refs/heads/master"]
        theirs = self._edit_on_branch(tmpdir, EDITED_FILE)
        self._rename_on_master(tmpdir)

        merged, conflicts = porcelain.merge_tree(tmpdir, base, b"master", theirs)

        self.assertEqual([], conflicts)
        self.assertEqual(
            {b"dir/g.txt": EDITED_FILE, b"dir/o.txt": BASE_FILE},
            self._tree_files(tmpdir, merged),
        )

    def test_merge_tree_renames_disabled(self):
        """merge.renames=false reaches porcelain.merge_tree too."""
        tmpdir = self._repo_with_base()
        with Repo(tmpdir) as r:
            base = r.refs[b"refs/heads/master"]
        theirs = self._edit_on_branch(tmpdir, EDITED_FILE)
        self._rename_on_master(tmpdir)
        self._set_config(tmpdir, b"merge", b"renames", "false")

        merged, conflicts = porcelain.merge_tree(tmpdir, base, b"master", theirs)

        self.assertEqual([b"dir/f.txt"], conflicts)
        # The rename is still applied, but the edit stays behind at the old
        # name, which is what an unaided merge does with it.
        self.assertEqual(
            {b"dir/g.txt": BASE_FILE, b"dir/o.txt": BASE_FILE},
            self._tree_files(tmpdir, merged),
        )

    def test_merge_tree_reads_the_whole_config_stack(self):
        """merge.renames outside the repository reaches porcelain.merge_tree.

        The merge itself reads the whole config stack; merge_tree used to look
        only at the repository's own config file.
        """
        tmpdir = self._repo_with_base()
        with Repo(tmpdir) as r:
            base = r.refs[b"refs/heads/master"]
        theirs = self._edit_on_branch(tmpdir, EDITED_FILE)
        self._rename_on_master(tmpdir)

        global_config = os.path.join(tmpdir, "globalconfig")
        _write(global_config, b"[merge]\n\trenames = false\n")
        self.overrideEnv("GIT_CONFIG_GLOBAL", global_config)

        merged, conflicts = porcelain.merge_tree(tmpdir, base, b"master", theirs)

        self.assertEqual([b"dir/f.txt"], conflicts)
        self.assertEqual(
            {b"dir/g.txt": BASE_FILE, b"dir/o.txt": BASE_FILE},
            self._tree_files(tmpdir, merged),
        )

    def _rename_and_edit_on_master(self, tmpdir: str, content: bytes) -> None:
        porcelain.mv(tmpdir, "dir/f.txt", "dir/g.txt")
        _write(os.path.join(tmpdir, "dir", "g.txt"), content)
        porcelain.add(tmpdir, paths=["dir"])
        porcelain.commit(tmpdir, message=b"rename and edit on master")

    def _rename_and_edit_two_on_master(self, tmpdir: str, content: bytes) -> None:
        porcelain.mv(tmpdir, "dir/f.txt", "dir/g.txt")
        porcelain.mv(tmpdir, "dir/h.txt", "dir/i.txt")
        _write(os.path.join(tmpdir, "dir", "g.txt"), content)
        _write(os.path.join(tmpdir, "dir", "i.txt"), content)
        porcelain.add(tmpdir, paths=["dir"])
        porcelain.commit(tmpdir, message=b"renames and edits on master")


if __name__ == "__main__":
    unittest.main()
