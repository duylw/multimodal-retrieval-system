"""
DRES (Distributed Retrieval Evaluation Server) client and payload utilities.
Implements the VBS / AI Challenge REST API v2 specification for Known-Item Search (KIS).
"""

import argparse
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import requests
from loguru import logger

from src.common.types import DRESAnswer, DRESAnswerSet, DRESSubmissionPayload


def format_media_item_name(video_id: str) -> str:
    """
    Format a video identifier for DRES submission by stripping file extensions and whitespace.
    Example: 'L01_V005.mp4' -> 'L01_V005', 'L01_V005' -> 'L01_V005'.
    """
    cleaned = video_id.strip()
    p = Path(cleaned)
    if p.suffix:
        return p.stem
    return cleaned


def seconds_to_ms(seconds: float) -> int:
    """Convert float seconds to integer milliseconds (rounded to nearest int)."""
    return int(round(max(0.0, seconds) * 1000.0))


def create_kis_submission_payload(
    video_id: str,
    start_sec: float,
    end_sec: float,
    collection_name: Optional[str] = None
) -> Dict[str, Any]:
    """
    Build a valid DRES API v2 KIS submission dictionary.
    
    Format:
    {
        "answerSets": [
            {
                "answers": [
                    {
                        "mediaItemName": "<VIDEO_ID>",
                        "mediaItemCollectionName": "<COLLECTION_NAME>",  # optional
                        "start": <TIME_IN_MS>,
                        "end": <TIME_IN_MS>
                    }
                ]
            }
        ]
    }
    """
    clean_id = format_media_item_name(video_id)
    if not clean_id:
        raise ValueError("Video ID cannot be empty.")
    
    start_ms = seconds_to_ms(start_sec)
    end_ms = seconds_to_ms(end_sec)
    
    if start_ms > end_ms:
        raise ValueError(f"start_ms ({start_ms}) must be <= end_ms ({end_ms})")
    
    answer: Dict[str, Any] = {
        "mediaItemName": clean_id,
        "start": start_ms,
        "end": end_ms
    }
    clean_collection = collection_name.strip() if collection_name else ""
    if clean_collection:
        answer["mediaItemCollectionName"] = clean_collection

    return {
        "answerSets": [
            {
                "answers": [answer]
            }
        ]
    }


_QA_DIGITS_RE = re.compile(r"^[0-9]+$")


def validate_qa_digits(answer_text: str) -> str:
    """Validates that a Q&A answer string consists strictly of ASCII digits '0'-'9'."""
    cleaned = str(answer_text or "").strip()
    if not cleaned or not _QA_DIGITS_RE.fullmatch(cleaned):
        raise ValueError("Q&A answer must be a non-empty string containing strictly digits '0'-'9'.")
    return cleaned


def create_qa_submission_payload(
    answer_text: str,
    video_id: Optional[str] = None,
    time_ms: Optional[int] = None,
    qa_format: str = "aic_grounded",
) -> Dict[str, Any]:
    """
    Build a valid DRES API v2 Q&A submission dictionary.

    Formats:
    - aic_grounded: {"answerSets": [{"answers": [{"text": "<ANSWER>-<VIDEO_ID>-<TIME_MS>"}]}]}
    - qa_prefixed:  {"answerSets": [{"answers": [{"text": "QA-<ANSWER>-<VIDEO_ID>-<TIME_MS>"}]}]}
    - plain:        {"answerSets": [{"answers": [{"text": "<ANSWER>"}]}]}
    """
    clean_ans = validate_qa_digits(answer_text)
    fmt = str(qa_format or "aic_grounded").strip().lower()
    if fmt == "plain":
        formatted_text = clean_ans
    elif fmt in ("aic_grounded", "qa_prefixed"):
        clean_id = format_media_item_name(video_id or "")
        if not clean_id:
            raise ValueError("Video ID is required for grounded Q&A submission (<ans>-<vid>-<ms>).")
        if time_ms is None:
            raise ValueError("time_ms is required for grounded Q&A submission.")
        clean_ms = int(round(max(0, int(time_ms))))
        base_str = f"{clean_ans}-{clean_id}-{clean_ms}"
        formatted_text = f"QA-{base_str}" if fmt == "qa_prefixed" else base_str
    else:
        raise ValueError(f"Unsupported qa_format '{qa_format}'. Expected 'aic_grounded', 'qa_prefixed', or 'plain'.")

    return {
        "answerSets": [
            {
                "answers": [{"text": formatted_text}]
            }
        ]
    }


def calculate_kis_score(
    elapsed_sec: float,
    time_limit_sec: float,
    wrong_attempts: int,
    is_correct: bool = True
) -> Dict[str, float]:
    """
    Calculate the official competition score for a KIS query based on accuracy and time.
    
    Formulation:
      S_acc  = max(0.0, 50.0 - 10.0 * wrong_attempts)
      S_time = 50.0 * (1.0 - elapsed_sec / time_limit_sec) if elapsed_sec <= time_limit_sec else 0.0
      Total  = S_acc + S_time (if is_correct) else 0.0
    """
    if not is_correct:
        return {
            "accuracy_score": 0.0,
            "time_score": 0.0,
            "total_score": 0.0
        }
    
    acc_score = max(0.0, 50.0 - 10.0 * max(0, wrong_attempts))
    
    t_clamped = max(0.0, min(elapsed_sec, time_limit_sec))
    time_score = 50.0 * (1.0 - t_clamped / time_limit_sec)
    
    return {
        "accuracy_score": round(acc_score, 2),
        "time_score": round(time_score, 2),
        "total_score": round(acc_score + time_score, 2)
    }


class DRESClient:
    """
    REST client for communicating with the DRES evaluation server.
    Handles authentication, session persistence, active evaluation lookup,
    and duplicate-guarded KIS submission.
    """

    def __init__(
        self,
        base_url: str = "https://eventretrieval.one",
        session_id: Optional[str] = None,
        collection_name: Optional[str] = None
    ):
        self.base_url = base_url.rstrip("/")
        self.session_id = session_id
        self.collection_name: Optional[str] = collection_name.strip() if collection_name and collection_name.strip() else None
        self._submitted_cache: Set[Tuple[Any, ...]] = set()

    def set_session_id(self, session_id: str) -> None:
        """Set or update the active session ID token."""
        self.session_id = session_id.strip()

    def set_collection_name(self, collection_name: Optional[str]) -> None:
        """Set or clear the optional DRES mediaItemCollectionName."""
        cleaned = str(collection_name).strip() if collection_name is not None else ""
        self.collection_name = cleaned or None

    def clear_cache(self) -> None:
        """Clear the submitted answers duplicate cache."""
        self._submitted_cache.clear()

    def login(self, username: str, password: str, timeout: float = 10.0) -> Dict[str, Any]:
        """
        Authenticate with DRES server via POST /api/v2/login.
        Returns the user profile and updates self.session_id upon success.
        """
        url = f"{self.base_url}/api/v2/login"
        payload = {"username": username, "password": password}
        headers = {"Content-Type": "application/json"}

        logger.info(f"[INFO] Logging in to DRES server at {url} as user '{username}'...")
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            sid = data.get("sessionId") or data.get("session") or data.get("id")
            if not sid:
                raise ValueError(f"No sessionId returned in response: {data}")
            self.session_id = sid
            logger.info(f"[OK] Authentication successful. Session ID: {self.session_id}")
            return data
        except requests.exceptions.RequestException as e:
            logger.error(f"[ERROR] Failed to authenticate with DRES: {e}")
            raise

    def get_evaluation_list(self, timeout: float = 10.0) -> List[Dict[str, Any]]:
        """
        Retrieve list of evaluations via GET /api/v2/client/evaluation/list?session=<sessionId>.
        """
        if not self.session_id:
            raise ValueError("No session_id configured. Call login() or set_session_id() first.")

        url = f"{self.base_url}/api/v2/client/evaluation/list"
        params = {"session": self.session_id}

        logger.info(f"[INFO] Fetching evaluations from {url}...")
        try:
            resp = requests.get(url, params=params, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, list):
                return data
            return [data]
        except requests.exceptions.RequestException as e:
            logger.error(f"[ERROR] Failed to list evaluations: {e}")
            raise

    def get_active_evaluation(self, timeout: float = 10.0) -> Optional[Dict[str, Any]]:
        """
        Find the first evaluation with status 'ACTIVE', 'RUNNING', or 'OPEN'.
        Falls back to the first available evaluation in the list if none match.
        """
        evaluations = self.get_evaluation_list(timeout=timeout)
        for ev in evaluations:
            status = str(ev.get("status", "")).upper()
            if status in ["ACTIVE", "RUNNING", "OPEN"]:
                logger.info(f"[OK] Found active evaluation: id={ev.get('id')}, name={ev.get('name')}")
                return ev
        if evaluations:
            first_ev = evaluations[0]
            logger.info(f"[INFO] Using first available evaluation: id={first_ev.get('id')}, name={first_ev.get('name')}")
            return first_ev
        logger.warning("[WARNING] No evaluation found on server.")
        return None

    def _post_submission(
        self,
        evaluation_id: str,
        payload: Dict[str, Any],
        cache_key: Tuple[Any, ...],
        allow_duplicate: bool = False,
        timeout: float = 10.0,
        duplicate_label: str = "",
    ) -> Dict[str, Any]:
        """Shared DRES API v2 POST /api/v2/submit handler with duplicate suppression."""
        if not self.session_id:
            raise ValueError("No session_id configured. Call login() or set_session_id() first.")

        if not allow_duplicate and cache_key in self._submitted_cache:
            warning_msg = (
                f"[WARNING] Duplicate submission prevented: {duplicate_label or cache_key} "
                f"already submitted for eval {evaluation_id}."
            )
            logger.warning(warning_msg)
            return {
                "status": "DUPLICATE_PREVENTED",
                "message": warning_msg,
                "payload": payload,
            }

        url = f"{self.base_url}/api/v2/submit/{evaluation_id}"
        params = {"session": self.session_id}
        headers = {"Content-Type": "application/json"}

        try:
            resp = requests.post(url, json=payload, params=params, headers=headers, timeout=timeout)
            if resp.status_code >= 400:
                err_detail = resp.text
                try:
                    err_json = resp.json()
                    err_detail = err_json.get("description") or err_json.get("message") or resp.text
                except Exception:
                    pass
                logger.error(f"[ERROR] DRES rejected submission (HTTP {resp.status_code}): {err_detail}")
                raise RuntimeError(f"DRES Error ({resp.status_code}): {err_detail}")

            result = resp.json() if resp.text else {"status": "SUCCESS", "http_status": resp.status_code}
            self._submitted_cache.add(cache_key)
            logger.info(f"[OK] DRES submission response: {result}")
            return result
        except requests.exceptions.RequestException as e:
            logger.error(f"[ERROR] Failed to submit answer to DRES: {e}")
            raise

    def submit_kis(
        self,
        evaluation_id: str,
        video_id: str,
        start_sec: float,
        end_sec: float,
        timeout: float = 10.0,
        allow_duplicate: bool = False,
        collection_name: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Submit a candidate video moment to DRES server via:
        POST /api/v2/submit/{evaluationID}?session={sessionID}

        Guards against duplicate submissions for the same (evaluation, video, start, end).
        """
        clean_id = format_media_item_name(video_id)
        start_ms = seconds_to_ms(start_sec)
        end_ms = seconds_to_ms(end_sec)
        effective_collection = (
            collection_name.strip()
            if collection_name is not None and collection_name.strip()
            else self.collection_name
        )
        cache_key = (evaluation_id, clean_id, start_ms, end_ms)
        payload = create_kis_submission_payload(clean_id, start_sec, end_sec, effective_collection)

        logger.info(
            f"[INFO] Submitting KIS answer: {clean_id} [{start_ms}ms - {end_ms}ms] "
            f"to evaluation '{evaluation_id}'..."
        )
        return self._post_submission(
            evaluation_id=evaluation_id,
            payload=payload,
            cache_key=cache_key,
            allow_duplicate=allow_duplicate,
            timeout=timeout,
            duplicate_label=f"{clean_id} [{start_ms}ms - {end_ms}ms]",
        )

    def submit_qa(
        self,
        evaluation_id: str,
        answer_text: str,
        video_id: Optional[str] = None,
        time_ms: Optional[int] = None,
        qa_format: str = "aic_grounded",
        timeout: float = 10.0,
        allow_duplicate: bool = False,
    ) -> Dict[str, Any]:
        """
        Submit a Q&A numeric answer ('0'-'9') to DRES server via:
        POST /api/v2/submit/{evaluationID}?session={sessionID}.
        """
        payload = create_qa_submission_payload(
            answer_text=answer_text,
            video_id=video_id,
            time_ms=time_ms,
            qa_format=qa_format,
        )
        formatted_text = payload["answerSets"][0]["answers"][0]["text"]
        cache_key = ("QA", evaluation_id, formatted_text)
        logger.info(
            f"[INFO] Submitting Q&A answer '{formatted_text}' to evaluation '{evaluation_id}'..."
        )
        return self._post_submission(
            evaluation_id=evaluation_id,
            payload=payload,
            cache_key=cache_key,
            allow_duplicate=allow_duplicate,
            timeout=timeout,
            duplicate_label=formatted_text,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="DRES Submission Client CLI for Video KIS and Textual KIS.")
    parser.add_argument("--base-url", default="https://eventretrieval.one", help="Base URL of DRES server.")
    parser.add_argument("--session-id", default=None, help="Existing DRES session ID token.")
    parser.add_argument("--username", default=None, help="DRES username for login.")
    parser.add_argument("--password", default=None, help="DRES password for login.")
    parser.add_argument("--list-evals", action="store_true", help="List available evaluations.")
    parser.add_argument("--eval-id", default=None, help="Evaluation ID to submit to.")
    parser.add_argument("--collection-name", default=None, help="Optional DRES mediaItemCollectionName.")
    parser.add_argument("--video-id", default=None, help="Video ID to submit (e.g. L01_V001).")
    parser.add_argument("--start", type=float, default=0.0, help="Start time in seconds.")
    parser.add_argument("--end", type=float, default=0.0, help="End time in seconds.")
    parser.add_argument("--dry-run", action="store_true", help="Format and print payload without sending HTTP POST.")
    args = parser.parse_args()

    # Dry-run payload check
    if args.dry_run:
        if not args.video_id:
            logger.error("[ERROR] --video-id required for --dry-run.")
            sys.exit(1)
        payload = create_kis_submission_payload(args.video_id, args.start, args.end, args.collection_name)
        logger.info(f"[OK] Formatted Dry-Run KIS Payload:\n{payload}")
        return

    client = DRESClient(base_url=args.base_url, session_id=args.session_id, collection_name=args.collection_name)

    if args.username and args.password:
        client.login(args.username, args.password)

    if args.list_evals:
        evals = client.get_evaluation_list()
        print(evals)
        return

    if args.eval_id and args.video_id:
        res = client.submit_kis(
            evaluation_id=args.eval_id,
            video_id=args.video_id,
            start_sec=args.start,
            end_sec=args.end
        )
        print(res)
        return

    parser.print_help()


if __name__ == "__main__":
    main()
