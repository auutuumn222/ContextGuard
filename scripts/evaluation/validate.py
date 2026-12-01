"""Validate the immutable knowledge and benchmark assets."""
from pathlib import Path

from contextguard.evaluation.dataset import Dataset

if __name__ == "__main__":
    dataset = Dataset(Path(__file__).resolve().parents[2] / "data")
    for name, count in dataset.validate().items():
        print(f"{name}: {count}")
