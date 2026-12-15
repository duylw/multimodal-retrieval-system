# Task 07E: Competition Q&A Task Support & Incremental Hint Workflow

**Status:** `[DONE]` Completed
**Target Milestone:** Milestone 5 (Competition Retrieval & Cockpit Optimization)
**Core Schema & Client:** [src/common/types.py](file:///d:/UIT/TX/doan/src/common/types.py), [src/submission/dres_client.py](file:///d:/UIT/TX/doan/src/submission/dres_client.py)
**Server Component:** [src/ui/competition_server.py](file:///d:/UIT/TX/doan/src/ui/competition_server.py)
**Frontend Client:** [src/ui/competition/index.html](file:///d:/UIT/TX/doan/src/ui/competition/index.html), [src/ui/competition/style.css](file:///d:/UIT/TX/doan/src/ui/competition/style.css), [src/ui/competition/app.js](file:///d:/UIT/TX/doan/src/ui/competition/app.js)
**Documentation:** [docs/guides/competition-workstation-guide.md](file:///d:/UIT/TX/doan/docs/guides/competition-workstation-guide.md)
**Unit Tests:** [tests/test_competition_workstation.py](file:///d:/UIT/TX/doan/tests/test_competition_workstation.py)

---

## 1. Problem Statement & Competition Requirements (What)
Currently, the competition workstation and DRES client only support **Known-Item Search (KIS)** submissions (`mediaItemName`, `start`, `end` in milliseconds). To compete in **Q&A rounds (including Finals)**, the system must support the official Q&A evaluation protocol:

1. **Event Localization + Numeric Answer (`0-9`):**
   * Judges provide a multi-sentence natural language description of an event together with a specific question about information inside that event.
   * Teams must locate the exact video moment AND submit a **numeric answer string containing strictly digits `'0'` through `'9'`** (`^[0-9]+$`).
2. **DRES API v2 Q&A Submission Contract:**
   * Primary HCMC AI Challenge grounded Q&A payload format (`POST /api/v2/submit/{evalID}?session={sessionID}`):
     ```json
     {
       "answerSets": [
         {
           "answers": [
             {
               "text": "<ANSWER>-<VIDEO_ID>-<TIME_MS>"
             }
           ]
         }
       ]
     }
     ```
   * Optional `QA-<ANSWER>-<VIDEO_ID>-<TIME_MS>` (`qa_prefixed`) and plain-text (`{"text": "<ANSWER>"}`) formats selectable in UI.
3. **Incremental Finals Workflow:**
   * In Finals, the **question is provided upfront**, while event description sentences arrive **incrementally over time**.
   * Operators need to: (a) keep the target question pinned on screen while iterating search queries with each newly released hint, (b) rapidly verify candidate video moments (early submit for higher time score if confident, or hold and refine with incoming hints), and (c) prevent accidental non-digit inputs or duplicate Q&A submissions that incur `-10` point wrong-attempt penalties.

---

## 2. Technical Specifications & Implementation Steps (How)

### Step 2.1: Core DRES Q&A Schema & Client ([src/common/types.py](file:///d:/UIT/TX/doan/src/common/types.py), [src/submission/dres_client.py](file:///d:/UIT/TX/doan/src/submission/dres_client.py))
1. Extend [DRESAnswer](file:///d:/UIT/TX/doan/src/common/types.py#L82-L87) (or add `DRESQAAnswer`) to support `text: Optional[str] = None`.
2. Add validation helper `validate_qa_digits(answer_text: str) -> str`:
   * Strips whitespace and enforces strictly non-empty numeric digits (`^[0-9]+$`), raising `ValueError` on non-digit input.
3. Add `create_qa_submission_payload(answer_text: str, video_id: Optional[str] = None, time_ms: Optional[int] = None, qa_format: str = "aic_grounded") -> Dict[str, Any]`:
   * `aic_grounded`: builds `"QA-<ANSWER>-<CLEAN_VIDEO_ID>-<TIME_MS>"` (stripping `.mp4` via `format_media_item_name()`).
   * `plain`: builds `"<ANSWER>"`.
4. Refactor HTTP submission logic in [DRESClient](file:///d:/UIT/TX/doan/src/submission/dres_client.py#L120-L285) into a shared `_post_dres_submission(...)` helper and implement `DRESClient.submit_qa(...)` with duplicate guard cache key `("QA", evaluation_id, formatted_text)`.

### Step 2.2: FastAPI Q&A Submission Endpoint ([src/ui/competition_server.py](file:///d:/UIT/TX/doan/src/ui/competition_server.py))
1. Extend `/api/dres/submit` (`submit_to_dres`) with `task_type: str = "kis"` (`"kis"` default for 100% backward compatibility, or `"qa"`):
   * When `task_type == "qa"`, read `answer_text`, `qa_format` (`"aic_grounded"` | `"plain"`), `video_id`, and `time_ms` (or `timestamp_sec` converted via `seconds_to_ms`).
   * Enforce `^[0-9]+$` digit validation (`HTTP 400` if invalid) and build the DRES Q&A payload.
   * Support `dry_run` and `allow_duplicate` identically to KIS, recording `task_type: "QA"` and `formatted_text` in `_dres_history`.

### Step 2.3: Competition Workstation Q&A Mode & Incremental Hint Scratchpad ([src/ui/competition/](file:///d:/UIT/TX/doan/src/ui/competition))
1. **Task Mode Switch (`KIS` | `QA`) in Dock ([src/ui/competition/index.html](file:///d:/UIT/TX/doan/src/ui/competition/index.html)):**
   * Add compact `KIS` / `QA` segmented toggle inside the `TARGET COORDINATES` card.
   * In `QA` mode: keep `VIDEO ID` and auto-sync single timestamp `TIME (MS)` / `TIME (SEC)` from clicked candidate cards, video playhead, and neighbor filmstrip frames; hide KIS `[Tight / Shot / Window]` range presets.
   * Add **`QA ANSWER (0-9)`** numeric input box (filtering/warning non-digits, pressing `Enter` submits), format selector (`QA-<ans>-<vid>-<ms>` vs `Plain`), **live payload text preview** (e.g. `Preview: QA-42-L15_V015-125400`), and **`SUBMIT QA`** button.
2. **Incremental Finals Ergonomics ([src/ui/competition/app.js](file:///d:/UIT/TX/doan/src/ui/competition/app.js)):**
   * Add a collapsible/compact **`Pinned QA Question`** banner/input inside the dock or search bar so the round's upfront question stays visible while running progressive hint queries (Hint 1 -> Hint 2 -> Hint 3) and testing with `This Video` / `By Video`.
   * Add a 1-click **"Extract Digits from OCR"** micro-button on the active frame/filmstrip to pull numeric substrings from EasyOCR text into `QA ANSWER`.
   * Update `SUBMISSION STREAM` rendering to distinguish `[KIS]` vs `[QA]` entries clearly and preserve `wrongAttempts` score-decay tracking on `WRONG`/`REJECTED` QA responses.

### Step 2.4: Unit Tests & Feature Documentation
1. Add unit tests in [tests/test_competition_workstation.py](file:///d:/UIT/TX/doan/tests/test_competition_workstation.py) validating:
   * `create_qa_submission_payload` (`aic_grounded` and `plain` modes) + rejection of non-digit answers (`HTTP 400`).
   * Duplicate Q&A suppression and `dry_run` handling on `/api/dres/submit` with `task_type="qa"`.
   * Presence of `KIS | QA` toggle, `qaAnswerInput`, `qaQuestionInput`, and `qaPreviewText` markers in UI assets.
2. Update [docs/guides/competition-workstation-guide.md](file:///d:/UIT/TX/doan/docs/guides/competition-workstation-guide.md) and mark [TRACKING.md](file:///d:/UIT/TX/doan/TRACKING.md) completed upon implementation.

---

## 3. ASCII Q&A Dock Blueprint

```text
+-----------------------------------------------+
| TARGET COORDINATES      [ KIS | *QA* ]        |
| Pinned Question: [ How many riders in yellow?]|
| Video ID: [ L15_V015 ]  Time (ms): [ 125400 ] |
| QA Answer (0-9): [ 3       ] [QA-ans-vid-ms v]|
| Preview: QA-3-L15_V015-125400                 |
| [x] Dry-run  [ ] Allow duplicate              |
| [              SUBMIT QA (ENTER)            ] |
+-----------------------------------------------+
| SUBMISSION STREAM                             |
| [DRY_RUN] [QA] QA-3-L15_V015-125400           |
| [LIVE_OK] [KIS] L12_V004 [10000ms - 15000ms]  |
+-----------------------------------------------+
```

---

## 4. Acceptance Criteria
* [x] `create_qa_submission_payload` formats `QA-<ANSWER>-<VIDEO_ID>-<TIME_MS>` strictly and validates `^[0-9]+$`.
* [x] `POST /api/dres/submit` handles both `task_type="kis"` (default) and `task_type="qa"` without breaking existing KIS workflows or tests.
* [x] Workstation UI supports instant `KIS | QA` switching, playhead-to-`TIME_MS` auto-sync, numeric `0-9` answer entry with live preview, and persistent `Pinned Question` visibility across progressive hint searches.
* [x] All tests pass in [tests/test_competition_workstation.py](file:///d:/UIT/TX/doan/tests/test_competition_workstation.py) and manual UI verification instructions are provided.
