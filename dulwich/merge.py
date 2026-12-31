# merge.py -- Git merge implementation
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

"""Git merge implementation.

Merges follow renames the way ``git merge`` does: when one side moves or
renames a file and the other side changes it, the change is applied to the
name the file moved to, and a conflict is reported at that name.  Renames
are found by comparing the contents of the two sides against the common
ancestor, at 50 percent similarity or better by default.

The behaviour is configured the way git's is, through ``merge.renames``
(falling back to ``diff.renames``) and ``merge.renameLimit`` (falling back
to ``diff.renameLimit``); see :class:`RenameOptions`.  Callers that want to
override the configuration for one merge pass :class:`RenameOverrides`, as
``dulwich merge -X no-renames`` does.
"""

__all__ = [
    "DEFAULT_RENAME_THRESHOLD",
    "MergeConflict",
    "MergeConflictInfo",
    "Merger",
    "RenameOptions",
    "RenameOverrides",
    "make_merge3",
    "merge_blobs",
    "octopus_merge",
    "parse_strategy_options",
    "recursive_merge",
    "rename_options",
    "three_way_merge",
    "write_merge_labels",
]

import stat
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import merge3

    from dulwich.repo import BaseRepo
else:
    try:
        import merge3
    except ImportError:
        merge3 = None  # type: ignore[assignment]

from dulwich.attrs import GitAttributes
from dulwich.config import Config
from dulwich.diff_tree import CHANGE_RENAME, RenameDetector
from dulwich.merge_drivers import get_merge_driver_registry
from dulwich.object_store import BaseObjectStore
from dulwich.objects import S_ISGITLINK, Blob, Commit, ObjectID, Tree, is_blob, is_tree

# Similarity below which two blobs are not considered the same file. Git's
# default for merges is 50 percent; dulwich's diff default is stricter, but
# merging follows git here.
DEFAULT_RENAME_THRESHOLD = 50

# Values git accepts for diff.renames/merge.renames. "copies" and "log" also
# mean that renames are detected, they only add copy detection or log output.
_RENAME_TRUE_VALUES = frozenset((b"true", b"yes", b"on", b"1", b"copies", b"log"))
_RENAME_FALSE_VALUES = frozenset((b"false", b"no", b"off", b"0"))


def write_merge_labels(
    repo: "BaseRepo",
    base: bytes,
    ours: bytes,
    theirs: bytes,
) -> None:
    """Record the conflict marker labels in MERGE_LABELS.

    Writes ``base``, ``ours``, and ``theirs`` on separate lines so
    ``git checkout -m <path>`` recreates conflicts with the same labels
    dulwich used when writing the working tree.

    Args:
        repo: Repository whose control directory receives ``MERGE_LABELS``
        base: Label for the common ancestor (stage 1)
        ours: Label for the current side (stage 2)
        theirs: Label for the incoming side (stage 3)

    Raises:
        ValueError: If any label contains a newline or carriage return
    """
    for name, value in (("base", base), ("ours", ours), ("theirs", theirs)):
        if b"\n" in value or b"\r" in value:
            raise ValueError(f"Merge label {name!r} must not contain newlines")
    repo._put_named_file("MERGE_LABELS", base + b"\n" + ours + b"\n" + theirs + b"\n")


def make_merge3(
    base: Sequence[bytes],
    a: Sequence[bytes],
    b: Sequence[bytes],
    is_cherrypick: bool = False,
    sequence_matcher: "type[merge3.SequenceMatcherProtocol[bytes]] | None" = None,
) -> "merge3.Merge3[bytes]":
    """Return a Merge3 object, or raise ImportError if merge3 is not installed."""
    if merge3 is None:
        raise ImportError(
            "merge3 module is required for three-way merging. "
            "Install it with: pip install merge3"
        )
    return merge3.Merge3(base, a, b, is_cherrypick, sequence_matcher)


@dataclass(frozen=True)
class RenameOptions:
    """Resolved rename detection settings for a merge.

    Attributes:
      enabled: Whether renames are followed at all.
      threshold: Minimum similarity, as a percentage of 0-100, for two blobs
        to be considered the same file that moved.
      limit: Maximum number of added and deleted files to compare when
        looking for renames with changed content, or None for no limit. The
        detector compares at most ``limit ** 2`` pairs, so this bounds the
        work done for large changes. Git leaves the merge limit unset, and so
        does this: finding renames among many changed files is quadratic in
        pure Python, and ``merge.renameLimit`` is there for anyone who needs
        to bound it.
    """

    enabled: bool = True
    threshold: int = DEFAULT_RENAME_THRESHOLD
    limit: int | None = None

    @classmethod
    def from_config(cls, config: Config | None = None) -> "RenameOptions":
        """Build the settings from a git configuration.

        ``merge.renames`` overrides ``diff.renames``, and ``merge.renameLimit``
        overrides ``diff.renameLimit``, as in git. Neither set means renames
        are followed at the default threshold and limit.

        Args:
          config: Configuration to read, or None for the defaults

        Returns:
          The resolved options
        """
        return cls(
            enabled=_config_renames(config),
            threshold=DEFAULT_RENAME_THRESHOLD,
            limit=_config_rename_limit(config),
        )


def _config_value(
    config: Config | None, section: tuple[str, ...], name: str
) -> bytes | None:
    """Return the raw value of a configuration setting, or None if unset."""
    if config is None:
        return None
    try:
        value = config.get(section, name)
    except KeyError:
        return None
    if isinstance(value, str):
        value = value.encode()
    return value


def _config_renames(config: Config | None) -> bool:
    """Return whether renames should be detected, per merge.renames/diff.renames."""
    for section in (("merge",), ("diff",)):
        value = _config_value(config, section, "renames")
        if value is not None:
            value = value.strip().lower()
            if value in _RENAME_TRUE_VALUES:
                return True
            if value in _RENAME_FALSE_VALUES:
                return False
            raise ValueError(f"not a valid boolean string: {value!r}")
    return True


def _config_rename_limit(config: Config | None) -> int | None:
    """Return the rename limit, per merge.renameLimit/diff.renameLimit."""
    for section in (("merge",), ("diff",)):
        value = _config_value(config, section, "renamelimit")
        if value is not None:
            limit = int(value.strip())
            if limit < 0:
                raise ValueError(f"negative rename limit: {limit}")
            # Git treats a limit of 0 as "no limit".
            return limit or None
    # Git does not bound rename detection while merging unless it is asked
    # to, however many files moved.
    return None


@dataclass(frozen=True)
class RenameOverrides:
    """Rename settings given explicitly by a caller, overriding the config.

    Only the fields that are not None are applied on top of
    :meth:`RenameOptions.from_config`. As in the configuration, a limit of 0
    means no limit.
    """

    enabled: bool | None = None
    threshold: int | None = None
    limit: int | None = None

    def apply(self, options: RenameOptions) -> RenameOptions:
        """Return ``options`` with these overrides applied.

        Args:
          options: Settings to start from

        Returns:
          The settings with each non-None override in place
        """
        return RenameOptions(
            enabled=options.enabled if self.enabled is None else self.enabled,
            threshold=(options.threshold if self.threshold is None else self.threshold),
            limit=(
                options.limit
                if self.limit is None
                else (None if self.limit == 0 else self.limit)
            ),
        )


def rename_options(
    config: Config | None = None, overrides: RenameOverrides | None = None
) -> RenameOptions:
    """Resolve the rename settings for a merge.

    Args:
      config: Configuration to read
      overrides: Explicit settings, which win over the configuration

    Returns:
      The resolved options
    """
    options = RenameOptions.from_config(config)
    if overrides is None:
        return options
    return overrides.apply(options)


def _parse_similarity(text: str) -> int | None:
    """Return the percentage ``text`` names, or None if it is not one.

    A similarity is a whole number of percent between 1 and 100.  Git answers
    a value outside that range inconsistently -- it takes ``0`` for the default
    and follows every rename above 100 -- so this refuses them instead, and
    says so.
    """
    try:
        score = int(text)
    except ValueError:
        return None
    if not 1 <= score <= 100:
        return None
    return score


def parse_strategy_options(
    options: Sequence[bytes | str] | None,
) -> RenameOverrides | None:
    """Parse ``git merge -X`` style strategy options.

    ``find-renames`` and ``no-renames`` are understood, with an optional
    similarity threshold written as ``find-renames=90`` or ``find-renames=90%``.
    Options this does not know about are ignored, as git ignores strategy
    options it has no use for.

    Args:
      options: The options as passed to ``-X``, each without the ``-X`` itself;
        None when the option was not given at all

    Returns:
      The overrides they describe, empty if none were recognised, or None if no
      options were given

    Raises:
      ValueError: If a threshold is not a percentage between 1 and 100
    """
    if options is None:
        return None
    enabled: bool | None = None
    threshold: int | None = None
    for option in options:
        if isinstance(option, bytes):
            option = option.decode()
        name, sep, value = option.partition("=")
        if name == "no-renames":
            enabled = False
        elif name == "find-renames":
            enabled = True
            if sep:
                digits = value.rstrip("%").strip()
                score = _parse_similarity(digits)
                if score is None:
                    raise ValueError(f"invalid rename similarity: {option!r}")
                threshold = score
    return RenameOverrides(enabled=enabled, threshold=threshold)


class MergeConflict(Exception):
    """Raised when a merge conflict occurs."""

    def __init__(self, path: bytes, message: str) -> None:
        """Initialize MergeConflict.

        Args:
          path: Path to the conflicted file
          message: Conflict description
        """
        self.path = path
        super().__init__(f"Merge conflict in {path!r}: {message}")


@dataclass(frozen=True)
class MergeConflictInfo:
    """Details of a single merge conflict.

    The (mode, sha) tuples describe the three sides of the conflict so callers
    can populate index stages 1 (ancestor), 2 (ours) and 3 (theirs). Any side
    may be ``(None, None)`` when that side is absent (add/add without a common
    ancestor, delete/modify, etc.).
    """

    path: bytes
    ancestor: tuple[int | None, ObjectID | None]
    ours: tuple[int | None, ObjectID | None]
    theirs: tuple[int | None, ObjectID | None]


def _can_merge_lines(
    base_lines: Sequence[bytes], a_lines: Sequence[bytes], b_lines: Sequence[bytes]
) -> bool:
    """Check if lines can be merged without conflict."""
    # If one side is unchanged, we can take the other side
    if base_lines == a_lines:
        return True
    elif base_lines == b_lines:
        return True
    else:
        # For now, treat any difference as a conflict
        # A more sophisticated algorithm would check for non-overlapping changes
        return False


if merge3 is not None:

    def _merge3_to_bytes(
        m: "merge3.Merge3[bytes]",
        ours_label: bytes = b"ours",
        theirs_label: bytes = b"theirs",
    ) -> tuple[bytes, bool]:
        """Convert merge3 result to bytes with conflict markers.

        Args:
            m: Merge3 object
            ours_label: Label for the ``<<<<<<<`` marker
            theirs_label: Label for the ``>>>>>>>`` marker

        Returns:
            Tuple of (merged_content, had_conflicts)
        """
        result: list[bytes] = []
        had_conflicts = False
        for group in m.merge_groups():
            match group[0]:
                case "unchanged" | "a" | "b" | "same":
                    result.extend(group[1])
                case "conflict":
                    # Check if this is a real conflict or just different changes
                    base_lines, a_lines, b_lines = group[1], group[2], group[3]

                    # Try to merge line by line
                    if _can_merge_lines(base_lines, a_lines, b_lines):
                        merged_lines = _merge_lines(base_lines, a_lines, b_lines)
                        result.extend(merged_lines)
                    else:
                        # Real conflict - add conflict markers
                        had_conflicts = True
                        result.append(b"<<<<<<< " + ours_label + b"\n")
                        result.extend(a_lines)
                        result.append(b"=======\n")
                        result.extend(b_lines)
                        result.append(b">>>>>>> " + theirs_label + b"\n")
                case _:
                    raise ValueError(f"Unexpected merge3 group type {group[0]!r}")

        return b"".join(result), had_conflicts


def _merge_lines(
    base_lines: Sequence[bytes], a_lines: Sequence[bytes], b_lines: Sequence[bytes]
) -> Sequence[bytes]:
    """Merge lines when possible."""
    if base_lines == a_lines:
        return b_lines
    elif base_lines == b_lines:
        return a_lines
    else:
        # This shouldn't happen if _can_merge_lines returned True
        return a_lines


def merge_blobs(
    base_blob: Blob | None,
    ours_blob: Blob | None,
    theirs_blob: Blob | None,
    path: bytes | None = None,
    gitattributes: GitAttributes | None = None,
    config: Config | None = None,
    ours_label: bytes = b"ours",
    theirs_label: bytes = b"theirs",
) -> tuple[bytes, bool]:
    """Perform three-way merge on blob contents.

    Args:
        base_blob: Common ancestor blob (can be None)
        ours_blob: Our version of the blob (can be None)
        theirs_blob: Their version of the blob (can be None)
        path: Optional path of the file being merged
        gitattributes: Optional GitAttributes object for checking merge drivers
        config: Optional Config object for loading merge driver configuration
        ours_label: Label for the ``<<<<<<<`` conflict marker
        theirs_label: Label for the ``>>>>>>>`` conflict marker

    Returns:
        Tuple of (merged_content, had_conflicts)
    """
    # Check for merge driver
    merge_driver_name = None
    if path and gitattributes:
        attrs = gitattributes.match_path(path)
        merge_value = attrs.get(b"merge")
        if merge_value and isinstance(merge_value, bytes) and merge_value != b"text":
            merge_driver_name = merge_value.decode("utf-8", errors="replace")

    # Use merge driver if found
    if merge_driver_name:
        registry = get_merge_driver_registry(config)
        driver = registry.get_driver(merge_driver_name)
        if driver:
            # Get content from blobs
            base_content = base_blob.data if base_blob else b""
            ours_content = ours_blob.data if ours_blob else b""
            theirs_content = theirs_blob.data if theirs_blob else b""

            # Use merge driver
            merged_content, success = driver.merge(
                ancestor=base_content,
                ours=ours_content,
                theirs=theirs_content,
                path=path.decode("utf-8", errors="replace") if path else None,
                marker_size=7,
            )
            # Convert success (no conflicts) to had_conflicts (conflicts occurred)
            had_conflicts = not success
            return merged_content, had_conflicts

    # Fall back to default merge behavior
    # Handle deletion cases
    if ours_blob is None and theirs_blob is None:
        return b"", False

    if base_blob is None:
        # No common ancestor
        if ours_blob is None:
            assert theirs_blob is not None
            return theirs_blob.data, False
        elif theirs_blob is None:
            return ours_blob.data, False
        elif ours_blob.data == theirs_blob.data:
            return ours_blob.data, False
        else:
            # Both added different content - conflict
            m = make_merge3(
                [],
                ours_blob.data.splitlines(True),
                theirs_blob.data.splitlines(True),
            )
            merged_content, _ = _merge3_to_bytes(
                m, ours_label=ours_label, theirs_label=theirs_label
            )
            return merged_content, True

    # Get content for each version
    base_content = base_blob.data if base_blob else b""
    ours_content = ours_blob.data if ours_blob else b""
    theirs_content = theirs_blob.data if theirs_blob else b""

    # Check if either side deleted
    if ours_blob is None or theirs_blob is None:
        if ours_blob is None and theirs_blob is None:
            return b"", False
        elif ours_blob is None:
            # We deleted, check if they modified
            if base_content == theirs_content:
                return b"", False  # They didn't modify, accept deletion
            else:
                # Conflict: we deleted, they modified
                m = make_merge3(
                    base_content.splitlines(True),
                    [],
                    theirs_content.splitlines(True),
                )
                merged_content, _ = _merge3_to_bytes(
                    m, ours_label=ours_label, theirs_label=theirs_label
                )
                return merged_content, True
        else:
            # They deleted, check if we modified
            if base_content == ours_content:
                return b"", False  # We didn't modify, accept deletion
            else:
                # Conflict: they deleted, we modified
                m = make_merge3(
                    base_content.splitlines(True),
                    ours_content.splitlines(True),
                    [],
                )
                merged_content, _ = _merge3_to_bytes(
                    m, ours_label=ours_label, theirs_label=theirs_label
                )
                return merged_content, True

    # Both sides exist, check if merge is needed
    if ours_content == theirs_content:
        return ours_content, False
    elif base_content == ours_content:
        return theirs_content, False
    elif base_content == theirs_content:
        return ours_content, False

    # Perform three-way merge
    m = make_merge3(
        base_content.splitlines(True),
        ours_content.splitlines(True),
        theirs_content.splitlines(True),
    )

    # Check for conflicts and generate merged content
    return _merge3_to_bytes(m, ours_label=ours_label, theirs_label=theirs_label)


def _flatten_tree(
    object_store: BaseObjectStore, tree: Tree, prefix: bytes = b""
) -> dict[bytes, tuple[int, ObjectID]]:
    """Return the recursive contents of a tree as ``{full path: (mode, sha)}``.

    Args:
        object_store: Object store to read subtrees from
        tree: Tree to flatten
        prefix: Path of the tree within the repository

    Returns:
        Mapping of full paths to ``(mode, sha)``; empty directories are not
        represented, as git does not store them
    """
    result: dict[bytes, tuple[int, ObjectID]] = {}
    for entry in tree.items():
        assert entry.path is not None
        path = prefix + entry.path if not prefix else prefix + b"/" + entry.path
        if stat.S_ISDIR(entry.mode):
            result.update(
                _flatten_tree(object_store, _load_tree(object_store, entry.sha), path)
            )
        else:
            result[path] = (entry.mode, entry.sha)
    return result


def _load_tree(object_store: BaseObjectStore, sha: ObjectID) -> Tree:
    """Load a tree object, checking its type.

    Args:
        object_store: Object store to read from
        sha: SHA of the tree

    Returns:
        The tree

    Raises:
        TypeError: If the object is not a tree
    """
    obj = object_store[sha]
    if not is_tree(obj):
        raise TypeError(f"Expected tree for {sha!r}, got {obj.type_name.decode()}")
    assert isinstance(obj, Tree)
    return obj


def _build_tree(
    object_store: BaseObjectStore, entries: dict[bytes, tuple[int, ObjectID]]
) -> Tree:
    """Build a tree, and any subtrees it needs, from full paths.

    Args:
        object_store: Object store to add the new trees to
        entries: Mapping of full paths to ``(mode, sha)``

    Returns:
        The root tree; empty directories are not created
    """

    def build(names: dict[bytes, Any]) -> Tree:
        tree = Tree()
        for name in sorted(names):
            value = names[name]
            if isinstance(value, dict):
                subtree = build(value)
                object_store.add_object(subtree)
                tree.add(name, 0o040000, subtree.id)
            else:
                tree.add(name, value[0], value[1])
        return tree

    root: dict[bytes, Any] = {}
    for path, value in entries.items():
        parts = path.split(b"/")
        node = root
        for part in parts[:-1]:
            child = node.setdefault(part, {})
            if not isinstance(child, dict):
                raise ValueError(f"{path!r} is both a file and a directory")
            node = child
        node[parts[-1]] = value
    tree = build(root)
    object_store.add_object(tree)
    return tree


@dataclass
class _RenamePlan:
    """How renames found on either side of a merge are to be applied.

    A rename that is followed is folded back onto the name it had in the base:
    the side that moved the file gets a tree where the file sits at its old
    path again, so the ordinary three-way merge can merge the two sides' changes
    to it. ``followed`` maps old paths to new paths for every rename that is
    followed, and the result of the merge is moved back through it.
    """

    store: BaseObjectStore
    # old path -> new path, for renames that are followed
    followed: dict[bytes, bytes]
    # new path -> old path, for folding one side back onto base names
    ours_moves: dict[bytes, bytes]
    theirs_moves: dict[bytes, bytes]
    # old path -> mode to use for the folded entry, when only one side changed
    # the mode and the other did not
    ours_modes: dict[bytes, int] = field(default_factory=dict)
    theirs_modes: dict[bytes, int] = field(default_factory=dict)
    # Conflicts the merge itself cannot see, because neither side is folded:
    # a file that moved to two names, and a file that moved where the other
    # side deleted it.
    conflicts: list[MergeConflictInfo] = field(default_factory=list)

    def folded(
        self,
        tree: Tree,
        moves: dict[bytes, bytes],
        modes: dict[bytes, int],
    ) -> Tree:
        """Return a copy of a tree with renamed entries moved back to base names.

        Args:
            tree: Tree to copy
            moves: Mapping of new path to old path
            modes: Mapping of old path to a mode to write for the moved entry

        Returns:
            The rewritten tree, or ``tree`` itself if nothing moves
        """
        if not moves and not modes:
            return tree
        entries = _flatten_tree(self.store, tree)
        changed = False
        for new, old in moves.items():
            if new not in entries:
                continue
            mode, sha = entries.pop(new)
            entries[old] = (modes.get(old, mode), sha)
            changed = True
        for old, mode in modes.items():
            if old in entries and entries[old][0] != mode:
                entries[old] = (mode, entries[old][1])
                changed = True
        if not changed:
            return tree
        return _build_tree(self.store, entries)

    def unfold(self, tree: Tree) -> Tree:
        """Move merged entries from base names back to the names they moved to.

        Args:
            tree: Merged tree

        Returns:
            The rewritten tree, or ``tree`` itself if nothing moves
        """
        if not self.followed:
            return tree
        entries = _flatten_tree(self.store, tree)
        for old, new in self.followed.items():
            if old not in entries:
                continue
            if new in entries:
                # Cannot happen for a rename that was followed, but losing the
                # entry here would lose content, so leave it alone.
                continue
            entries[new] = entries.pop(old)
        return _build_tree(self.store, entries)

    def translated(self, path: bytes) -> bytes:
        """Return the name a path found in a folded tree has after unfolding."""
        return self.followed.get(path, path)


class Merger:
    """Handles git merge operations."""

    def __init__(
        self,
        object_store: BaseObjectStore,
        gitattributes: GitAttributes | None = None,
        config: Config | None = None,
        ours_label: bytes = b"ours",
        theirs_label: bytes = b"theirs",
        renames: RenameOptions | RenameOverrides | None = None,
    ) -> None:
        """Initialize merger.

        Args:
            object_store: Object store to read objects from
            gitattributes: Optional GitAttributes object for checking merge drivers
            config: Optional Config object for loading merge driver configuration
            ours_label: Label for the ``<<<<<<<`` conflict marker
            theirs_label: Label for the ``>>>>>>>`` conflict marker
            renames: Rename settings to use instead of the ones from
                ``config``. A :class:`RenameOptions` is used as given, a
                :class:`RenameOverrides` is applied on top of the configuration.
        """
        self.object_store = object_store
        self.gitattributes = gitattributes
        self.config = config
        self.ours_label = ours_label
        self.theirs_label = theirs_label
        if isinstance(renames, RenameOverrides):
            self.renames = renames.apply(RenameOptions.from_config(config))
        elif renames is None:
            self.renames = RenameOptions.from_config(config)
        else:
            self.renames = renames
        self.conflict_info: dict[bytes, MergeConflictInfo] = {}

    def merge_blobs(
        self,
        base_blob: Blob | None,
        ours_blob: Blob | None,
        theirs_blob: Blob | None,
        path: bytes | None = None,
    ) -> tuple[bytes, bool]:
        """Perform three-way merge on blob contents.

        Args:
            base_blob: Common ancestor blob (can be None)
            ours_blob: Our version of the blob (can be None)
            theirs_blob: Their version of the blob (can be None)
            path: Optional path of the file being merged

        Returns:
            Tuple of (merged_content, had_conflicts)
        """
        return merge_blobs(
            base_blob,
            ours_blob,
            theirs_blob,
            path,
            self.gitattributes,
            self.config,
            ours_label=self.ours_label,
            theirs_label=self.theirs_label,
        )

    def merge_trees(
        self, base_tree: Tree | None, ours_tree: Tree, theirs_tree: Tree
    ) -> tuple[Tree, list[bytes]]:
        """Perform three-way merge on trees.

        Recurses into subtrees so that non-overlapping changes on different
        sides of a directory are merged rather than reported as a directory
        conflict.

        Files that one side renamed and the other side changed are followed:
        the changes are merged into the file under the name it was renamed to,
        as git does by default. Set ``renames`` to a disabled
        :class:`RenameOptions`, or ``merge.renames = false``, to merge on paths
        alone.

        Args:
            base_tree: Common ancestor tree (can be None for no common ancestor)
            ours_tree: Our version of the tree
            theirs_tree: Their version of the tree

        Returns:
            tuple of (merged_tree, list_of_conflicted_paths)

        After the call, ``conflict_info`` describes this merge alone; a merger
        reused for another merge starts each one clean.
        """
        # ``conflict_info`` describes this merge and no other, so a merger used
        # for more than one starts each one clean.
        self.conflict_info = {}
        if not self.renames.enabled or base_tree is None:
            return self._merge_trees(base_tree, ours_tree, theirs_tree, b"")
        plan = self._rename_plan(base_tree, ours_tree, theirs_tree)
        if plan is None:
            return self._merge_trees(base_tree, ours_tree, theirs_tree, b"")
        return self._merge_trees_with_renames(plan, base_tree, ours_tree, theirs_tree)

    def _detect_renames(self, base_tree: Tree, side_tree: Tree) -> dict[bytes, bytes]:
        """Find the files one side renamed.

        Args:
            base_tree: Common ancestor tree
            side_tree: One side of the merge

        Returns:
            Mapping of old path to new path for every rename detected
        """
        detector = RenameDetector(
            self.object_store,
            rename_threshold=self.renames.threshold,
            max_files=self.renames.limit,
            find_copies_harder=False,
        )
        renames = {}
        for change in detector.changes_with_renames(base_tree.id, side_tree.id):
            if change.type != CHANGE_RENAME:
                continue
            if change.old is None or change.new is None:
                continue
            assert change.old.path is not None and change.new.path is not None
            renames[change.old.path] = change.new.path
        return renames

    def _rename_plan(
        self, base_tree: Tree, ours_tree: Tree, theirs_tree: Tree
    ) -> _RenamePlan | None:
        """Work out which renames to follow and how to fold the two sides.

        A rename is followed when the name it moved to is free on the other
        side, so that the merge sees one file that both sides changed. When the
        other side has its own claim on that name there is nothing to merge and
        no way to say which name wins, so the rename is left alone and the
        ordinary merge reports the conflict.

        Args:
            base_tree: Common ancestor tree
            ours_tree: Our version of the tree
            theirs_tree: Their version of the tree

        Returns:
            The plan, or None if there is no rename to follow
        """
        ours_renames = self._detect_renames(base_tree, ours_tree)
        theirs_renames = self._detect_renames(base_tree, theirs_tree)
        if not ours_renames and not theirs_renames:
            return None

        ours_entries = _flatten_tree(self.object_store, ours_tree)
        theirs_entries = _flatten_tree(self.object_store, theirs_tree)
        base_entries = _flatten_tree(self.object_store, base_tree)

        followed: dict[bytes, bytes] = {}
        conflicts: list[MergeConflictInfo] = []
        for old in sorted(set(ours_renames) | set(theirs_renames)):
            our_new = ours_renames.get(old)
            their_new = theirs_renames.get(old)
            ancestor = base_entries.get(old, (None, None))
            if our_new is not None and their_new is not None:
                if our_new == their_new:
                    # Both sides moved the file to the same name; merging the
                    # two versions of it is not a conflict in itself.
                    followed[old] = our_new
                    continue
                # Two different names, both of which have to be resolved. The
                # merge keeps both files, since neither side has the old name
                # any more, but it cannot know they are the same file.
                conflicts.append(
                    MergeConflictInfo(
                        path=our_new,
                        ancestor=ancestor,
                        ours=ours_entries.get(our_new, (None, None)),
                        theirs=(None, None),
                    )
                )
                conflicts.append(
                    MergeConflictInfo(
                        path=their_new,
                        ancestor=ancestor,
                        ours=(None, None),
                        theirs=theirs_entries.get(their_new, (None, None)),
                    )
                )
                continue
            if our_new is not None:
                if our_new in theirs_entries:
                    # Their side has its own claim on that name, so there is
                    # nothing to merge; the merge itself reports the conflict.
                    continue
                if old not in theirs_entries:
                    # They deleted the file we renamed. Folding the rename away
                    # would hide the deletion and drop the file, so keep both
                    # names as they are and record the conflict at the new one.
                    conflicts.append(
                        MergeConflictInfo(
                            path=our_new,
                            ancestor=ancestor,
                            ours=ours_entries.get(our_new, (None, None)),
                            theirs=(None, None),
                        )
                    )
                    continue
                followed[old] = our_new
            elif their_new is not None:
                if their_new in ours_entries:
                    continue
                if old not in ours_entries:
                    conflicts.append(
                        MergeConflictInfo(
                            path=their_new,
                            ancestor=ancestor,
                            ours=(None, None),
                            theirs=theirs_entries.get(their_new, (None, None)),
                        )
                    )
                    continue
                followed[old] = their_new

        if not followed and not conflicts:
            return None

        plan = _RenamePlan(
            store=self.object_store,
            followed=followed,
            ours_moves={
                new: old for old, new in followed.items() if old in ours_renames
            },
            theirs_moves={
                new: old for old, new in followed.items() if old in theirs_renames
            },
            conflicts=conflicts,
        )

        # A mode change that comes with a rename is not a conflict of its own:
        # when only one side changed the mode, that side's mode is the one that
        # survives. Write it into the folded copy of the other side so the
        # merge below does not see two different modes for one file.
        for old, new in followed.items():
            base_mode = base_entries.get(old, (None, None))[0]
            our_entry = ours_entries.get(ours_renames.get(old, old))
            their_entry = theirs_entries.get(theirs_renames.get(old, old))
            our_mode = our_entry[0] if our_entry is not None else None
            their_mode = their_entry[0] if their_entry is not None else None
            if our_mode is None or their_mode is None or our_mode == their_mode:
                continue
            if our_mode == base_mode:
                # Theirs changed the mode; put it in our folded copy so the
                # merge does not see two modes for one file.
                plan.ours_modes[old] = their_mode
            elif their_mode == base_mode:
                plan.theirs_modes[old] = our_mode
        return plan

    def _merge_trees_with_renames(
        self,
        plan: _RenamePlan,
        base_tree: Tree,
        ours_tree: Tree,
        theirs_tree: Tree,
    ) -> tuple[Tree, list[bytes]]:
        """Merge two trees whose renames have been folded onto base names.

        Args:
            plan: The plan worked out by :meth:`_rename_plan`
            base_tree: Common ancestor tree
            ours_tree: Our version of the tree
            theirs_tree: Their version of the tree

        Returns:
            tuple of (merged_tree, list_of_conflicted_paths), with conflicted
            paths named as they are after the merge
        """
        ours_n = plan.folded(ours_tree, plan.ours_moves, plan.ours_modes)
        theirs_n = plan.folded(theirs_tree, plan.theirs_moves, plan.theirs_modes)
        merged, conflicts = self._merge_trees(base_tree, ours_n, theirs_n, b"")

        for info in plan.conflicts:
            # Neither of these renames was folded, so the merge kept both files
            # and never saw that they are the same file.
            self._record_conflict(info.path, info.ancestor, info.ours, info.theirs)
            conflicts.append(info.path)

        merged = plan.unfold(merged)
        translated: dict[bytes, None] = {}
        for path in conflicts:
            translated[plan.translated(path)] = None
        conflicts[:] = sorted(translated)
        if self.conflict_info:
            translated_info = {
                plan.translated(path): replace(conflict, path=plan.translated(path))
                for path, conflict in self.conflict_info.items()
            }
            self.conflict_info = translated_info
        return merged, conflicts

    def _load_tree(self, sha: ObjectID) -> Tree:
        obj = self.object_store[sha]
        if not is_tree(obj):
            raise TypeError(f"Expected tree for {sha!r}, got {obj.type_name.decode()}")
        assert isinstance(obj, Tree)
        return obj

    def _record_conflict(
        self,
        path: bytes,
        base: tuple[int | None, ObjectID | None],
        ours: tuple[int | None, ObjectID | None],
        theirs: tuple[int | None, ObjectID | None],
    ) -> None:
        """Record per-path conflict details for later index stage writing."""
        self.conflict_info[path] = MergeConflictInfo(
            path=path, ancestor=base, ours=ours, theirs=theirs
        )

    def _merge_trees(
        self,
        base_tree: Tree | None,
        ours_tree: Tree,
        theirs_tree: Tree,
        prefix: bytes,
    ) -> tuple[Tree, list[bytes]]:
        conflicts: list[bytes] = []
        merged_entries: dict[bytes, tuple[int | None, ObjectID | None]] = {}

        # Collect top-level entries from each tree
        base_entries: dict[bytes, tuple[int, ObjectID]] = {}
        if base_tree is not None:
            for entry in base_tree.items():
                assert entry.path is not None
                base_entries[entry.path] = (entry.mode, entry.sha)

        ours_entries: dict[bytes, tuple[int, ObjectID]] = {}
        for entry in ours_tree.items():
            assert entry.path is not None
            ours_entries[entry.path] = (entry.mode, entry.sha)

        theirs_entries: dict[bytes, tuple[int, ObjectID]] = {}
        for entry in theirs_tree.items():
            assert entry.path is not None
            theirs_entries[entry.path] = (entry.mode, entry.sha)

        all_names = set(base_entries) | set(ours_entries) | set(theirs_entries)

        for name in sorted(all_names):
            path = prefix + name if not prefix else prefix + b"/" + name

            base_mode, base_sha = base_entries.get(name, (None, None))
            ours_mode, ours_sha = ours_entries.get(name, (None, None))
            theirs_mode, theirs_sha = theirs_entries.get(name, (None, None))

            # Handle deletions
            if ours_sha is None and theirs_sha is None:
                continue  # Deleted in both (or never existed)

            # Handle additions (not present in base)
            if base_sha is None:
                if ours_sha == theirs_sha and ours_mode == theirs_mode:
                    # Same addition in both
                    merged_entries[name] = (ours_mode, ours_sha)
                elif ours_sha is None:
                    # Added only in theirs
                    merged_entries[name] = (theirs_mode, theirs_sha)
                elif theirs_sha is None:
                    # Added only in ours
                    merged_entries[name] = (ours_mode, ours_sha)
                elif stat.S_ISDIR(ours_mode or 0) and stat.S_ISDIR(theirs_mode or 0):
                    # Both added a subtree at the same name; recurse to
                    # merge the two subtrees (no common ancestor).
                    ours_sub = self._load_tree(ours_sha)
                    theirs_sub = self._load_tree(theirs_sha)
                    sub_merged, sub_conflicts = self._merge_trees(
                        None, ours_sub, theirs_sub, path
                    )
                    conflicts.extend(sub_conflicts)
                    self.object_store.add_object(sub_merged)
                    merged_entries[name] = (ours_mode, sub_merged.id)
                elif (
                    ours_mode is not None
                    and theirs_mode is not None
                    and not stat.S_ISDIR(ours_mode)
                    and not stat.S_ISDIR(theirs_mode)
                    and not S_ISGITLINK(ours_mode)
                    and not S_ISGITLINK(theirs_mode)
                ):
                    # Both added a blob at the same name with different content.
                    # Merge the blobs without a base so the result carries
                    # conflict markers, which matters when this tree is used as
                    # a virtual merge base in a recursive merge.
                    ours_obj = self.object_store[ours_sha]
                    theirs_obj = self.object_store[theirs_sha]
                    if not is_blob(ours_obj) or not is_blob(theirs_obj):
                        raise TypeError(f"Expected blobs for {path!r}")
                    assert isinstance(ours_obj, Blob)
                    assert isinstance(theirs_obj, Blob)
                    merged_content, had_conflict = self.merge_blobs(
                        None, ours_obj, theirs_obj, path
                    )
                    if had_conflict:
                        conflicts.append(path)
                        self._record_conflict(
                            path,
                            (None, None),
                            (ours_mode, ours_sha),
                            (theirs_mode, theirs_sha),
                        )
                    merged_blob = Blob.from_string(merged_content)
                    self.object_store.add_object(merged_blob)
                    merged_entries[name] = (ours_mode, merged_blob.id)
                else:
                    # Different additions we cannot merge (e.g. file vs.
                    # submodule, or mode mismatch) - conflict; keep ours.
                    conflicts.append(path)
                    self._record_conflict(
                        path,
                        (None, None),
                        (ours_mode, ours_sha),
                        (theirs_mode, theirs_sha),
                    )
                    merged_entries[name] = (ours_mode, ours_sha)
                continue

            # Check for mode conflicts (both sides present with different modes)
            if (
                ours_mode != theirs_mode
                and ours_mode is not None
                and theirs_mode is not None
            ):
                conflicts.append(path)
                self._record_conflict(
                    path,
                    (base_mode, base_sha),
                    (ours_mode, ours_sha),
                    (theirs_mode, theirs_sha),
                )
                # For now, keep ours
                merged_entries[name] = (ours_mode, ours_sha)
                continue

            # Handle modifications
            if ours_sha == theirs_sha:
                # Same modification or no change
                if ours_sha is not None:
                    merged_entries[name] = (ours_mode, ours_sha)
            elif base_sha == ours_sha and theirs_sha is not None:
                # Only theirs modified
                merged_entries[name] = (theirs_mode, theirs_sha)
            elif base_sha == theirs_sha and ours_sha is not None:
                # Only ours modified
                merged_entries[name] = (ours_mode, ours_sha)
            elif ours_sha is None:
                # We deleted
                if base_sha == theirs_sha:
                    # They didn't modify, accept deletion
                    pass
                else:
                    # They modified, we deleted - conflict
                    conflicts.append(path)
                    self._record_conflict(
                        path,
                        (base_mode, base_sha),
                        (None, None),
                        (theirs_mode, theirs_sha),
                    )
            elif theirs_sha is None:
                # They deleted
                if base_sha == ours_sha:
                    # We didn't modify, accept deletion
                    pass
                else:
                    # We modified, they deleted - conflict
                    conflicts.append(path)
                    self._record_conflict(
                        path,
                        (base_mode, base_sha),
                        (ours_mode, ours_sha),
                        (None, None),
                    )
                    merged_entries[name] = (ours_mode, ours_sha)
            else:
                # Both modified differently
                if S_ISGITLINK(ours_mode or 0) or S_ISGITLINK(theirs_mode or 0):
                    # Submodule conflict - can't merge submodule contents
                    conflicts.append(path)
                    self._record_conflict(
                        path,
                        (base_mode, base_sha),
                        (ours_mode, ours_sha),
                        (theirs_mode, theirs_sha),
                    )
                    merged_entries[name] = (ours_mode, ours_sha)
                elif stat.S_ISDIR(ours_mode or 0) and stat.S_ISDIR(theirs_mode or 0):
                    # Both sides are subtrees modified differently: recurse
                    # so non-overlapping changes inside the directory can
                    # merge cleanly.
                    base_sub = (
                        self._load_tree(base_sha)
                        if base_sha is not None and stat.S_ISDIR(base_mode or 0)
                        else None
                    )
                    ours_sub = self._load_tree(ours_sha)
                    theirs_sub = self._load_tree(theirs_sha)
                    sub_merged, sub_conflicts = self._merge_trees(
                        base_sub, ours_sub, theirs_sub, path
                    )
                    conflicts.extend(sub_conflicts)
                    self.object_store.add_object(sub_merged)
                    merged_entries[name] = (ours_mode, sub_merged.id)
                elif stat.S_ISDIR(ours_mode or 0) or stat.S_ISDIR(theirs_mode or 0):
                    # File/directory type transition on one side - conflict.
                    conflicts.append(path)
                    self._record_conflict(
                        path,
                        (base_mode, base_sha),
                        (ours_mode, ours_sha),
                        (theirs_mode, theirs_sha),
                    )
                    merged_entries[name] = (ours_mode, ours_sha)
                else:
                    # Try to merge blobs
                    base_blob = None
                    if base_sha:
                        base_obj = self.object_store[base_sha]
                        if is_blob(base_obj):
                            base_blob = base_obj
                        else:
                            raise TypeError(
                                f"Expected blob for {path!r}, got {base_obj.type_name.decode()}"
                            )

                    ours_obj = self.object_store[ours_sha]
                    if is_blob(ours_obj):
                        ours_blob = ours_obj
                    else:
                        raise TypeError(
                            f"Expected blob for {path!r}, got {ours_obj.type_name.decode()}"
                        )

                    theirs_obj = self.object_store[theirs_sha]
                    if is_blob(theirs_obj):
                        theirs_blob = theirs_obj
                    else:
                        raise TypeError(
                            f"Expected blob for {path!r}, got {theirs_obj.type_name.decode()}"
                        )

                    assert isinstance(base_blob, Blob) or base_blob is None
                    assert isinstance(ours_blob, Blob)
                    assert isinstance(theirs_blob, Blob)
                    merged_content, had_conflict = self.merge_blobs(
                        base_blob, ours_blob, theirs_blob, path
                    )

                    if had_conflict:
                        conflicts.append(path)
                        self._record_conflict(
                            path,
                            (base_mode, base_sha),
                            (ours_mode, ours_sha),
                            (theirs_mode, theirs_sha),
                        )

                    # Store merged blob
                    merged_blob = Blob.from_string(merged_content)
                    self.object_store.add_object(merged_blob)
                    merged_entries[name] = (ours_mode or theirs_mode, merged_blob.id)

        # Build merged tree
        merged_tree = Tree()
        for name, (mode, sha) in sorted(merged_entries.items()):
            if mode is not None and sha is not None:
                merged_tree.add(name, mode, sha)

        return merged_tree, conflicts


def _create_virtual_commit(
    object_store: BaseObjectStore,
    tree: Tree,
    parents: list[ObjectID],
    message: bytes = b"Virtual merge base",
) -> Commit:
    """Create a virtual commit object for recursive merging.

    Args:
        object_store: Object store to add the commit to
        tree: Tree object for the commit
        parents: List of parent commit IDs
        message: Commit message

    Returns:
        The created Commit object
    """
    # Add the tree to the object store
    object_store.add_object(tree)

    # Create a virtual commit
    commit = Commit()
    commit.tree = tree.id
    commit.parents = parents
    commit.author = b"Dulwich Recursive Merge <dulwich@example.com>"
    commit.committer = commit.author
    commit.commit_time = 0
    commit.author_time = 0
    commit.commit_timezone = 0
    commit.author_timezone = 0
    commit.encoding = b"UTF-8"
    commit.message = message

    # Add the commit to the object store
    object_store.add_object(commit)

    return commit


def recursive_merge(
    object_store: BaseObjectStore,
    merge_bases: list[ObjectID],
    ours_commit: Commit,
    theirs_commit: Commit,
    gitattributes: GitAttributes | None = None,
    config: Config | None = None,
    merger: "Merger | None" = None,
    ours_label: bytes = b"ours",
    theirs_label: bytes = b"theirs",
    renames: RenameOptions | RenameOverrides | None = None,
) -> tuple[Tree, list[bytes]]:
    """Perform a recursive merge with multiple merge bases.

    This implements Git's recursive merge strategy, which handles cases where
    there are multiple common ancestors (criss-cross merges). The algorithm:

    1. If there's 0 or 1 merge base, perform a simple three-way merge
    2. If there are multiple merge bases, merge them recursively to create
       a virtual merge base, then use that for the final three-way merge

    Args:
        object_store: Object store to read/write objects
        merge_bases: List of merge base commit IDs
        ours_commit: Our commit
        theirs_commit: Their commit
        gitattributes: Optional GitAttributes object for checking merge drivers
        config: Optional Config object for loading merge driver configuration
        merger: Optional Merger instance used for the final three-way merge.
            After the call, its ``conflict_info`` maps each conflicted path to
            a :class:`MergeConflictInfo` describing the ancestor/ours/theirs
            (mode, sha) triples, which callers need to write index stages
            1/2/3. Intermediate virtual-base merges use their own Merger and
            do not populate this instance's ``conflict_info``.
        ours_label: Label for the ``<<<<<<<`` conflict marker (ignored if
            ``merger`` is provided)
        theirs_label: Label for the ``>>>>>>>`` conflict marker (ignored if
            ``merger`` is provided)
        renames: Rename settings; see :class:`RenameOptions`. The merges that
            build a virtual merge base have no common ancestor of their own and
            so never follow renames; only the final merge does.

    Returns:
        tuple of (merged_tree, list_of_conflicted_paths)
    """
    if not merge_bases:
        # No common ancestor - use None as base
        return three_way_merge(
            object_store,
            None,
            ours_commit,
            theirs_commit,
            gitattributes,
            config,
            merger=merger,
            ours_label=ours_label,
            theirs_label=theirs_label,
            renames=renames,
        )
    elif len(merge_bases) == 1:
        # Single merge base - simple three-way merge
        base_commit_obj = object_store[merge_bases[0]]
        if not isinstance(base_commit_obj, Commit):
            raise TypeError(
                f"Expected commit, got {base_commit_obj.type_name.decode()}"
            )
        return three_way_merge(
            object_store,
            base_commit_obj,
            ours_commit,
            theirs_commit,
            gitattributes,
            config,
            merger=merger,
            ours_label=ours_label,
            theirs_label=theirs_label,
            renames=renames,
        )
    else:
        # Multiple merge bases - need to create a virtual merge base
        # Start by merging the first two bases
        virtual_base_id = merge_bases[0]
        virtual_commit_obj = object_store[virtual_base_id]
        if not isinstance(virtual_commit_obj, Commit):
            raise TypeError(
                f"Expected commit, got {virtual_commit_obj.type_name.decode()}"
            )

        # Recursively merge each additional base
        for next_base_id in merge_bases[1:]:
            next_base_obj = object_store[next_base_id]
            if not isinstance(next_base_obj, Commit):
                raise TypeError(
                    f"Expected commit, got {next_base_obj.type_name.decode()}"
                )

            # Find merge base of these two bases
            # Import here to avoid circular dependency

            # We need access to the repo for find_merge_base
            # For now, we'll perform a simple three-way merge without recursion
            # between the two virtual commits
            # A proper implementation would require passing the repo object

            # Perform three-way merge of the two bases (using None as their base)
            merged_tree, _conflicts = three_way_merge(
                object_store,
                None,  # No common ancestor for virtual merge bases
                virtual_commit_obj,
                next_base_obj,
                gitattributes,
                config,
            )

            # Create a virtual commit with this merged tree
            virtual_commit_obj = _create_virtual_commit(
                object_store,
                merged_tree,
                [virtual_base_id, next_base_id],
            )
            virtual_base_id = virtual_commit_obj.id

        # Now use the virtual merge base for the final merge
        return three_way_merge(
            object_store,
            virtual_commit_obj,
            ours_commit,
            theirs_commit,
            gitattributes,
            config,
            merger=merger,
            ours_label=ours_label,
            theirs_label=theirs_label,
            renames=renames,
        )


def three_way_merge(
    object_store: BaseObjectStore,
    base_commit: Commit | None,
    ours_commit: Commit,
    theirs_commit: Commit,
    gitattributes: GitAttributes | None = None,
    config: Config | None = None,
    merger: "Merger | None" = None,
    ours_label: bytes = b"ours",
    theirs_label: bytes = b"theirs",
    renames: RenameOptions | RenameOverrides | None = None,
) -> tuple[Tree, list[bytes]]:
    """Perform a three-way merge between commits.

    Args:
        object_store: Object store to read/write objects
        base_commit: Common ancestor commit (None if no common ancestor)
        ours_commit: Our commit
        theirs_commit: Their commit
        gitattributes: Optional GitAttributes object for checking merge drivers
        config: Optional Config object for loading merge driver configuration
        merger: Optional Merger instance to reuse. If provided, its
            ``conflict_info`` will contain per-path conflict details after
            the call and ``gitattributes``/``config``/labels are ignored.
        ours_label: Label for the ``<<<<<<<`` conflict marker
        theirs_label: Label for the ``>>>>>>>`` conflict marker
        renames: Rename settings; see :class:`RenameOptions`. Ignored if
            ``merger`` is provided. Files that one side renamed and the other
            changed are followed by default.

    Returns:
        tuple of (merged_tree, list_of_conflicted_paths)
    """
    if merger is None:
        merger = Merger(
            object_store,
            gitattributes,
            config,
            ours_label=ours_label,
            theirs_label=theirs_label,
            renames=renames,
        )

    base_tree = None
    if base_commit:
        base_obj = object_store[base_commit.tree]
        if is_tree(base_obj):
            base_tree = base_obj
        else:
            raise TypeError(f"Expected tree, got {base_obj.type_name.decode()}")

    ours_obj = object_store[ours_commit.tree]
    if is_tree(ours_obj):
        ours_tree = ours_obj
    else:
        raise TypeError(f"Expected tree, got {ours_obj.type_name.decode()}")

    theirs_obj = object_store[theirs_commit.tree]
    if is_tree(theirs_obj):
        theirs_tree = theirs_obj
    else:
        raise TypeError(f"Expected tree, got {theirs_obj.type_name.decode()}")

    assert base_tree is None or isinstance(base_tree, Tree)
    assert isinstance(ours_tree, Tree)
    assert isinstance(theirs_tree, Tree)
    return merger.merge_trees(base_tree, ours_tree, theirs_tree)


def octopus_merge(
    object_store: BaseObjectStore,
    merge_bases: list[ObjectID],
    head_commit: Commit,
    other_commits: list[Commit],
    gitattributes: GitAttributes | None = None,
    config: Config | None = None,
    renames: RenameOptions | RenameOverrides | None = None,
) -> tuple[Tree, list[bytes]]:
    """Perform an octopus merge of multiple commits.

    The octopus merge strategy merges multiple branches sequentially into a single
    commit with multiple parents. It refuses to proceed if any merge would result
    in conflicts that require manual resolution.

    Args:
        object_store: Object store to read/write objects
        merge_bases: List of common ancestor commit IDs for all commits
        head_commit: Current HEAD commit (ours)
        other_commits: List of commits to merge (theirs)
        gitattributes: Optional GitAttributes object for checking merge drivers
        config: Optional Config object for loading merge driver configuration
        renames: Rename settings for each pairwise merge; see
            :class:`RenameOptions`. Files that one side renamed and another
            changed are followed by default.

    Returns:
        tuple of (merged_tree, list_of_conflicted_paths)
        If any conflicts occur during the sequential merges, the function returns
        early with the conflicts list populated.

    Raises:
        TypeError: If any object is not of the expected type
    """
    if not other_commits:
        raise ValueError("octopus_merge requires at least one commit to merge")

    # Start with the head commit's tree as our current state
    current_commit = head_commit
    merged_tree: Tree = Tree()

    # Merge each commit sequentially
    for i, other_commit in enumerate(other_commits):
        # Find the merge base between current state and the commit we're merging
        # For octopus merges, we use the octopus base for all commits
        if merge_bases:
            base_commit_id = merge_bases[0]
            base_commit = object_store[base_commit_id]
            if not isinstance(base_commit, Commit):
                raise TypeError(f"Expected Commit, got {type(base_commit)}")
        else:
            base_commit = None

        # Perform three-way merge
        merged_tree, conflicts = three_way_merge(
            object_store,
            base_commit,
            current_commit,
            other_commit,
            gitattributes,
            config,
            renames=renames,
        )

        # Octopus merge refuses to proceed if there are conflicts
        if conflicts:
            return merged_tree, conflicts

        # Add merged tree to object store
        object_store.add_object(merged_tree)

        # Create a temporary commit object with the merged tree for the next iteration
        # This allows us to continue merging additional commits
        if i < len(other_commits) - 1:
            temp_commit = Commit()
            temp_commit.tree = merged_tree.id
            # For intermediate merges, we use the same parent as current
            temp_commit.parents = (
                current_commit.parents
                if current_commit.parents
                else [current_commit.id]
            )
            # Set minimal required commit fields
            temp_commit.author = current_commit.author
            temp_commit.committer = current_commit.committer
            temp_commit.author_time = current_commit.author_time
            temp_commit.commit_time = current_commit.commit_time
            temp_commit.author_timezone = current_commit.author_timezone
            temp_commit.commit_timezone = current_commit.commit_timezone
            temp_commit.message = b"Temporary octopus merge commit"
            object_store.add_object(temp_commit)
            current_commit = temp_commit

    return merged_tree, []
