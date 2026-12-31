# test_merge.py -- Tests for merge functionality
# Copyright (C) 2025 Jelmer Vernooij <jelmer@jelmer.uk>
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

"""Tests for merge functionality."""

import importlib.util
import stat
import time
import unittest

from dulwich.config import ConfigDict
from dulwich.merge import (
    DEFAULT_RENAME_THRESHOLD,
    MergeConflict,
    Merger,
    RenameOptions,
    RenameOverrides,
    merge_blobs,
    octopus_merge,
    parse_strategy_options,
    recursive_merge,
    rename_options,
    three_way_merge,
    write_merge_labels,
)
from dulwich.objects import Blob, Commit, Tree
from dulwich.repo import MemoryRepo
from dulwich.tests.utils import make_commit

from . import DependencyMissing


class MergeTests(unittest.TestCase):
    """Tests for merge functionality."""

    def setUp(self):
        self.repo = MemoryRepo()
        self.addCleanup(self.repo.close)
        # Check if merge3 module is available
        if importlib.util.find_spec("merge3") is None:
            raise DependencyMissing("merge3")
        self.merger = Merger(self.repo.object_store)

    def test_merge3_to_bytes_unknown_group(self):
        from dulwich.merge import _merge3_to_bytes

        class FakeMerge3:
            def merge_groups(self):
                return [("unchanged", [b"a\n"]), ("bogus", [b"b\n"])]

        with self.assertRaises(ValueError) as cm:
            _merge3_to_bytes(FakeMerge3())
        self.assertEqual("Unexpected merge3 group type 'bogus'", str(cm.exception))

    def test_merge_blobs_no_conflict(self):
        """Test merging blobs without conflicts."""
        # Create base blob
        base_blob = Blob.from_string(b"line1\nline2\nline3\n")

        # Create modified versions - currently our algorithm treats changes to different line groups as conflicts
        # This is a simple implementation - Git's merge is more sophisticated
        ours_blob = Blob.from_string(b"line1\nmodified line2\nline3\n")
        theirs_blob = Blob.from_string(b"line1\nline2\nmodified line3\n")

        # Add blobs to object store
        self.repo.object_store.add_object(base_blob)
        self.repo.object_store.add_object(ours_blob)
        self.repo.object_store.add_object(theirs_blob)

        # Merge - this will result in a conflict with our simple algorithm
        result, has_conflicts = self.merger.merge_blobs(
            base_blob, ours_blob, theirs_blob
        )

        # For now, expect conflicts since both sides changed (even different lines)
        self.assertTrue(has_conflicts)
        self.assertIn(b"<<<<<<< ours", result)
        self.assertIn(b">>>>>>> theirs", result)

    def test_merge_blobs_clean_merge(self):
        """Test merging blobs with a clean merge (one side unchanged)."""
        # Create base blob
        base_blob = Blob.from_string(b"line1\nline2\nline3\n")

        # Only ours modifies
        ours_blob = Blob.from_string(b"line1\nmodified line2\nline3\n")
        theirs_blob = base_blob  # unchanged

        # Add blobs to object store
        self.repo.object_store.add_object(base_blob)
        self.repo.object_store.add_object(ours_blob)

        # Merge
        result, has_conflicts = self.merger.merge_blobs(
            base_blob, ours_blob, theirs_blob
        )

        self.assertFalse(has_conflicts)
        self.assertEqual(result, b"line1\nmodified line2\nline3\n")

    def test_merge_blobs_with_conflict(self):
        """Test merging blobs with conflicts."""
        # Create base blob
        base_blob = Blob.from_string(b"line1\nline2\nline3\n")

        # Create conflicting modifications
        ours_blob = Blob.from_string(b"line1\nours line2\nline3\n")
        theirs_blob = Blob.from_string(b"line1\ntheirs line2\nline3\n")

        # Add blobs to object store
        self.repo.object_store.add_object(base_blob)
        self.repo.object_store.add_object(ours_blob)
        self.repo.object_store.add_object(theirs_blob)

        # Merge
        result, has_conflicts = self.merger.merge_blobs(
            base_blob, ours_blob, theirs_blob
        )

        self.assertTrue(has_conflicts)
        self.assertIn(b"<<<<<<< ours", result)
        self.assertIn(b"=======", result)
        self.assertIn(b">>>>>>> theirs", result)

    def test_merge_blobs_identical(self):
        """Test merging identical blobs."""
        blob = Blob.from_string(b"same content\n")
        self.repo.object_store.add_object(blob)

        result, has_conflicts = self.merger.merge_blobs(blob, blob, blob)

        self.assertFalse(has_conflicts)
        self.assertEqual(result, b"same content\n")

    def test_merge_blobs_one_side_unchanged(self):
        """Test merging when one side is unchanged."""
        base_blob = Blob.from_string(b"original\n")
        modified_blob = Blob.from_string(b"modified\n")

        self.repo.object_store.add_object(base_blob)
        self.repo.object_store.add_object(modified_blob)

        # Test ours unchanged, theirs modified
        result, has_conflicts = self.merger.merge_blobs(
            base_blob, base_blob, modified_blob
        )
        self.assertFalse(has_conflicts)
        self.assertEqual(result, b"modified\n")

        # Test theirs unchanged, ours modified
        result, has_conflicts = self.merger.merge_blobs(
            base_blob, modified_blob, base_blob
        )
        self.assertFalse(has_conflicts)
        self.assertEqual(result, b"modified\n")

    def test_merge_blobs_deletion_no_conflict(self):
        """Test merging with deletion where no conflict occurs."""
        base_blob = Blob.from_string(b"content\n")
        self.repo.object_store.add_object(base_blob)

        # Both delete
        result, has_conflicts = self.merger.merge_blobs(base_blob, None, None)
        self.assertFalse(has_conflicts)
        self.assertEqual(result, b"")

        # One deletes, other unchanged
        result, has_conflicts = self.merger.merge_blobs(base_blob, None, base_blob)
        self.assertFalse(has_conflicts)
        self.assertEqual(result, b"")

    def test_merge_blobs_deletion_with_conflict(self):
        """Test merging with deletion that causes conflict."""
        base_blob = Blob.from_string(b"content\n")
        modified_blob = Blob.from_string(b"modified content\n")

        self.repo.object_store.add_object(base_blob)
        self.repo.object_store.add_object(modified_blob)

        # We delete, they modify
        _result, has_conflicts = self.merger.merge_blobs(base_blob, None, modified_blob)
        self.assertTrue(has_conflicts)

    def test_merge_blobs_no_base(self):
        """Test merging blobs with no common ancestor."""
        blob1 = Blob.from_string(b"content1\n")
        blob2 = Blob.from_string(b"content2\n")

        self.repo.object_store.add_object(blob1)
        self.repo.object_store.add_object(blob2)

        # Different content added in both - conflict
        result, has_conflicts = self.merger.merge_blobs(None, blob1, blob2)
        self.assertTrue(has_conflicts)

        # Same content added in both - no conflict
        result, has_conflicts = self.merger.merge_blobs(None, blob1, blob1)
        self.assertFalse(has_conflicts)
        self.assertEqual(result, b"content1\n")

    def test_merge_trees_simple(self):
        """Test simple tree merge."""
        # Create base tree
        base_tree = Tree()
        blob1 = Blob.from_string(b"file1 content\n")
        blob2 = Blob.from_string(b"file2 content\n")
        self.repo.object_store.add_object(blob1)
        self.repo.object_store.add_object(blob2)
        base_tree.add(b"file1.txt", 0o100644, blob1.id)
        base_tree.add(b"file2.txt", 0o100644, blob2.id)
        self.repo.object_store.add_object(base_tree)

        # Create ours tree (modify file1)
        ours_tree = Tree()
        ours_blob1 = Blob.from_string(b"file1 modified by ours\n")
        self.repo.object_store.add_object(ours_blob1)
        ours_tree.add(b"file1.txt", 0o100644, ours_blob1.id)
        ours_tree.add(b"file2.txt", 0o100644, blob2.id)
        self.repo.object_store.add_object(ours_tree)

        # Create theirs tree (modify file2)
        theirs_tree = Tree()
        theirs_blob2 = Blob.from_string(b"file2 modified by theirs\n")
        self.repo.object_store.add_object(theirs_blob2)
        theirs_tree.add(b"file1.txt", 0o100644, blob1.id)
        theirs_tree.add(b"file2.txt", 0o100644, theirs_blob2.id)
        self.repo.object_store.add_object(theirs_tree)

        # Merge
        merged_tree, conflicts = self.merger.merge_trees(
            base_tree, ours_tree, theirs_tree
        )

        self.assertEqual(len(conflicts), 0)
        self.assertIn(b"file1.txt", [item.path for item in merged_tree.items()])
        self.assertIn(b"file2.txt", [item.path for item in merged_tree.items()])

    def test_merge_trees_with_conflict(self):
        """Test tree merge with conflicting changes."""
        # Create base tree
        base_tree = Tree()
        blob1 = Blob.from_string(b"original content\n")
        self.repo.object_store.add_object(blob1)
        base_tree.add(b"conflict.txt", 0o100644, blob1.id)
        self.repo.object_store.add_object(base_tree)

        # Create ours tree
        ours_tree = Tree()
        ours_blob = Blob.from_string(b"ours content\n")
        self.repo.object_store.add_object(ours_blob)
        ours_tree.add(b"conflict.txt", 0o100644, ours_blob.id)
        self.repo.object_store.add_object(ours_tree)

        # Create theirs tree
        theirs_tree = Tree()
        theirs_blob = Blob.from_string(b"theirs content\n")
        self.repo.object_store.add_object(theirs_blob)
        theirs_tree.add(b"conflict.txt", 0o100644, theirs_blob.id)
        self.repo.object_store.add_object(theirs_tree)

        # Merge
        _merged_tree, conflicts = self.merger.merge_trees(
            base_tree, ours_tree, theirs_tree
        )

        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0], b"conflict.txt")

    def _add_tree(self, entries):
        tree = Tree()
        for name, mode, sha in entries:
            tree.add(name, mode, sha)
        self.repo.object_store.add_object(tree)
        return tree

    def test_merge_trees_subtree_disjoint_edits(self):
        """Different files edited on each side inside a shared directory
        should merge cleanly, matching git's behavior."""
        base_a = Blob.from_string(b"a base\n")
        base_b = Blob.from_string(b"b base\n")
        ours_a = base_a
        ours_b = Blob.from_string(b"b changed on ours\n")
        theirs_a = Blob.from_string(b"a changed on theirs\n")
        theirs_b = base_b
        for blob in (base_a, base_b, ours_b, theirs_a):
            self.repo.object_store.add_object(blob)

        base_sub = self._add_tree(
            [(b"a.txt", 0o100644, base_a.id), (b"b.txt", 0o100644, base_b.id)]
        )
        ours_sub = self._add_tree(
            [(b"a.txt", 0o100644, ours_a.id), (b"b.txt", 0o100644, ours_b.id)]
        )
        theirs_sub = self._add_tree(
            [(b"a.txt", 0o100644, theirs_a.id), (b"b.txt", 0o100644, theirs_b.id)]
        )
        base_tree = self._add_tree([(b"shared", 0o040000, base_sub.id)])
        ours_tree = self._add_tree([(b"shared", 0o040000, ours_sub.id)])
        theirs_tree = self._add_tree([(b"shared", 0o040000, theirs_sub.id)])

        merged_tree, conflicts = self.merger.merge_trees(
            base_tree, ours_tree, theirs_tree
        )
        self.assertEqual(conflicts, [])
        # Verify the merged subtree contains the expected leaf content.
        merged_shared_mode, merged_shared_sha = merged_tree[b"shared"]
        self.assertEqual(merged_shared_mode, 0o040000)
        merged_sub = self.repo.object_store[merged_shared_sha]
        assert isinstance(merged_sub, Tree)
        self.assertEqual(merged_sub[b"a.txt"], (0o100644, theirs_a.id))
        self.assertEqual(merged_sub[b"b.txt"], (0o100644, ours_b.id))

    def test_merge_trees_subtree_conflicting_edits(self):
        """Both sides editing the same file inside a shared directory should
        report the leaf path (not the directory) as the conflict."""
        base_blob = Blob.from_string(b"base\n")
        ours_blob = Blob.from_string(b"ours\n")
        theirs_blob = Blob.from_string(b"theirs\n")
        for blob in (base_blob, ours_blob, theirs_blob):
            self.repo.object_store.add_object(blob)

        base_sub = self._add_tree([(b"file.txt", 0o100644, base_blob.id)])
        ours_sub = self._add_tree([(b"file.txt", 0o100644, ours_blob.id)])
        theirs_sub = self._add_tree([(b"file.txt", 0o100644, theirs_blob.id)])
        base_tree = self._add_tree([(b"shared", 0o040000, base_sub.id)])
        ours_tree = self._add_tree([(b"shared", 0o040000, ours_sub.id)])
        theirs_tree = self._add_tree([(b"shared", 0o040000, theirs_sub.id)])

        _merged_tree, conflicts = self.merger.merge_trees(
            base_tree, ours_tree, theirs_tree
        )
        self.assertEqual(conflicts, [b"shared/file.txt"])

    def test_merge_trees_nested_subtree_disjoint_edits(self):
        """Recursion should reach files nested more than one level deep."""
        base_a = Blob.from_string(b"a base\n")
        base_b = Blob.from_string(b"b base\n")
        ours_b = Blob.from_string(b"b changed on ours\n")
        theirs_a = Blob.from_string(b"a changed on theirs\n")
        for blob in (base_a, base_b, ours_b, theirs_a):
            self.repo.object_store.add_object(blob)

        def make(a_sha, b_sha):
            inner = self._add_tree(
                [(b"a.txt", 0o100644, a_sha), (b"b.txt", 0o100644, b_sha)]
            )
            outer = self._add_tree([(b"inner", 0o040000, inner.id)])
            return self._add_tree([(b"outer", 0o040000, outer.id)])

        base_tree = make(base_a.id, base_b.id)
        ours_tree = make(base_a.id, ours_b.id)
        theirs_tree = make(theirs_a.id, base_b.id)

        _merged_tree, conflicts = self.merger.merge_trees(
            base_tree, ours_tree, theirs_tree
        )
        self.assertEqual(conflicts, [])

    def test_merge_trees_both_sides_add_subtree_disjoint(self):
        """Adding a new directory on both sides with disjoint files should
        merge into a single directory."""
        ours_blob = Blob.from_string(b"ours only\n")
        theirs_blob = Blob.from_string(b"theirs only\n")
        for blob in (ours_blob, theirs_blob):
            self.repo.object_store.add_object(blob)

        ours_sub = self._add_tree([(b"o.txt", 0o100644, ours_blob.id)])
        theirs_sub = self._add_tree([(b"t.txt", 0o100644, theirs_blob.id)])
        base_tree = self._add_tree([])
        ours_tree = self._add_tree([(b"newdir", 0o040000, ours_sub.id)])
        theirs_tree = self._add_tree([(b"newdir", 0o040000, theirs_sub.id)])

        merged_tree, conflicts = self.merger.merge_trees(
            base_tree, ours_tree, theirs_tree
        )
        self.assertEqual(conflicts, [])
        merged_mode, merged_sha = merged_tree[b"newdir"]
        self.assertEqual(merged_mode, 0o040000)
        merged_sub = self.repo.object_store[merged_sha]
        assert isinstance(merged_sub, Tree)
        self.assertEqual(
            sorted(item.path for item in merged_sub.items()),
            [b"o.txt", b"t.txt"],
        )

    def test_merge_trees_both_sides_add_subtree_with_conflict(self):
        """Both sides adding the same directory with conflicting content for
        the same file should report the leaf as the conflict, with no common
        ancestor for the recursion."""
        ours_blob = Blob.from_string(b"ours\n")
        theirs_blob = Blob.from_string(b"theirs\n")
        for blob in (ours_blob, theirs_blob):
            self.repo.object_store.add_object(blob)

        ours_sub = self._add_tree([(b"file.txt", 0o100644, ours_blob.id)])
        theirs_sub = self._add_tree([(b"file.txt", 0o100644, theirs_blob.id)])
        base_tree = self._add_tree([])
        ours_tree = self._add_tree([(b"newdir", 0o040000, ours_sub.id)])
        theirs_tree = self._add_tree([(b"newdir", 0o040000, theirs_sub.id)])

        _merged_tree, conflicts = self.merger.merge_trees(
            base_tree, ours_tree, theirs_tree
        )
        self.assertEqual(conflicts, [b"newdir/file.txt"])

    def test_merge_trees_subtree_deletion_inside(self):
        """A file deleted on one side inside a shared subtree, while the other
        side leaves it alone, should be dropped from the merged subtree."""
        keep_blob = Blob.from_string(b"keep me\n")
        drop_blob = Blob.from_string(b"drop me\n")
        for blob in (keep_blob, drop_blob):
            self.repo.object_store.add_object(blob)

        base_sub = self._add_tree(
            [
                (b"keep.txt", 0o100644, keep_blob.id),
                (b"drop.txt", 0o100644, drop_blob.id),
            ]
        )
        ours_sub = self._add_tree([(b"keep.txt", 0o100644, keep_blob.id)])
        theirs_sub = base_sub
        base_tree = self._add_tree([(b"shared", 0o040000, base_sub.id)])
        ours_tree = self._add_tree([(b"shared", 0o040000, ours_sub.id)])
        theirs_tree = self._add_tree([(b"shared", 0o040000, theirs_sub.id)])

        merged_tree, conflicts = self.merger.merge_trees(
            base_tree, ours_tree, theirs_tree
        )
        self.assertEqual(conflicts, [])
        _, merged_shared_sha = merged_tree[b"shared"]
        merged_sub = self.repo.object_store[merged_shared_sha]
        assert isinstance(merged_sub, Tree)
        self.assertEqual(
            [item.path for item in merged_sub.items()],
            [b"keep.txt"],
        )

    def test_merge_trees_base_file_both_replace_with_subtree(self):
        """When base is a file at a given name but both sides replace it with
        a directory, the recursion should treat the base as absent for the
        subtree merge."""
        base_blob = Blob.from_string(b"was a file\n")
        ours_leaf = Blob.from_string(b"ours leaf\n")
        theirs_leaf = Blob.from_string(b"theirs leaf\n")
        for blob in (base_blob, ours_leaf, theirs_leaf):
            self.repo.object_store.add_object(blob)

        ours_sub = self._add_tree([(b"o.txt", 0o100644, ours_leaf.id)])
        theirs_sub = self._add_tree([(b"t.txt", 0o100644, theirs_leaf.id)])
        base_tree = self._add_tree([(b"path", 0o100644, base_blob.id)])
        ours_tree = self._add_tree([(b"path", 0o040000, ours_sub.id)])
        theirs_tree = self._add_tree([(b"path", 0o040000, theirs_sub.id)])

        merged_tree, conflicts = self.merger.merge_trees(
            base_tree, ours_tree, theirs_tree
        )
        # Modes match (both directories), so mode conflict is skipped and we
        # recurse. Disjoint leaves should merge without conflict.
        self.assertEqual(conflicts, [])
        merged_mode, merged_sha = merged_tree[b"path"]
        self.assertEqual(merged_mode, 0o040000)
        merged_sub = self.repo.object_store[merged_sha]
        assert isinstance(merged_sub, Tree)
        self.assertEqual(
            sorted(item.path for item in merged_sub.items()),
            [b"o.txt", b"t.txt"],
        )

    def test_three_way_merge(self):
        """Test three-way merge between commits."""
        # Create base commit
        base_tree = Tree()
        blob = Blob.from_string(b"base content\n")
        self.repo.object_store.add_object(blob)
        base_tree.add(b"file.txt", 0o100644, blob.id)
        self.repo.object_store.add_object(base_tree)

        base_commit = make_commit(
            tree=base_tree.id,
            message=b"Base commit",
        )
        self.repo.object_store.add_object(base_commit)

        # Create ours commit
        ours_tree = Tree()
        ours_blob = Blob.from_string(b"ours content\n")
        self.repo.object_store.add_object(ours_blob)
        ours_tree.add(b"file.txt", 0o100644, ours_blob.id)
        self.repo.object_store.add_object(ours_tree)

        ours_commit = make_commit(
            tree=ours_tree.id,
            parents=[base_commit.id],
            message=b"Ours commit",
        )
        self.repo.object_store.add_object(ours_commit)

        # Create theirs commit
        theirs_tree = Tree()
        theirs_blob = Blob.from_string(b"theirs content\n")
        self.repo.object_store.add_object(theirs_blob)
        theirs_tree.add(b"file.txt", 0o100644, theirs_blob.id)
        self.repo.object_store.add_object(theirs_tree)

        theirs_commit = make_commit(
            tree=theirs_tree.id,
            parents=[base_commit.id],
            message=b"Theirs commit",
        )
        self.repo.object_store.add_object(theirs_commit)

        # Perform three-way merge
        _merged_tree, conflicts = three_way_merge(
            self.repo.object_store, base_commit, ours_commit, theirs_commit
        )

        # Should have conflict since both modified the same file differently
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0], b"file.txt")

    def test_merge_exception(self):
        """Test MergeConflict exception."""
        exc = MergeConflict(b"test/path", "test message")
        self.assertEqual(exc.path, b"test/path")
        self.assertIn("test/path", str(exc))
        self.assertIn("test message", str(exc))


class RecursiveMergeTests(unittest.TestCase):
    """Tests for recursive merge strategy."""

    def setUp(self):
        self.repo = MemoryRepo()
        self.addCleanup(self.repo.close)
        # Check if merge3 module is available
        if importlib.util.find_spec("merge3") is None:
            raise DependencyMissing("merge3")

    def _create_commit(
        self, tree_id: bytes, parents: list[bytes], message: bytes
    ) -> Commit:
        """Helper to create a commit."""
        commit = make_commit(
            tree=tree_id,
            parents=parents,
            message=message,
        )
        self.repo.object_store.add_object(commit)
        return commit

    def _create_blob_and_tree(
        self, content: bytes, filename: bytes
    ) -> tuple[bytes, bytes]:
        """Helper to create a blob and tree."""
        blob = Blob.from_string(content)
        self.repo.object_store.add_object(blob)

        tree = Tree()
        tree.add(filename, 0o100644, blob.id)
        self.repo.object_store.add_object(tree)

        return blob.id, tree.id

    def test_recursive_merge_single_base(self):
        """Test recursive merge with a single merge base (should behave like three-way merge)."""
        # Create base commit
        _blob_id, tree_id = self._create_blob_and_tree(b"base content\n", b"file.txt")
        base_commit = self._create_commit(tree_id, [], b"Base commit")

        # Create ours commit
        _blob_id, tree_id = self._create_blob_and_tree(b"ours content\n", b"file.txt")
        ours_commit = self._create_commit(tree_id, [base_commit.id], b"Ours commit")

        # Create theirs commit
        _blob_id, tree_id = self._create_blob_and_tree(b"theirs content\n", b"file.txt")
        theirs_commit = self._create_commit(tree_id, [base_commit.id], b"Theirs commit")

        # Perform recursive merge with single base
        _merged_tree, conflicts = recursive_merge(
            self.repo.object_store, [base_commit.id], ours_commit, theirs_commit
        )

        # Should have conflict since both modified the same file differently
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0], b"file.txt")

    def test_recursive_merge_no_base(self):
        """Test recursive merge with no common ancestor."""
        # Create ours commit
        _blob_id, tree_id = self._create_blob_and_tree(b"ours content\n", b"file.txt")
        ours_commit = self._create_commit(tree_id, [], b"Ours commit")

        # Create theirs commit
        _blob_id, tree_id = self._create_blob_and_tree(b"theirs content\n", b"file.txt")
        theirs_commit = self._create_commit(tree_id, [], b"Theirs commit")

        # Perform recursive merge with no base
        _merged_tree, conflicts = recursive_merge(
            self.repo.object_store, [], ours_commit, theirs_commit
        )

        # Should have conflict since both added different content
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0], b"file.txt")

    def test_recursive_merge_multiple_bases(self):
        """Test recursive merge with multiple merge bases (criss-cross merge)."""
        # Create initial commit
        _blob_id, tree_id = self._create_blob_and_tree(
            b"initial content\n", b"file.txt"
        )
        initial_commit = self._create_commit(tree_id, [], b"Initial commit")

        # Create two diverging branches
        _blob_id, tree_id = self._create_blob_and_tree(
            b"branch1 content\n", b"file.txt"
        )
        branch1_commit = self._create_commit(
            tree_id, [initial_commit.id], b"Branch 1 commit"
        )

        _blob_id, tree_id = self._create_blob_and_tree(
            b"branch2 content\n", b"file.txt"
        )
        branch2_commit = self._create_commit(
            tree_id, [initial_commit.id], b"Branch 2 commit"
        )

        # Create criss-cross: branch1 merges branch2, branch2 merges branch1
        # For simplicity, we'll create two "base" commits that represent merge bases
        # In a real criss-cross, these would be the result of previous merges

        # Create ours commit (descendant of both bases)
        _blob_id, tree_id = self._create_blob_and_tree(
            b"ours final content\n", b"file.txt"
        )
        ours_commit = self._create_commit(
            tree_id, [branch1_commit.id, branch2_commit.id], b"Ours merge commit"
        )

        # Create theirs commit (also descendant of both bases)
        _blob_id, tree_id = self._create_blob_and_tree(
            b"theirs final content\n", b"file.txt"
        )
        theirs_commit = self._create_commit(
            tree_id, [branch1_commit.id, branch2_commit.id], b"Theirs merge commit"
        )

        # Perform recursive merge with multiple bases
        # The merge bases are branch1 and branch2
        _merged_tree, conflicts = recursive_merge(
            self.repo.object_store,
            [branch1_commit.id, branch2_commit.id],
            ours_commit,
            theirs_commit,
        )

        # Should create a virtual merge base and merge against it
        # Expect conflicts since ours and theirs modified the file differently
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0], b"file.txt")

    def test_recursive_merge_multiple_bases_clean(self):
        """Test recursive merge with multiple bases converging to identical content."""
        # Create initial commit
        _blob_id, tree_id = self._create_blob_and_tree(
            b"initial content\n", b"file.txt"
        )
        initial_commit = self._create_commit(tree_id, [], b"Initial commit")

        # Two merge bases with identical file contents (bases agree on the file).
        _blob_id, tree_id = self._create_blob_and_tree(b"shared content\n", b"file.txt")
        base1_commit = self._create_commit(
            tree_id, [initial_commit.id], b"Base 1 commit"
        )
        base2_commit = self._create_commit(
            tree_id, [initial_commit.id], b"Base 2 commit"
        )

        # Ours modifies the file
        _blob_id, tree_id = self._create_blob_and_tree(b"ours content\n", b"file.txt")
        ours_commit = self._create_commit(
            tree_id, [base1_commit.id, base2_commit.id], b"Ours commit"
        )

        # Theirs keeps the shared base content
        _blob_id, tree_id = self._create_blob_and_tree(b"shared content\n", b"file.txt")
        theirs_commit = self._create_commit(
            tree_id, [base1_commit.id, base2_commit.id], b"Theirs commit"
        )

        merged_tree, conflicts = recursive_merge(
            self.repo.object_store,
            [base1_commit.id, base2_commit.id],
            ours_commit,
            theirs_commit,
        )

        # Bases agree, so the virtual base is clean and the merge takes ours.
        self.assertIsNotNone(merged_tree)
        self.assertEqual(len(conflicts), 0)

    def test_recursive_merge_three_bases(self):
        """Test recursive merge with three merge bases."""
        # Create initial commit
        _blob_id, tree_id = self._create_blob_and_tree(
            b"initial content\n", b"file.txt"
        )
        initial_commit = self._create_commit(tree_id, [], b"Initial commit")

        # Create three merge bases
        _blob_id, tree_id = self._create_blob_and_tree(b"base1 content\n", b"file.txt")
        base1_commit = self._create_commit(
            tree_id, [initial_commit.id], b"Base 1 commit"
        )

        _blob_id, tree_id = self._create_blob_and_tree(b"base2 content\n", b"file.txt")
        base2_commit = self._create_commit(
            tree_id, [initial_commit.id], b"Base 2 commit"
        )

        _blob_id, tree_id = self._create_blob_and_tree(b"base3 content\n", b"file.txt")
        base3_commit = self._create_commit(
            tree_id, [initial_commit.id], b"Base 3 commit"
        )

        # Create ours commit
        _blob_id, tree_id = self._create_blob_and_tree(b"ours content\n", b"file.txt")
        ours_commit = self._create_commit(
            tree_id,
            [base1_commit.id, base2_commit.id, base3_commit.id],
            b"Ours commit",
        )

        # Create theirs commit
        _blob_id, tree_id = self._create_blob_and_tree(b"theirs content\n", b"file.txt")
        theirs_commit = self._create_commit(
            tree_id,
            [base1_commit.id, base2_commit.id, base3_commit.id],
            b"Theirs commit",
        )

        # Perform recursive merge with three bases
        _merged_tree, conflicts = recursive_merge(
            self.repo.object_store,
            [base1_commit.id, base2_commit.id, base3_commit.id],
            ours_commit,
            theirs_commit,
        )

        # Should create nested virtual merge bases
        # Expect conflicts since ours and theirs modified the file differently
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0], b"file.txt")

    def test_recursive_merge_multiple_files(self):
        """Test recursive merge with multiple files and mixed conflict scenarios."""
        # Create initial commit with two files
        blob1 = Blob.from_string(b"file1 initial\n")
        blob2 = Blob.from_string(b"file2 initial\n")
        self.repo.object_store.add_object(blob1)
        self.repo.object_store.add_object(blob2)

        tree = Tree()
        tree.add(b"file1.txt", 0o100644, blob1.id)
        tree.add(b"file2.txt", 0o100644, blob2.id)
        self.repo.object_store.add_object(tree)
        initial_commit = self._create_commit(tree.id, [], b"Initial commit")

        # Create two merge bases with different changes to each file
        # Base1: modifies file1
        blob1_base1 = Blob.from_string(b"file1 base1\n")
        self.repo.object_store.add_object(blob1_base1)
        tree_base1 = Tree()
        tree_base1.add(b"file1.txt", 0o100644, blob1_base1.id)
        tree_base1.add(b"file2.txt", 0o100644, blob2.id)
        self.repo.object_store.add_object(tree_base1)
        base1_commit = self._create_commit(
            tree_base1.id, [initial_commit.id], b"Base 1 commit"
        )

        # Base2: modifies file2
        blob2_base2 = Blob.from_string(b"file2 base2\n")
        self.repo.object_store.add_object(blob2_base2)
        tree_base2 = Tree()
        tree_base2.add(b"file1.txt", 0o100644, blob1.id)
        tree_base2.add(b"file2.txt", 0o100644, blob2_base2.id)
        self.repo.object_store.add_object(tree_base2)
        base2_commit = self._create_commit(
            tree_base2.id, [initial_commit.id], b"Base 2 commit"
        )

        # Ours: modifies file1 differently from base1, keeps file2 from base2
        blob1_ours = Blob.from_string(b"file1 ours\n")
        self.repo.object_store.add_object(blob1_ours)
        tree_ours = Tree()
        tree_ours.add(b"file1.txt", 0o100644, blob1_ours.id)
        tree_ours.add(b"file2.txt", 0o100644, blob2_base2.id)
        self.repo.object_store.add_object(tree_ours)
        ours_commit = self._create_commit(
            tree_ours.id, [base1_commit.id, base2_commit.id], b"Ours commit"
        )

        # Theirs: keeps file1 from base1, modifies file2 differently from base2
        blob2_theirs = Blob.from_string(b"file2 theirs\n")
        self.repo.object_store.add_object(blob2_theirs)
        tree_theirs = Tree()
        tree_theirs.add(b"file1.txt", 0o100644, blob1_base1.id)
        tree_theirs.add(b"file2.txt", 0o100644, blob2_theirs.id)
        self.repo.object_store.add_object(tree_theirs)
        theirs_commit = self._create_commit(
            tree_theirs.id, [base1_commit.id, base2_commit.id], b"Theirs commit"
        )

        # Perform recursive merge
        _merged_tree, conflicts = recursive_merge(
            self.repo.object_store,
            [base1_commit.id, base2_commit.id],
            ours_commit,
            theirs_commit,
        )

        # The virtual merge base of base1 and base2 has conflict markers on
        # both file1 and file2 (they disagree between the two bases). The final
        # merge against that virtual base therefore reports both paths as
        # conflicted rather than silently taking one side.
        self.assertEqual(sorted(conflicts), [b"file1.txt", b"file2.txt"])

    def test_recursive_merge_with_file_addition(self):
        """Test recursive merge where bases add different files."""
        # Create initial commit with one file
        _blob_id, tree_id = self._create_blob_and_tree(b"original\n", b"original.txt")
        initial_commit = self._create_commit(tree_id, [], b"Initial commit")

        # Base1: adds file1
        blob_orig = Blob.from_string(b"original\n")
        blob1 = Blob.from_string(b"added by base1\n")
        self.repo.object_store.add_object(blob_orig)
        self.repo.object_store.add_object(blob1)
        tree_base1 = Tree()
        tree_base1.add(b"original.txt", 0o100644, blob_orig.id)
        tree_base1.add(b"file1.txt", 0o100644, blob1.id)
        self.repo.object_store.add_object(tree_base1)
        base1_commit = self._create_commit(
            tree_base1.id, [initial_commit.id], b"Base 1 commit"
        )

        # Base2: adds file2
        blob2 = Blob.from_string(b"added by base2\n")
        self.repo.object_store.add_object(blob2)
        tree_base2 = Tree()
        tree_base2.add(b"original.txt", 0o100644, blob_orig.id)
        tree_base2.add(b"file2.txt", 0o100644, blob2.id)
        self.repo.object_store.add_object(tree_base2)
        base2_commit = self._create_commit(
            tree_base2.id, [initial_commit.id], b"Base 2 commit"
        )

        # Ours: has both files
        tree_ours = Tree()
        tree_ours.add(b"original.txt", 0o100644, blob_orig.id)
        tree_ours.add(b"file1.txt", 0o100644, blob1.id)
        tree_ours.add(b"file2.txt", 0o100644, blob2.id)
        self.repo.object_store.add_object(tree_ours)
        ours_commit = self._create_commit(
            tree_ours.id, [base1_commit.id, base2_commit.id], b"Ours commit"
        )

        # Theirs: has both files
        tree_theirs = Tree()
        tree_theirs.add(b"original.txt", 0o100644, blob_orig.id)
        tree_theirs.add(b"file1.txt", 0o100644, blob1.id)
        tree_theirs.add(b"file2.txt", 0o100644, blob2.id)
        self.repo.object_store.add_object(tree_theirs)
        theirs_commit = self._create_commit(
            tree_theirs.id, [base1_commit.id, base2_commit.id], b"Theirs commit"
        )

        # Perform recursive merge
        merged_tree, conflicts = recursive_merge(
            self.repo.object_store,
            [base1_commit.id, base2_commit.id],
            ours_commit,
            theirs_commit,
        )

        # Should merge cleanly since both sides have the same content
        self.assertEqual(len(conflicts), 0)
        # Verify all three files are in the merged tree
        merged_paths = [item.path for item in merged_tree.items()]
        self.assertIn(b"original.txt", merged_paths)
        self.assertIn(b"file1.txt", merged_paths)
        self.assertIn(b"file2.txt", merged_paths)

    def test_recursive_merge_with_deletion(self):
        """Test recursive merge with file deletions."""
        # Create initial commit with two files
        blob1 = Blob.from_string(b"file1 content\n")
        blob2 = Blob.from_string(b"file2 content\n")
        self.repo.object_store.add_object(blob1)
        self.repo.object_store.add_object(blob2)

        tree = Tree()
        tree.add(b"file1.txt", 0o100644, blob1.id)
        tree.add(b"file2.txt", 0o100644, blob2.id)
        self.repo.object_store.add_object(tree)
        initial_commit = self._create_commit(tree.id, [], b"Initial commit")

        # Base1: deletes file1
        tree_base1 = Tree()
        tree_base1.add(b"file2.txt", 0o100644, blob2.id)
        self.repo.object_store.add_object(tree_base1)
        base1_commit = self._create_commit(
            tree_base1.id, [initial_commit.id], b"Base 1 commit"
        )

        # Base2: deletes file2
        tree_base2 = Tree()
        tree_base2.add(b"file1.txt", 0o100644, blob1.id)
        self.repo.object_store.add_object(tree_base2)
        base2_commit = self._create_commit(
            tree_base2.id, [initial_commit.id], b"Base 2 commit"
        )

        # Ours: keeps both deletions (empty tree)
        tree_ours = Tree()
        self.repo.object_store.add_object(tree_ours)
        ours_commit = self._create_commit(
            tree_ours.id, [base1_commit.id, base2_commit.id], b"Ours commit"
        )

        # Theirs: also keeps both deletions
        tree_theirs = Tree()
        self.repo.object_store.add_object(tree_theirs)
        theirs_commit = self._create_commit(
            tree_theirs.id, [base1_commit.id, base2_commit.id], b"Theirs commit"
        )

        # Perform recursive merge
        merged_tree, conflicts = recursive_merge(
            self.repo.object_store,
            [base1_commit.id, base2_commit.id],
            ours_commit,
            theirs_commit,
        )

        # Should merge cleanly with no conflicts
        self.assertEqual(len(conflicts), 0)
        # Merged tree should be empty
        self.assertEqual(len(list(merged_tree.items())), 0)

    def test_recursive_merge_criss_cross_bases_disagree(self):
        """Criss-cross history where the two merge bases disagree on a file.

        Regression test for a bug where the virtual merge base kept one side's
        blob verbatim instead of merging with conflict markers, so the final
        three-way merge silently took the other side's content and reported no
        conflict.
        """
        _blob, tree_id = self._create_blob_and_tree(b"O\n", b"value.txt")
        origin = self._create_commit(tree_id, [], b"O")

        _blob, tree_id = self._create_blob_and_tree(b"A1\n", b"value.txt")
        a1 = self._create_commit(tree_id, [origin.id], b"A1")

        _blob, tree_id = self._create_blob_and_tree(b"B1\n", b"value.txt")
        b1 = self._create_commit(tree_id, [origin.id], b"B1")

        _blob, tree_id = self._create_blob_and_tree(b"A1\n", b"value.txt")
        a2 = self._create_commit(tree_id, [a1.id, b1.id], b"A2")

        _blob, tree_id = self._create_blob_and_tree(b"B1\n", b"value.txt")
        b2 = self._create_commit(tree_id, [b1.id, a1.id], b"B2")

        merged_tree, conflicts = recursive_merge(
            self.repo.object_store, [a1.id, b1.id], a2, b2
        )

        self.assertEqual(conflicts, [b"value.txt"])
        _mode, sha = merged_tree[b"value.txt"]
        merged = self.repo.object_store[sha].data
        self.assertIn(b"<<<<<<< ours", merged)
        self.assertIn(b"=======", merged)
        self.assertIn(b">>>>>>> theirs", merged)


class OctopusMergeTests(unittest.TestCase):
    """Tests for octopus merge functionality."""

    def setUp(self):
        self.repo = MemoryRepo()
        self.addCleanup(self.repo.close)
        # Check if merge3 module is available
        if importlib.util.find_spec("merge3") is None:
            raise DependencyMissing("merge3")

    def test_octopus_merge_three_branches(self):
        """Test octopus merge with three branches."""
        # Create base commit
        base_tree = Tree()
        blob1 = Blob.from_string(b"file1 content\n")
        blob2 = Blob.from_string(b"file2 content\n")
        blob3 = Blob.from_string(b"file3 content\n")
        self.repo.object_store.add_object(blob1)
        self.repo.object_store.add_object(blob2)
        self.repo.object_store.add_object(blob3)
        base_tree.add(b"file1.txt", 0o100644, blob1.id)
        base_tree.add(b"file2.txt", 0o100644, blob2.id)
        base_tree.add(b"file3.txt", 0o100644, blob3.id)
        self.repo.object_store.add_object(base_tree)

        base_commit = make_commit(
            tree=base_tree.id,
            author=b"Test <test@example.com>",
            committer=b"Test <test@example.com>",
            message=b"Base commit",
            commit_time=12345,
            author_time=12345,
            commit_timezone=0,
            author_timezone=0,
        )
        self.repo.object_store.add_object(base_commit)

        # Create HEAD commit (modifies file1)
        head_tree = Tree()
        head_blob1 = Blob.from_string(b"file1 modified by head\n")
        self.repo.object_store.add_object(head_blob1)
        head_tree.add(b"file1.txt", 0o100644, head_blob1.id)
        head_tree.add(b"file2.txt", 0o100644, blob2.id)
        head_tree.add(b"file3.txt", 0o100644, blob3.id)
        self.repo.object_store.add_object(head_tree)

        head_commit = make_commit(
            tree=head_tree.id,
            parents=[base_commit.id],
            message=b"Head commit",
        )
        self.repo.object_store.add_object(head_commit)

        # Create branch1 commit (modifies file2)
        branch1_tree = Tree()
        branch1_blob2 = Blob.from_string(b"file2 modified by branch1\n")
        self.repo.object_store.add_object(branch1_blob2)
        branch1_tree.add(b"file1.txt", 0o100644, blob1.id)
        branch1_tree.add(b"file2.txt", 0o100644, branch1_blob2.id)
        branch1_tree.add(b"file3.txt", 0o100644, blob3.id)
        self.repo.object_store.add_object(branch1_tree)

        branch1_commit = make_commit(
            tree=branch1_tree.id,
            parents=[base_commit.id],
            message=b"Branch1 commit",
        )
        self.repo.object_store.add_object(branch1_commit)

        # Create branch2 commit (modifies file3)
        branch2_tree = Tree()
        branch2_blob3 = Blob.from_string(b"file3 modified by branch2\n")
        self.repo.object_store.add_object(branch2_blob3)
        branch2_tree.add(b"file1.txt", 0o100644, blob1.id)
        branch2_tree.add(b"file2.txt", 0o100644, blob2.id)
        branch2_tree.add(b"file3.txt", 0o100644, branch2_blob3.id)
        self.repo.object_store.add_object(branch2_tree)

        branch2_commit = make_commit(
            tree=branch2_tree.id,
            parents=[base_commit.id],
            message=b"Branch2 commit",
        )
        self.repo.object_store.add_object(branch2_commit)

        # Perform octopus merge
        merged_tree, conflicts = octopus_merge(
            self.repo.object_store,
            [base_commit.id],
            head_commit,
            [branch1_commit, branch2_commit],
        )

        # Should have no conflicts since each branch modified different files
        self.assertEqual(len(conflicts), 0)

        # Check that all three modifications are in the merged tree
        self.assertIn(b"file1.txt", [item.path for item in merged_tree.items()])
        self.assertIn(b"file2.txt", [item.path for item in merged_tree.items()])
        self.assertIn(b"file3.txt", [item.path for item in merged_tree.items()])

    def test_octopus_merge_with_conflict(self):
        """Test that octopus merge refuses to proceed with conflicts."""
        # Create base commit
        base_tree = Tree()
        blob1 = Blob.from_string(b"original content\n")
        self.repo.object_store.add_object(blob1)
        base_tree.add(b"file.txt", 0o100644, blob1.id)
        self.repo.object_store.add_object(base_tree)

        base_commit = make_commit(
            tree=base_tree.id,
            author=b"Test <test@example.com>",
            committer=b"Test <test@example.com>",
            message=b"Base commit",
            commit_time=12345,
            author_time=12345,
            commit_timezone=0,
            author_timezone=0,
        )
        self.repo.object_store.add_object(base_commit)

        # Create HEAD commit
        head_tree = Tree()
        head_blob = Blob.from_string(b"head content\n")
        self.repo.object_store.add_object(head_blob)
        head_tree.add(b"file.txt", 0o100644, head_blob.id)
        self.repo.object_store.add_object(head_tree)

        head_commit = make_commit(
            tree=head_tree.id,
            parents=[base_commit.id],
            message=b"Head commit",
        )
        self.repo.object_store.add_object(head_commit)

        # Create branch1 commit (conflicts with head)
        branch1_tree = Tree()
        branch1_blob = Blob.from_string(b"branch1 content\n")
        self.repo.object_store.add_object(branch1_blob)
        branch1_tree.add(b"file.txt", 0o100644, branch1_blob.id)
        self.repo.object_store.add_object(branch1_tree)

        branch1_commit = make_commit(
            tree=branch1_tree.id,
            parents=[base_commit.id],
            message=b"Branch1 commit",
        )
        self.repo.object_store.add_object(branch1_commit)

        # Perform octopus merge
        _merged_tree, conflicts = octopus_merge(
            self.repo.object_store,
            [base_commit.id],
            head_commit,
            [branch1_commit],
        )

        # Should have conflicts and refuse to merge
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0], b"file.txt")

    def test_octopus_merge_no_commits(self):
        """Test that octopus merge raises error with no commits to merge."""
        # Create a simple commit
        tree = Tree()
        blob = Blob.from_string(b"content\n")
        self.repo.object_store.add_object(blob)
        tree.add(b"file.txt", 0o100644, blob.id)
        self.repo.object_store.add_object(tree)

        commit = make_commit(
            tree=tree.id,
            message=b"Commit",
        )
        self.repo.object_store.add_object(commit)

        # Try to do octopus merge with no commits
        with self.assertRaises(ValueError):
            octopus_merge(
                self.repo.object_store,
                [commit.id],
                commit,
                [],
            )


class MergeLabelsTests(unittest.TestCase):
    def test_write(self) -> None:
        repo = MemoryRepo()
        write_merge_labels(repo, b"base", b"HEAD", b"feature")
        f = repo.get_named_file("MERGE_LABELS")
        assert f is not None
        with f:
            self.assertEqual(b"base\nHEAD\nfeature\n", f.read())

    def test_write_rejects_newlines(self) -> None:
        repo = MemoryRepo()
        with self.assertRaises(ValueError):
            write_merge_labels(repo, b"base\nextra", b"HEAD", b"feature")
        with self.assertRaises(ValueError):
            write_merge_labels(repo, b"base", b"HEAD\r", b"feature")
        with self.assertRaises(ValueError):
            write_merge_labels(repo, b"base", b"HEAD", b"feat\nure")

    def test_merge_blobs_custom_labels(self) -> None:
        if importlib.util.find_spec("merge3") is None:
            raise DependencyMissing("merge3")
        base = Blob.from_string(b"base\n")
        ours = Blob.from_string(b"ours\n")
        theirs = Blob.from_string(b"theirs\n")
        merged, has_conflicts = merge_blobs(
            base, ours, theirs, ours_label=b"HEAD", theirs_label=b"feature"
        )
        self.assertTrue(has_conflicts)
        self.assertEqual(
            b"<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> feature\n",
            merged,
        )


FILE = b"10\n20\n30\n40\n50\n60\n70\n80\n"
FILE_SHA = Blob.from_string(FILE).id
OTHER = b"other\nfile\ncontent\nhere\nnow\n"


def _build_tree(store, files):
    """Build a tree from {path: content or (content, mode)}.

    Args:
      store: Object store to add the objects to
      files: Mapping of path to blob content, or to a (content, mode) pair

    Returns:
      The SHA of the tree
    """
    root = {}
    for path, value in files.items():
        if isinstance(value, tuple):
            content, mode = value
        else:
            content, mode = value, 0o100644
        blob = Blob.from_string(content)
        store.add_object(blob)
        node = root
        parts = path.split(b"/")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = (mode, blob.id)

    def build(names):
        tree = Tree()
        for name in sorted(names):
            value = names[name]
            if isinstance(value, dict):
                subtree = build(value)
                store.add_object(subtree)
                tree.add(name, 0o040000, subtree.id)
            else:
                tree.add(name, value[0], value[1])
        return tree

    tree = build(root)
    store.add_object(tree)
    return tree.id


class RenameMergeTests(unittest.TestCase):
    """Tests for merges that follow renames, as git does by default."""

    def setUp(self):
        self.repo = MemoryRepo()
        self.addCleanup(self.repo.close)
        if importlib.util.find_spec("merge3") is None:
            raise DependencyMissing("merge3")
        self.store = self.repo.object_store
        self.base = self.commit({b"dir/f.txt": FILE, b"dir/o.txt": OTHER}, parents=[])

    def commit(self, files, parents=None):
        """Add a commit with the given contents and return it."""
        parents = [self.base.id] if parents is None else parents
        commit = make_commit(tree=_build_tree(self.store, files), parents=parents)
        self.store.add_object(commit)
        return commit

    def merge(self, ours_files, theirs_files, **kwargs):
        """Merge our and their contents against the base commit."""
        ours = self.commit(ours_files)
        theirs = self.commit(theirs_files)
        tree_id, conflicts = three_way_merge(
            self.store, self.base, ours, theirs, **kwargs
        )
        return tree_id, conflicts

    def contents(self, tree_id):
        """Return {path: (content, mode)} for a merged tree."""
        result = {}

        def walk(sha, prefix=b""):
            obj = sha if not isinstance(sha, bytes) else self.store[sha]
            for entry in obj.items():
                path = prefix + entry.path
                if stat.S_ISDIR(entry.mode):
                    walk(entry.sha, path + b"/")
                else:
                    result[path] = (self.store[entry.sha].data, entry.mode)

        walk(tree_id)
        return result

    def test_rename_and_edit_merges_at_new_name(self):
        """A file renamed on one side and edited on the other merges once."""
        tree_id, conflicts = self.merge(
            {b"dir/g.txt": FILE, b"dir/o.txt": OTHER},
            {b"dir/f.txt": FILE.replace(b"50\n", b"T\n"), b"dir/o.txt": OTHER},
        )
        self.assertEqual([], conflicts)
        contents = self.contents(tree_id)
        self.assertEqual(
            {
                b"dir/g.txt": (FILE.replace(b"50\n", b"T\n"), 0o100644),
                b"dir/o.txt": (OTHER, 0o100644),
            },
            contents,
        )

    def test_rename_and_edit_on_both_sides(self):
        """Edits on the renaming side and the other side are both kept."""
        tree_id, conflicts = self.merge(
            {b"dir/g.txt": FILE.replace(b"10\n", b"O\n")},
            {b"dir/f.txt": FILE.replace(b"50\n", b"T\n")},
        )
        self.assertEqual([], conflicts)
        contents = self.contents(tree_id)
        self.assertEqual(
            {
                b"dir/g.txt": (
                    FILE.replace(b"10\n", b"O\n").replace(b"50\n", b"T\n"),
                    0o100644,
                )
            },
            contents,
        )

    def test_rename_to_another_directory(self):
        """A rename into another directory is followed too."""
        tree_id, conflicts = self.merge(
            {b"other/g.txt": FILE, b"dir/o.txt": OTHER},
            {b"dir/f.txt": FILE.replace(b"50\n", b"T\n"), b"dir/o.txt": OTHER},
        )
        self.assertEqual([], conflicts)
        self.assertEqual(
            {
                b"other/g.txt": (FILE.replace(b"50\n", b"T\n"), 0o100644),
                b"dir/o.txt": (OTHER, 0o100644),
            },
            self.contents(tree_id),
        )

    def test_rename_with_mode_change(self):
        """A rename that also changes the mode still merges the content."""
        tree_id, conflicts = self.merge(
            {b"dir/g.txt": (FILE, 0o100755), b"dir/o.txt": OTHER},
            {b"dir/f.txt": FILE.replace(b"50\n", b"T\n"), b"dir/o.txt": OTHER},
        )
        self.assertEqual([], conflicts)
        self.assertEqual(
            {
                b"dir/g.txt": (FILE.replace(b"50\n", b"T\n"), 0o100755),
                b"dir/o.txt": (OTHER, 0o100644),
            },
            self.contents(tree_id),
        )

    def test_rename_with_mode_change_on_the_other_side_too(self):
        """A mode change on the renaming side wins over an unchanged mode."""
        tree_id, conflicts = self.merge(
            {b"dir/g.txt": (FILE, 0o100755)},
            {b"dir/f.txt": (FILE.replace(b"50\n", b"T\n"), 0o100755)},
        )
        self.assertEqual([], conflicts)
        self.assertEqual(
            {b"dir/g.txt": (FILE.replace(b"50\n", b"T\n"), 0o100755)},
            self.contents(tree_id),
        )

    def test_both_sides_rename_to_the_same_name(self):
        """Renaming to the same name is not a conflict in itself."""
        tree_id, conflicts = self.merge({b"dir/s.txt": FILE}, {b"dir/s.txt": FILE})
        self.assertEqual([], conflicts)
        self.assertEqual({b"dir/s.txt": (FILE, 0o100644)}, self.contents(tree_id))

    def test_both_sides_rename_to_the_same_name_disjoint_edits(self):
        """Both sides' edits are merged into the one new name."""
        tree_id, conflicts = self.merge(
            {b"dir/s.txt": FILE.replace(b"10\n", b"O\n")},
            {b"dir/s.txt": FILE.replace(b"50\n", b"T\n")},
        )
        self.assertEqual([], conflicts)
        self.assertEqual(
            {
                b"dir/s.txt": (
                    FILE.replace(b"10\n", b"O\n").replace(b"50\n", b"T\n"),
                    0o100644,
                )
            },
            self.contents(tree_id),
        )

    def test_both_sides_rename_to_the_same_name_conflicting_edits(self):
        """Overlapping edits after a rename give one conflict at the new name."""
        merger = Merger(self.store)
        ours = self.commit({b"dir/s.txt": FILE.replace(b"40\n", b"BOTH\n")})
        theirs = self.commit({b"dir/s.txt": FILE.replace(b"40\n", b"THEIRS\n")})
        tree_id, conflicts = merger.merge_trees(
            self.store[self.base.tree],
            self.store[ours.tree],
            self.store[theirs.tree],
        )
        self.assertEqual([b"dir/s.txt"], conflicts)
        self.assertEqual([b"dir/s.txt"], list(merger.conflict_info))
        info = merger.conflict_info[b"dir/s.txt"]
        self.assertEqual((0o100644, FILE_SHA), (info.ancestor[0], info.ancestor[1]))
        # Ancestor stage is the old name, so the content is still there.
        self.assertEqual(FILE, self.store[info.ancestor[1]].data)
        # One conflict, at the name both sides renamed to, with both versions
        # of the change still in the file and the ancestor in stage 1.
        merged = self.contents(tree_id)[b"dir/s.txt"][0]
        self.assertIn(b"<<<<<<< ours\nBOTH\n=======\nTHEIRS\n>>>>>>> theirs\n", merged)
        self.assertTrue(merged.endswith(b"50\n60\n70\n80\n"))

    def test_rename_and_delete_conflicts_at_the_new_name(self):
        """A rename against a deletion is a conflict, with no content lost."""
        merger = Merger(self.store)
        ours = self.commit({b"dir/g.txt": FILE, b"dir/o.txt": OTHER})
        theirs = self.commit({b"dir/o.txt": OTHER})
        tree_id, conflicts = merger.merge_trees(
            self.store[self.base.tree],
            self.store[ours.tree],
            self.store[theirs.tree],
        )
        self.assertEqual([b"dir/g.txt"], conflicts)
        info = merger.conflict_info[b"dir/g.txt"]
        # The ancestor and the surviving side are both at the new name.
        self.assertIsNotNone(info.ancestor[1])
        self.assertIsNotNone(info.ours[1])
        self.assertEqual((None, None), info.theirs)
        self.assertEqual(
            {b"dir/g.txt": (FILE, 0o100644), b"dir/o.txt": (OTHER, 0o100644)},
            self.contents(tree_id),
        )

    def test_rename_to_two_names_conflicts(self):
        """Renaming to two different names is a conflict, keeping both files."""
        merger = Merger(self.store)
        ours = self.commit({b"dir/g.txt": FILE, b"dir/o.txt": OTHER})
        theirs = self.commit({b"dir/h.txt": FILE, b"dir/o.txt": OTHER})
        tree_id, conflicts = merger.merge_trees(
            self.store[self.base.tree],
            self.store[ours.tree],
            self.store[theirs.tree],
        )
        self.assertEqual([b"dir/g.txt", b"dir/h.txt"], sorted(conflicts))
        self.assertEqual(
            {
                b"dir/g.txt": (FILE, 0o100644),
                b"dir/h.txt": (FILE, 0o100644),
                b"dir/o.txt": (OTHER, 0o100644),
            },
            self.contents(tree_id),
        )
        self.assertEqual([b"dir/g.txt", b"dir/h.txt"], sorted(merger.conflict_info))

    def test_conflict_info_describes_one_merge(self):
        """A merger reused for a second merge does not keep the first's paths."""
        merger = Merger(self.store)
        # The first merge renames dir/f.txt to dir/g.txt against a deletion, so
        # its conflict is at the new name.
        ours = self.commit({b"dir/g.txt": FILE, b"dir/o.txt": OTHER})
        theirs = self.commit({b"dir/o.txt": OTHER})
        merger.merge_trees(
            self.store[self.base.tree],
            self.store[ours.tree],
            self.store[theirs.tree],
        )
        self.assertEqual([b"dir/g.txt"], list(merger.conflict_info))

        # The second merge conflicts on a path of its own, with no renames.
        ours = self.commit({b"dir/f.txt": FILE.replace(b"50\n", b"A\n")})
        theirs = self.commit({b"dir/f.txt": FILE.replace(b"50\n", b"B\n")})
        _tree_id, conflicts = merger.merge_trees(
            self.store[self.base.tree],
            self.store[ours.tree],
            self.store[theirs.tree],
        )
        self.assertEqual([b"dir/f.txt"], conflicts)
        self.assertEqual([b"dir/f.txt"], list(merger.conflict_info))

    def test_two_files_renamed_to_one_name_conflicts(self):
        """Two files renamed onto one name is a conflict."""
        merger = Merger(self.store)
        ours = self.commit({b"dir/new.txt": FILE})
        theirs = self.commit({b"dir/new.txt": OTHER})
        tree_id, conflicts = merger.merge_trees(
            self.store[self.base.tree],
            self.store[ours.tree],
            self.store[theirs.tree],
        )
        self.assertEqual([b"dir/new.txt"], conflicts)
        self.assertEqual([b"dir/new.txt"], list(self.contents(tree_id)))

    def test_rename_onto_a_name_the_other_side_added(self):
        """Renaming onto a name the other side added is a conflict."""
        merger = Merger(self.store)
        ours = self.commit({b"dir/g.txt": FILE, b"dir/o.txt": OTHER})
        theirs = self.commit({b"dir/g.txt": b"zz\nyy\nxx\n", b"dir/o.txt": OTHER})
        tree_id, conflicts = merger.merge_trees(
            self.store[self.base.tree],
            self.store[ours.tree],
            self.store[theirs.tree],
        )
        self.assertEqual([b"dir/g.txt"], conflicts)
        self.assertEqual([b"dir/g.txt", b"dir/o.txt"], sorted(self.contents(tree_id)))

    def test_renames_disabled_merges_on_paths(self):
        """With renames off, a rename is an add and a delete."""
        tree_id, conflicts = self.merge(
            {b"dir/g.txt": FILE, b"dir/o.txt": OTHER},
            {b"dir/f.txt": FILE.replace(b"50\n", b"T\n"), b"dir/o.txt": OTHER},
            renames=RenameOptions(enabled=False),
        )
        self.assertEqual([b"dir/f.txt"], conflicts)
        # Exactly what an unaided merge does: the file is deleted on one side
        # and modified on the other.
        contents = self.contents(tree_id)
        self.assertEqual([b"dir/g.txt", b"dir/o.txt"], sorted(contents))

    def test_renames_disabled_through_config(self):
        """merge.renames = false turns the following off."""
        config = ConfigDict()
        config.set(("merge",), "renames", "false")
        _, conflicts = self.merge(
            {b"dir/g.txt": FILE, b"dir/o.txt": OTHER},
            {b"dir/f.txt": FILE.replace(b"50\n", b"T\n"), b"dir/o.txt": OTHER},
            config=config,
        )
        self.assertEqual([b"dir/f.txt"], conflicts)

    def test_similarity_threshold_is_honoured(self):
        """A file rewritten past the threshold is not treated as renamed."""
        rewritten = FILE.replace(b"10\n", b"ONE\n").replace(b"20\n", b"TWO\n")
        rewritten = rewritten.replace(b"30\n", b"THREE\n").replace(b"40\n", b"FOUR\n")
        ours = {b"dir/g.txt": rewritten}
        theirs = {b"dir/f.txt": FILE.replace(b"80\n", b"T\n")}

        # At 38% similar this is below the default of 50, so it is not a
        # rename and the file is left where it was.
        tree_id, conflicts = self.merge(ours, theirs)
        self.assertEqual([b"dir/f.txt"], conflicts)
        self.assertEqual([b"dir/g.txt"], sorted(self.contents(tree_id)))

        # A lower threshold follows it.
        tree_id, conflicts = self.merge(
            ours, theirs, renames=RenameOptions(threshold=30)
        )
        self.assertEqual([], conflicts)
        self.assertEqual([b"dir/g.txt"], sorted(self.contents(tree_id)))

    def test_merge_trees_keeps_working_without_renames(self):
        """The old call signature and return values are unchanged."""
        merger = Merger(self.store)
        base = self.store[self.base.tree]
        ours = self.store[
            self.commit({b"dir/f.txt": b"changed\n", b"dir/o.txt": OTHER}).tree
        ]
        theirs = self.store[
            self.commit({b"dir/f.txt": FILE, b"dir/o.txt": b"changed\n"}).tree
        ]
        tree_id, conflicts = merger.merge_trees(base, ours, theirs)
        self.assertIsInstance(tree_id, Tree)
        self.assertEqual([], conflicts)
        self.assertEqual(
            [b"dir/f.txt", b"dir/o.txt"],
            sorted(p for p, _ in self.contents(tree_id).items()),
        )

    def test_many_moved_files_merge_quickly(self):
        """A merge of many moved files follows every rename and stays fast.

        Finding renames among files whose content changed is quadratic, so
        this uses unchanged moves, which need no content comparison. Git
        merges the same shape of change in a fraction of a second.
        """
        from dulwich.merge import _build_tree as build_tree
        from dulwich.objects import Blob

        count = 2000

        def moved_files(prefix):
            files = {}
            for i in range(count):
                content = (f"line {i}\n" * 20).encode()
                blob = Blob.from_string(content)
                self.store.add_object(blob)
                files[prefix + b"/x%05d" % i] = (content, 0o100644, blob.id)
            return files

        base_files = moved_files(b"dir")
        ours_files = moved_files(b"moved")
        theirs_files = moved_files(b"dir")

        def tree_of(files):
            return build_tree(
                self.store,
                {path: (mode, sha) for path, (_, mode, sha) in files.items()},
            )

        merger = Merger(self.store)
        started = time.time()
        tree, conflicts = merger.merge_trees(
            tree_of(base_files), tree_of(ours_files), tree_of(theirs_files)
        )
        self.assertLess(time.time() - started, 60)
        self.assertEqual([], conflicts)
        merged = self.contents(tree)
        self.assertEqual(count, len(merged))
        for i in range(count):
            content = (f"line {i}\n" * 20).encode()
            self.assertEqual((content, 0o100644), merged[b"moved/x%05d" % i])

    def test_renamed_submodule_keeps_its_mode(self):
        """A moved gitlink follows the rename and stays a gitlink."""
        from dulwich.merge import _build_tree as build_tree

        gitlink = b"a" * 40
        edited = Blob.from_string(FILE.replace(b"50\n", b"T\n"))
        self.store.add_object(edited)
        base_tree = build_tree(
            self.store,
            {b"sub": (0o160000, gitlink), b"a.txt": (0o100644, FILE_SHA)},
        )
        ours_tree = build_tree(
            self.store,
            {b"sub2": (0o160000, gitlink), b"a.txt": (0o100644, FILE_SHA)},
        )
        theirs_tree = build_tree(
            self.store,
            {b"sub": (0o160000, gitlink), b"a.txt": (0o100644, edited.id)},
        )
        tree, conflicts = Merger(self.store).merge_trees(
            base_tree, ours_tree, theirs_tree
        )
        self.assertEqual([], conflicts)
        self.assertEqual(
            {(b"a.txt", 0o100644), (b"sub2", 0o160000)},
            {(entry.path, entry.mode) for entry in tree.items()},
        )

    def test_recursive_merge_follows_renames(self):
        """recursive_merge follows renames too, with the same arguments."""
        base = make_commit(
            tree=_build_tree(self.store, {b"dir/f.txt": FILE}), parents=[]
        )
        ours = make_commit(
            tree=_build_tree(self.store, {b"dir/g.txt": FILE}), parents=[base.id]
        )
        theirs = make_commit(
            tree=_build_tree(self.store, {b"dir/f.txt": FILE.replace(b"50\n", b"T\n")}),
            parents=[base.id],
        )
        for store in (self.store,):
            store.add_object(base)
            store.add_object(ours)
            store.add_object(theirs)
        tree_id, conflicts = recursive_merge(self.store, [base.id], ours, theirs)
        self.assertEqual([], conflicts)
        self.assertEqual(
            {b"dir/g.txt": (FILE.replace(b"50\n", b"T\n"), 0o100644)},
            self.contents(tree_id),
        )


class RenameOptionsTests(unittest.TestCase):
    """Tests for the rename settings and the command line options that set them."""

    def test_defaults_match_git(self):
        # Git leaves the merge rename limit unset; it only bounds the work
        # when merge.renameLimit or diff.renameLimit says so.
        self.assertEqual(
            RenameOptions(enabled=True, threshold=DEFAULT_RENAME_THRESHOLD, limit=None),
            RenameOptions.from_config(None),
        )

    def test_merge_renames_overrides_diff_renames(self):
        config = ConfigDict()
        config.set(("diff",), "renames", "false")
        config.set(("merge",), "renames", "true")
        self.assertTrue(RenameOptions.from_config(config).enabled)

    def test_diff_renames_is_used_when_merge_says_nothing(self):
        config = ConfigDict()
        config.set(("diff",), "renames", "no")
        self.assertFalse(RenameOptions.from_config(config).enabled)

    def test_renames_accepts_the_other_git_spellings(self):
        for value in (b"copies", b"log", b"1", b"on", b"yes", b"true"):
            config = ConfigDict()
            config.set(("merge",), "renames", value)
            self.assertTrue(RenameOptions.from_config(config).enabled, value)
        for value in (b"0", b"off", b"no", b"false"):
            config = ConfigDict()
            config.set(("merge",), "renames", value)
            self.assertFalse(RenameOptions.from_config(config).enabled, value)

    def test_invalid_renames_value_is_rejected(self):
        config = ConfigDict()
        config.set(("merge",), "renames", "maybe")
        with self.assertRaises(ValueError):
            RenameOptions.from_config(config)

    def test_rename_limit(self):
        config = ConfigDict()
        config.set(("diff",), "renameLimit", "7")
        self.assertEqual(7, RenameOptions.from_config(config).limit)
        config.set(("merge",), "renameLimit", "0")
        self.assertIsNone(RenameOptions.from_config(config).limit)

    def test_negative_rename_limit_is_rejected(self):
        config = ConfigDict()
        config.set(("merge",), "renameLimit", "-1")
        with self.assertRaises(ValueError):
            RenameOptions.from_config(config)

    def test_overrides_beat_the_config(self):
        config = ConfigDict()
        config.set(("merge",), "renames", "false")
        config.set(("merge",), "renameLimit", "5")
        options = rename_options(
            config,
            RenameOverrides(enabled=True, threshold=20, limit=0),
        )
        self.assertEqual(RenameOptions(enabled=True, threshold=20, limit=None), options)

    def test_parse_strategy_options(self):
        self.assertIsNone(parse_strategy_options(None))
        self.assertEqual(RenameOverrides(), parse_strategy_options([]))
        self.assertEqual(
            RenameOverrides(enabled=False), parse_strategy_options(["no-renames"])
        )
        # Asking for renames at a threshold also turns them on.
        self.assertEqual(
            RenameOverrides(enabled=True, threshold=30),
            parse_strategy_options(["find-renames=30"]),
        )
        self.assertEqual(
            RenameOverrides(enabled=True, threshold=30),
            parse_strategy_options([b"find-renames=30%"]),
        )
        self.assertEqual(
            RenameOverrides(enabled=True),
            parse_strategy_options(["no-renames", "find-renames"]),
        )
        self.assertEqual(RenameOverrides(), parse_strategy_options(["stat", "no-ff"]))

    def test_parse_strategy_options_rejects_bad_thresholds(self):
        for option in (
            "find-renames=0",
            "find-renames=101",
            "find-renames=x",
            "find-renames=-5",
            "find-renames=",
        ):
            with self.assertRaises(ValueError, msg=option):
                parse_strategy_options([option])
