# test_porcelain_cherry_pick.py -- Tests for porcelain cherry-pick functionality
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

"""Tests for porcelain cherry-pick functionality."""

import importlib.util
import os
import tempfile

from dulwich import porcelain
from dulwich.repo import Repo

from .. import DependencyMissing, TestCase


class PorcelainCherryPickTests(TestCase):
    """Tests for the porcelain cherry-pick functionality."""

    def test_cherry_pick_simple(self):
        """Test simple cherry-pick."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)

            # Create initial commit
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Initial content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Initial commit")

            # Create a branch and switch to it
            porcelain.branch_create(tmpdir, "feature")
            porcelain.checkout(tmpdir, "feature")

            # Add a file on feature branch
            with open(os.path.join(tmpdir, "file2.txt"), "w") as f:
                f.write("Feature content\n")
            porcelain.add(tmpdir, paths=["file2.txt"])
            feature_commit = porcelain.commit(tmpdir, message=b"Add feature file")

            # Go back to master
            porcelain.checkout(tmpdir, "master")

            # Cherry-pick the feature commit
            new_commit = porcelain.cherry_pick(tmpdir, feature_commit)

            self.assertIsNotNone(new_commit)
            self.assertTrue(os.path.exists(os.path.join(tmpdir, "file2.txt")))

            # Check the content
            with open(os.path.join(tmpdir, "file2.txt")) as f:
                self.assertEqual(f.read(), "Feature content\n")

    def test_cherry_pick_no_commit(self):
        """Test cherry-pick with --no-commit."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)

            # Create initial commit
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Initial content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Initial commit")

            # Create a branch and switch to it
            porcelain.branch_create(tmpdir, "feature")
            porcelain.checkout(tmpdir, "feature")

            # Add a file on feature branch
            with open(os.path.join(tmpdir, "file2.txt"), "w") as f:
                f.write("Feature content\n")
            porcelain.add(tmpdir, paths=["file2.txt"])
            feature_commit = porcelain.commit(tmpdir, message=b"Add feature file")

            # Go back to master
            porcelain.checkout(tmpdir, "master")

            # Cherry-pick with no-commit
            result = porcelain.cherry_pick(tmpdir, feature_commit, no_commit=True)

            self.assertIsNone(result)
            self.assertTrue(os.path.exists(os.path.join(tmpdir, "file2.txt")))

            # Check that the change is staged but not committed
            status = porcelain.status(tmpdir)
            # The file should be in staged changes
            self.assertTrue(
                any(b"file2.txt" in changes for changes in status.staged.values())
            )

    def test_cherry_pick_conflict(self):
        """Test cherry-pick with conflicts."""

        # Check if merge3 module is available
        if importlib.util.find_spec("merge3") is None:
            raise DependencyMissing("merge3")

        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)

            # Create initial commit with a file
            with open(os.path.join(tmpdir, "file1.txt"), "wb") as f:
                f.write(b"Initial content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Initial commit")

            # Create a branch and modify the file
            porcelain.branch_create(tmpdir, "feature")
            porcelain.checkout(tmpdir, "feature")

            with open(os.path.join(tmpdir, "file1.txt"), "wb") as f:
                f.write(b"Feature modification\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            feature_commit = porcelain.commit(tmpdir, message=b"Modify file on feature")

            # Go back to master and make a different modification
            porcelain.checkout(tmpdir, "master")
            with open(os.path.join(tmpdir, "file1.txt"), "wb") as f:
                f.write(b"Master modification\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Modify file on master")

            # Try to cherry-pick - should raise error due to conflicts
            with self.assertRaises(porcelain.Error) as cm:
                porcelain.cherry_pick(tmpdir, feature_commit)

            self.assertIn("Conflicts in:", str(cm.exception))
            self.assertIn("file1.txt", str(cm.exception))
            short = feature_commit[:7]
            theirs_label = short + b" (Modify file on feature)"
            with open(os.path.join(tmpdir, "file1.txt"), "rb") as f:
                self.assertEqual(
                    b"<<<<<<< HEAD\n"
                    b"Master modification\n"
                    b"=======\n"
                    b"Feature modification\n"
                    b">>>>>>> " + theirs_label + b"\n",
                    f.read(),
                )
            with open(os.path.join(tmpdir, ".git", "MERGE_LABELS"), "rb") as f:
                self.assertEqual(
                    b"parent of " + theirs_label + b"\nHEAD\n" + theirs_label + b"\n",
                    f.read(),
                )

    def test_cherry_pick_follows_rename(self):
        """Cherry-picking onto a branch that renamed the file merges there."""
        if importlib.util.find_spec("merge3") is None:
            raise DependencyMissing("merge3")

        with tempfile.TemporaryDirectory() as tmpdir:
            porcelain.init(tmpdir)
            os.makedirs(os.path.join(tmpdir, "dir"))
            with open(os.path.join(tmpdir, "dir", "f.txt"), "wb") as f:
                f.write(b"10\n20\n30\n40\n")
            with open(os.path.join(tmpdir, "dir", "o.txt"), "wb") as f:
                f.write(b"keep\n")
            porcelain.add(tmpdir, paths=["dir"])
            porcelain.commit(tmpdir, message=b"base")

            # The commit to pick edits dir/f.txt.
            porcelain.branch_create(tmpdir, "feature")
            porcelain.checkout(tmpdir, "feature")
            with open(os.path.join(tmpdir, "dir", "f.txt"), "wb") as f:
                f.write(b"10\nT\n30\n40\n")
            porcelain.add(tmpdir, paths=["dir"])
            picked = porcelain.commit(tmpdir, message=b"edit f")

            # Meanwhile master renames the file and changes something else.
            porcelain.checkout(tmpdir, "master")
            porcelain.mv(tmpdir, "dir/f.txt", "dir/g.txt")
            with open(os.path.join(tmpdir, "dir", "o.txt"), "wb") as f:
                f.write(b"keep\nand more\n")
            porcelain.add(tmpdir, paths=["dir"])
            porcelain.commit(tmpdir, message=b"rename f to g")

            porcelain.cherry_pick(tmpdir, picked)

            index = Repo(tmpdir).open_index()
            self.assertEqual(
                [b"dir/g.txt", b"dir/o.txt"],
                sorted(path for path, _ in index.iteritems()),
            )
            with open(os.path.join(tmpdir, "dir", "g.txt"), "rb") as f:
                self.assertEqual(b"10\nT\n30\n40\n", f.read())
            with open(os.path.join(tmpdir, "dir", "o.txt"), "rb") as f:
                self.assertEqual(b"keep\nand more\n", f.read())

    def test_cherry_pick_conflict_records_index_stages(self):
        """A conflicting cherry-pick leaves all three sides in the index."""
        if importlib.util.find_spec("merge3") is None:
            raise DependencyMissing("merge3")

        with tempfile.TemporaryDirectory() as tmpdir:
            porcelain.init(tmpdir)
            with open(os.path.join(tmpdir, "file1.txt"), "wb") as f:
                f.write(b"Initial content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Initial commit")

            porcelain.branch_create(tmpdir, "feature")
            porcelain.checkout(tmpdir, "feature")
            with open(os.path.join(tmpdir, "file1.txt"), "wb") as f:
                f.write(b"Feature modification\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            feature_commit = porcelain.commit(tmpdir, message=b"Modify file on feature")

            porcelain.checkout(tmpdir, "master")
            with open(os.path.join(tmpdir, "file1.txt"), "wb") as f:
                f.write(b"Master modification\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Modify file on master")

            with self.assertRaises(porcelain.Error):
                porcelain.cherry_pick(tmpdir, feature_commit)

            from dulwich.index import ConflictedIndexEntry

            entry = Repo(tmpdir).open_index()[b"file1.txt"]
            self.assertIsInstance(entry, ConflictedIndexEntry)
            assert isinstance(entry, ConflictedIndexEntry)
            self.assertIsNotNone(entry.ancestor)
            self.assertIsNotNone(entry.this)
            self.assertIsNotNone(entry.other)
            # CHERRY_PICK_HEAD is written, MERGE_HEAD is not: this is not a merge.
            self.assertTrue(
                os.path.exists(os.path.join(tmpdir, ".git", "CHERRY_PICK_HEAD"))
            )
            self.assertFalse(
                os.path.exists(os.path.join(tmpdir, ".git", "MERGE_HEAD"))
            )

    def test_cherry_pick_root_commit(self):
        """Test cherry-pick of root commit (should fail)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)

            # Create initial commit
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Initial content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            root_commit = porcelain.commit(tmpdir, message=b"Root commit")

            # Create another branch with a different initial commit
            porcelain.branch_create(tmpdir, "other")
            porcelain.checkout(tmpdir, "other")

            # Try to cherry-pick root commit - should fail
            with self.assertRaises(porcelain.Error) as cm:
                porcelain.cherry_pick(tmpdir, root_commit)

            self.assertIn("Cannot cherry-pick root commit", str(cm.exception))

    def test_cherry_pick_abort(self):
        """Test aborting a cherry-pick."""

        # Check if merge3 module is available
        if importlib.util.find_spec("merge3") is None:
            raise DependencyMissing("merge3")

        with tempfile.TemporaryDirectory() as tmpdir:
            # Initialize repo
            porcelain.init(tmpdir)

            # Create initial commit
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Initial content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Initial commit")

            # Create branch and make conflicting changes
            porcelain.branch_create(tmpdir, "feature")
            porcelain.checkout(tmpdir, "feature")

            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Feature content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            feature_commit = porcelain.commit(tmpdir, message=b"Feature change")

            # Go back to master and make different change
            porcelain.checkout(tmpdir, "master")
            with open(os.path.join(tmpdir, "file1.txt"), "w") as f:
                f.write("Master content\n")
            porcelain.add(tmpdir, paths=["file1.txt"])
            porcelain.commit(tmpdir, message=b"Master change")

            # Try to cherry-pick - will conflict
            try:
                porcelain.cherry_pick(tmpdir, feature_commit)
            except porcelain.Error:
                pass  # Expected

            self.assertTrue(
                os.path.exists(os.path.join(tmpdir, ".git", "MERGE_LABELS"))
            )

            # Abort the cherry-pick
            result = porcelain.cherry_pick(tmpdir, None, abort=True)
            self.assertIsNone(result)
            self.assertFalse(
                os.path.exists(os.path.join(tmpdir, ".git", "MERGE_LABELS"))
            )

            # Check that we're back to the master state
            with open(os.path.join(tmpdir, "file1.txt")) as f:
                self.assertEqual(f.read(), "Master content\n")
