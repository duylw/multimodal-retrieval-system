"""
Standalone CLI runner for Visual SigLIP2 Feature Extraction (Stage 3).
Extracts dense keyframe and shot-pooled embeddings, persists per-video .npz feature caches,
and manages GPU VRAM lifecycle with fault tolerance.
"""

import argparse
import io
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional
import numpy as np
from loguru import logger

from src.common.base import list_target_video_ids
from src.common.config import ConfigManager
from src.extractors.visual import VisualExtractor
from src.indexers.metadata_db import MetadataDB

# Ensure UTF-8 output encoding on Windows terminals
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")


def parse_args() -> argparse.Namespace:
    """Parses command-line arguments for visual feature extraction runner."""
    parser = argparse.ArgumentParser(
        description="Stage 3 Runner: Visual SigLIP2 Feature Extraction & Per-Video Feature Caching."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--video-id",
        type=str,
        help="Process a single video ID (e.g. L13_V001)."
    )
    group.add_argument(
        "--video-dir",
        type=str,
        help="Process all video files in the specified directory."
    )
    group.add_argument(
        "--from-db",
        action="store_true",
        help="Discover all video IDs directly from metadata.db (no raw .mp4 files needed, ideal for Colab)."
    )
    parser.add_argument(
        "--config",
        type=str,
        default="configs/default_config.yaml",
        help="Path to YAML configuration file."
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Override visual_model.primary_model (e.g. google/siglip2-so400m-patch14-384)."
    )
    parser.add_argument(
        "--features-dir",
        type=str,
        default=None,
        help="Override base features output directory (default: paths.features_dir or data/features)."
    )
    parser.add_argument(
        "--keyframes-dir",
        type=str,
        default=None,
        help="Override keyframes root directory for portable path resolution."
    )
    parser.add_argument(
        "--db-path",
        type=str,
        default=None,
        help="Override metadata.db path."
    )
    parser.add_argument(
        "--batches",
        type=str,
        default=None,
        help="Optional comma-separated batch prefixes to process (e.g. L13,L14)."
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional max number of videos to process in this run."
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force re-extraction and overwrite existing feature cache even if stage completed."
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=None,
        help="Override batch size for visual embedding extraction."
    )
    parser.add_argument(
        "--num-workers",
        type=int,
        default=None,
        help="Override DataLoader worker count."
    )
    return parser.parse_args()


def rollback_visual(feature_cache_path: Path) -> None:
    """Rollback handler: deletes partial feature cache file upon failure."""
    logger.warning(f"[WARNING] Rolling back visual feature cache: {feature_cache_path}...")
    try:
        if feature_cache_path.exists():
            feature_cache_path.unlink()
    except Exception as e:
        logger.error(f"[ERROR] Failed to delete partial feature cache {feature_cache_path}: {e}")


def process_video(
    extractor: VisualExtractor,
    db: MetadataDB,
    video_id: str,
    feature_dir: Path,
    force: bool = False
) -> bool:
    """Processes visual embedding extraction for a single video with pre-flight guard and rollback."""
    feature_cache_path = feature_dir / f"{video_id}.npz"

    # 1. Idempotency Check
    if not force and db.is_stage_completed(video_id, "visual") and feature_cache_path.exists():
        logger.info(f"[SKIP] Visual feature extraction already COMPLETED for {video_id}.")
        return True

    # 2. Pre-flight Dependency Guard: Keyframes stage must be COMPLETED
    if not db.is_stage_completed(video_id, "keyframes"):
        logger.error(
            f"[ERROR] Prerequisite not met: Stage 'keyframes' is not COMPLETED for {video_id}. "
            f"Please run: uv run python -m src.extractors.run_keyframes --video-id {video_id} first."
        )
        db.set_checkpoint(video_id, "visual", "FAILED", error_message="Prerequisite 'keyframes' not completed.")
        return False

    shots = db.get_shots(video_id)
    keyframes = db.get_keyframes(video_id)
    if not keyframes:
        logger.error(f"[ERROR] Zero keyframes found in database for {video_id}.")
        db.set_checkpoint(video_id, "visual", "FAILED", error_message="Zero keyframes found in database.")
        return False

    # 3. Clean slate if forcing
    if force:
        rollback_visual(feature_cache_path)

    # 4. Atomic Execution
    db.set_checkpoint(video_id, "visual", "IN_PROGRESS")
    try:
        embeddings, metadata = extractor.extract_and_pool(video_id, shots, keyframes)
        if len(embeddings) == 0:
            raise ValueError(f"Extracted 0 embeddings for {video_id}.")

        # Save compressed per-video numpy feature cache
        feature_dir.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            feature_cache_path,
            embeddings=embeddings.astype(np.float32),
            metadata_json=json.dumps(metadata)
        )

        db.set_checkpoint(video_id, "visual", "COMPLETED", artifact_count=len(embeddings))
        logger.info(
            f"[DONE] Saved visual feature cache to {feature_cache_path} "
            f"({len(embeddings)} vectors, dim={embeddings.shape[1]})."
        )
        return True
    except KeyboardInterrupt:
        logger.error(f"[INTERRUPT] Visual extraction interrupted by user for {video_id}.")
        rollback_visual(feature_cache_path)
        db.set_checkpoint(video_id, "visual", "FAILED", error_message="Interrupted by user (SIGINT).")
        raise
    except Exception as e:
        logger.error(f"[ERROR] Visual extraction failed for {video_id}: {e}")
        rollback_visual(feature_cache_path)
        db.set_checkpoint(video_id, "visual", "FAILED", error_message=str(e))
        return False


def main() -> int:
    """Main CLI entry point for Stage 3."""
    args = parse_args()
    cfg = ConfigManager(args.config).config
    paths_cfg = cfg.setdefault("paths", {})
    if args.db_path:
        paths_cfg["metadata_db"] = args.db_path
    if args.keyframes_dir:
        paths_cfg["keyframes_dir"] = args.keyframes_dir
    if args.features_dir:
        paths_cfg["features_dir"] = args.features_dir
    if args.model:
        cfg.setdefault("visual_model", {})["primary_model"] = args.model

    db = MetadataDB(paths_cfg.get("metadata_db", "data/metadata.db"))
    extractor = VisualExtractor(config=cfg)
    if args.batch_size is not None:
        extractor.batch_size = args.batch_size
    if args.num_workers is not None:
        extractor.num_workers = args.num_workers

    feature_dir = Path(paths_cfg.get("features_dir", "data/features")) / "visual"
    feature_dir.mkdir(parents=True, exist_ok=True)

    try:
        if args.video_id:
            success = process_video(extractor, db, args.video_id, feature_dir, force=args.force)
            return 0 if success else 1
        else:
            try:
                video_ids = list_target_video_ids(
                    db=db,
                    video_dir=args.video_dir,
                    from_db=args.from_db,
                    batches=args.batches,
                    limit=args.limit,
                )
            except FileNotFoundError as err:
                logger.error(f"[ERROR] {err}")
                return 1

            summary = {"total": len(video_ids), "completed": 0, "skipped": 0, "failed": 0}
            logger.info(
                f"[INFO] Starting batch visual extraction on {len(video_ids)} videos "
                f"(model={extractor.primary_model_name}, batch_size={extractor.batch_size}, "
                f"num_workers={extractor.num_workers}, out={feature_dir})..."
            )

            for idx, video_id in enumerate(video_ids, 1):
                if not args.force and db.is_stage_completed(video_id, "visual"):
                    cache_file = feature_dir / f"{video_id}.npz"
                    if cache_file.exists():
                        logger.info(f"[SKIP] [{idx}/{len(video_ids)}] Visual extraction already COMPLETED for {video_id}.")
                        summary["skipped"] += 1
                        continue

                logger.info(f"[INFO] [{idx}/{len(video_ids)}] Processing '{video_id}'...")
                try:
                    ok = process_video(extractor, db, video_id, feature_dir, force=args.force)
                    if ok:
                        summary["completed"] += 1
                    else:
                        summary["failed"] += 1
                except KeyboardInterrupt:
                    logger.warning("[WARNING] Batch processing aborted by user.")
                    break

            logger.info(
                f"[SUMMARY] Visual Extraction Batch Complete | Total: {summary['total']} | "
                f"Completed: {summary['completed']} | Skipped: {summary['skipped']} | Failed: {summary['failed']}"
            )
            return 0 if summary["failed"] == 0 else 1

    finally:
        # Mandatory GPU VRAM cleanup in finally block
        extractor.safe_unload()


if __name__ == "__main__":
    sys.exit(main())

