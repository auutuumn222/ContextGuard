import re
from itertools import combinations
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]


def test_phase_directories_and_files_have_disjoint_owners():
    rows = re.findall(r"^\| (Phase 1[A-C]) \| (.+) \|$", (ROOT / "AGENTS.md").read_text(encoding="utf-8"), re.M)
    owners = {
        phase: [PurePosixPath(path) for path in re.findall(r"`([^`]+)`", paths)]
        for phase, paths in rows
    }
    assert set(owners) == {"Phase 1A", "Phase 1B", "Phase 1C"}
    assert [len(owners[phase]) for phase in sorted(owners)] == [4, 6, 7]
    for paths in owners.values():
        for path in paths:
            target = ROOT / path
            assert target.is_file() if path.suffix == ".md" else target.is_dir()
    for left_phase, right_phase in combinations(owners, 2):
        for left in owners[left_phase]:
            for right in owners[right_phase]:
                assert not left.is_relative_to(right) and not right.is_relative_to(left)
