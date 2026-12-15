"""
Abstract base classes defining standard interfaces for all extractors and indexers.
Follows the Strategy and Template Method design patterns for clean extensibility.
"""

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional
from pathlib import Path


def resolve_keyframe_path(
    file_path: str,
    video_id: str,
    keyframes_dir: str = "data/keyframes"
) -> str:
    """
    Resolves a keyframe image path portably across Windows and POSIX/Colab environments.
    Returns file_path directly if it exists on disk; otherwise falls back to
    `<keyframes_dir>/<video_id>/<filename>`.
    """
    if file_path and Path(file_path).exists():
        return file_path

    fname = str(file_path or "").replace("\\", "/").rstrip("/").split("/")[-1]
    if fname:
        fallback = Path(keyframes_dir) / video_id / fname
        if fallback.exists():
            return str(fallback)
        return str(fallback)
    return file_path


def list_target_video_ids(
    db: Any,
    video_dir: Optional[str] = None,
    from_db: bool = False,
    batches: Optional[str] = None,
    limit: Optional[int] = None,
) -> List[str]:
    """
    Collects sorted video IDs from either MetadataDB (--from-db, requiring no raw videos)
    or a local video directory, with optional comma-separated batch filtering and limit.
    """
    if from_db:
        video_ids = sorted(str(v["video_id"]) for v in db.get_videos() if v.get("video_id"))
    elif video_dir:
        v_dir = Path(video_dir)
        if not v_dir.exists() or not v_dir.is_dir():
            raise FileNotFoundError(f"Specified video directory does not exist: {v_dir}")
        video_ids = sorted(
            f.stem for f in v_dir.iterdir()
            if f.suffix.lower() in [".mp4", ".mkv", ".avi"] and not f.name.startswith(".")
        )
    else:
        video_ids = []

    if batches:
        allowed = {b.strip().upper() for b in batches.split(",") if b.strip()}
        if allowed:
            video_ids = [
                vid for vid in video_ids
                if vid.split("_")[0].upper() in allowed
            ]

    if limit is not None and limit > 0:
        video_ids = video_ids[:limit]

    return video_ids


class BaseExtractor(ABC):
    """
    Abstract interface for feature extraction modules.
    Every extractor takes a video file path (or extracted artifacts)
    and produces a structured list of domain records.
    """

    def __init__(self, config: Dict[str, Any]):
        self.config = config

    @abstractmethod
    def extract(self, video_path: str, **kwargs) -> List[Any]:
        """
        Executes the extraction process on a given video.

        Args:
            video_path: Absolute or relative path to the input video file.
            **kwargs: Optional execution parameters.

        Returns:
            A list of typed records (e.g., ShotRecord, KeyframeRecord, SpeechRecord).
        """
        pass

    @abstractmethod
    def is_already_processed(self, video_id: str) -> bool:
        """
        Checks whether the given video has already been processed and saved to database.
        Crucial for resuming interrupted pipelines without re-computing from scratch.

        Args:
            video_id: Unique identifier of the video.

        Returns:
            True if already processed, False otherwise.
        """
        pass


class BaseIndexer(ABC):
    """
    Abstract interface for database and vector index managers.
    Handles indexing records and executing low-latency retrieval.
    """

    def __init__(self, config: Dict[str, Any]):
        self.config = config

    @abstractmethod
    def add(self, records: List[Any], **kwargs) -> None:
        """
        Appends a list of structured records to the underlying index or database.

        Args:
            records: List of typed records to index.
            **kwargs: Extra parameters (e.g., embeddings tensor).
        """
        pass

    @abstractmethod
    def search(self, query: str, top_k: int = 50, **kwargs) -> List[Any]:
        """
        Searches the index for candidates matching the query string.

        Args:
            query: User search query.
            top_k: Number of highest-ranking results to return.

        Returns:
            List of candidate matches with similarity scores.
        """
        pass

    @abstractmethod
    def save(self, output_path: str) -> None:
        """Persists the index to disk."""
        pass

    @abstractmethod
    def load(self, index_path: str) -> None:
        """Loads the pre-built index from disk."""
        pass
