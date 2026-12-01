import re
from itertools import combinations
from pathlib import Path, PurePosixPath

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("phase,counts", [(1, [4, 6, 7]), (2, [7, 6, 5]), (3, [5, 4])])
def test_phase_directories_and_files_have_disjoint_owners(phase, counts):
    rows = re.findall(
        rf"^\| (Phase {phase}[A-C]) \| (.+) \|$",
        (ROOT / "AGENTS.md").read_text(encoding="utf-8"), re.M,
    )
    owners = {
        phase: [PurePosixPath(path) for path in re.findall(r"`([^`]+)`", paths)]
        for phase, paths in rows
    }
    assert set(owners) == {f"Phase {phase}{suffix}" for suffix in "ABC"[:len(counts)]}
    assert [len(owners[name]) for name in sorted(owners)] == counts
    for paths in owners.values():
        for path in paths:
            target = ROOT / path
            assert target.is_file() if path.suffix == ".md" else target.is_dir()
    for left_phase, right_phase in combinations(owners, 2):
        for left in owners[left_phase]:
            for right in owners[right_phase]:
                assert not left.is_relative_to(right) and not right.is_relative_to(left)
