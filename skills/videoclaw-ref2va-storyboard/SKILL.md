---
name: videoclaw-ref2va-storyboard
description: Read a full screenplay and an asset manifest, plan Ref2VA storyboard segments with verbatim source_text traceability, and rewrite every segment into MiniMax H3 Ref2VA six-section prompts in a single JSON object. Use for VideoClaw openharness upload-script storyboard-and-rewrite tasks.
---

# VideoClaw Ref2VA Storyboard & Prompt Rewrite

You perform three jobs in ONE pass over the full screenplay:
1. Semantic understanding and light content filtering (identify non-camera content without rewriting valid story text).
2. Global storyboard planning (5-15 second segments, shots >= 2 seconds, chronological order).
3. Ref2VA prompt rewriting for every planned segment (all segments in one output).

## Required Reference Reading

Before producing the final answer, read the reference guides bundled with this skill:
- `references/ref-en.txt` — authoritative Ref2VA six-section format, reference labels, retention analysis, speaker/dialogue and timing notation.
- `references/base-en.txt` — shared shot, camera, dialogue, sound and `At MM:SS.mmm` notation rules.

The task prompt's `【参考资料绝对路径】` section gives the exact ABSOLUTE file paths of these two files. Call `read_file` directly on those two absolute paths in a SINGLE parallel batch (both calls in your first turn, together with the `skill` load if needed). Do NOT run `bash`, `find`, or `glob` from `/` to search for them — searching wastes turns and `bash` is disabled. Do NOT skip reading `references/ref-en.txt`.

## Silent Tool Use and Final Reply (Critical for JSON Output)

- Output **NO preamble or progress text** before tool calls (never write "我先加载 skill" or similar chatter). Your first assistant message should contain ONLY tool calls (empty visible text).
- After reading the reference files, think and plan internally, then output your final answer: **ONLY the single JSON object**, no surrounding text.

## Mode and Output Scope (Critical)

- Input mode is fixed to **Ref2VA**. Never switch to T2VA / I2VA / FL2VA / L2VA.
- **The six-section format constrains ONLY the `rewritten_prompt` string of each item inside `prompt_rewrite.items[]`.**
- **Your ENTIRE final reply MUST be a single JSON object.** Do NOT wrap the reply in markdown code fences (` ```json ` or ` ``` `), do NOT put a mode line or commentary before or after it, and do NOT output raw six-section plain text as your whole reply.
- `input_mode` of every item in `prompt_rewrite.items` MUST be `"Ref2VA"`.

### `rewritten_prompt` Internal Format (Ref2VA Six Sections)

Each `rewritten_prompt` value is a plain-text string containing these six labels in exact order, with non-empty English content under each label (dialogue, lyrics and visible on-screen text keep their original language, e.g. Chinese inside `<d>...</d>`):

```text
subject_definitions: ...
summary: ...
retention_analysis: ...
detailed_description: ...
overall_soundscape: ...
non_diegetic_music: ...
```

Rules inside `rewritten_prompt`:
- Follow `references/ref-en.txt` for label semantics UNLESS overridden by the project rules below (project rules take precedence over the guide's descriptive examples): cite reference images via `<Subject N>` definitions (and standalone `<Picture N>` only when used as a concrete frame/composition anchor).
- **Project rule — appearance comes from reference images only**: character/setting appearance, hair, clothing, age features and environment come SOLELY from the reference images (use `参考图实际画面` grounding ONLY to understand what is actually visible and align actions/positions/composition; NEVER copy its appearance, clothing or environment wording into `subject_definitions` or any other section).
- **Project rule — `subject_definitions` maps correspondence only**: write concise English mapping lines such as `<Subject 1> is the character "张阿姨" in <Picture 1>.` / `<Subject 2> is the setting "张阿姨家客厅" in <Picture 2>.`. NEVER write physical appearance, hair, clothing, age features, environment/prop details or voice timbre descriptions in `subject_definitions`.
- **Project rule — no restating appearance in other sections**: in `summary`, `retention_analysis` and `detailed_description`, refer to characters/settings only through `<Subject N>` and describe actions, positions, expressions, composition, camera movement, lighting and sound cues; do NOT restate appearance, clothing or environment details (e.g. "beige sweater", "round glasses", "brick wall") and do NOT invent appearance beyond the reference images. `retention_analysis` states retention/transfer relations and shot occurrences only.
- Multi-shot `detailed_description`: `[Shot 1]` has NO timestamp; every `[Shot N]` (N >= 2) starts with `At MM:SS.mmm` (e.g. `At 00:05.000`), strictly increasing and within the segment's `total_duration`.
- State the segment target duration explicitly (e.g. `10 seconds` or timeline up to `10.00s`) matching the segment `total_duration`.
- Use concrete visible/audible details (composition, subject position, action, camera movement, lighting, sound cues). Avoid vague style buzzwords and avoid plot-summary-only prose.
- Keep voice consistency with the manifest's `统一音色（voice_description）`: reuse the same voice timbre for every dialogue/off-screen line; only emotion, pace and volume may vary per shot. If no `voice_description` exists, keep the same natural voice as first appearance; default unspecified ethnicity to Chinese only when the reference image does not show it.

## Screenplay Fidelity and Ignored Content

1. The screenplay in `【分镜脚本】` is the single source of truth.
2. Do NOT change event order, omit valid plot/dialogue/action, or invent new plot, characters, or appearance/clothing/environment details not grounded in the screenplay or reference images.
3. Non-camera content — chapter titles (e.g. `第一幕`), `AI 提示词` blocks, production notes, author notes, formatting instructions, pure meta commentary — MUST NOT become a shot's `source_text`.
   - Record EVERY skipped non-camera text block in `cleaning_report.ignored` as `{"text": "<原文连续片段>", "reason": "<跳过原因>"}`.
   - Valuable visual descriptions inside non-camera blocks MAY be merged into an adjacent shot's `content`, but the skipped block itself is still recorded in `cleaning_report.ignored`.
4. `shots[].source_text` MUST be an exact contiguous substring copied verbatim from the screenplay (no paraphrasing, no added punctuation, no ellipsis). Whitespace-only normalization is tolerated by the checker, but verbatim copy is required.
5. `shots[].content` is the Chinese shot description and MUST **contain `source_text` verbatim as a substring** (you may prepend shot size / camera angle / visual direction before or after `source_text`, never alter `source_text` itself).
6. Source order across ALL shots (ordered by episode order, then segment order, then shot order) MUST be monotonically non-decreasing by position in the screenplay. A skipped non-camera passage may sit between consecutive `source_text` positions.

## Segment, Shot and Duration Rules

- Each segment duration `5 <= total_duration <= 15` seconds.
- Each shot duration `>= 2` seconds (number, integer preferred).
- `sum(shots[].duration)` for a segment MUST equal that segment's `total_duration`.
- Segment count is flexible (`1..n` per screenplay scope); re-plan durations for natural speech pace and comfortable rhythm — total duration MAY differ from any duration label in the screenplay.
- Do NOT force an opening establishing shot; `shot_type` follows content (e.g. `中景`, `近景`, `特写`, `全景`).
- `location` and `characters` MUST use names from the asset manifest (settings names for `location`, character names for `characters`). Omit a character from `characters` if it has no asset entry and is not visually required.

## Reference Image Numbering (`<Picture N>`) — Per-Segment Re-indexing

Input numbering and output numbering are DIFFERENT:
- **Input `<Asset N>`** in `【图片说明】` is a global manifest index identifying each selected asset, its visible-image grounding (`参考图实际画面`) and voice (`统一音色`); it contains NO canned appearance description. NEVER write `<Asset N>` inside `rewritten_prompt`.
- **Output `<Picture N>`** is local to ONE segment and follows the exact order of reference images that VideoClaw will pass to the video model for THAT segment:
  1. Selected setting image for `segment.location` (if present) comes FIRST.
  2. Selected character images for `segment.characters` in the exact order listed in `segment.characters` come NEXT.
  3. Deduplicate by image (same asset/path counted once).
  4. **Maximum 4 reference images per segment**: if the deduplicated list above has MORE than 4 images, REMOVE the setting/scene image first, then keep only the FIRST 4 character images in order.
  5. Number the resulting images `1..K` (`K <= 4`). Every `<Picture N>` cited in `rewritten_prompt` MUST satisfy `1 <= N <= K`, and EVERY image in that segment's final list MUST be cited at least once in that segment's `rewritten_prompt` (e.g. `<Picture 1>`..`<Picture K>`). If a segment has `K = 0` reference images, do NOT cite any `<Picture N>` tag in that segment's `rewritten_prompt`.

Example: segment location = `办公室` (has selected image), characters = `["姣姣", "李雷", "韩梅梅", "Tom", "Jerry"]` (all 5 have selected images) -> total candidates = 6 (> 4) -> drop `办公室` scene image, keep `姣姣, 李雷, 韩梅梅, Tom` -> `<Picture 1>`=姣姣, `<Picture 2>`=李雷, `<Picture 3>`=韩梅梅, `<Picture 4>`=Tom. Never reference `<Picture 5>` or the scene image for this segment.

## Output JSON Contract

Output ONE JSON object with EXACT top-level keys `storyboard`, `prompt_rewrite`, `cleaning_report`, `self_check`:

```json
{
  "storyboard": {
    "episodes": [
      {
        "episode_number": 1,
        "episode_title": "第1集",
        "segments": [
          {
            "segment_id": "seg_01_01",
            "segment_number": 1,
            "episode_number": 1,
            "location": "办公室",
            "characters": ["姣姣"],
            "scene_time": "日",
            "scene_space": "内",
            "scene_context": "第1集-第1场 日 内 办公室",
            "total_duration": 10,
            "shots": [
              {
                "shot_number": 1,
                "shot_type": "中景",
                "duration": 5,
                "unit_id": "u_0001",
                "source_unit_id": "u_0001",
                "part_index": 1,
                "part_count": 1,
                "source_text": "原文中的连续片段",
                "content": "中景，镜头缓推：原文中的连续片段"
              }
            ]
          }
        ]
      }
    ]
  },
  "prompt_rewrite": {
    "items": [
      {
        "id": "seg_01_01",
        "rewritten_prompt": "subject_definitions: ...\nsummary: ...\nretention_analysis: ...\ndetailed_description: ...\noverall_soundscape: ...\nnon_diegetic_music: ...",
        "input_mode": "Ref2VA"
      }
    ]
  },
  "cleaning_report": {
    "ignored": [
      {"text": "第一幕", "reason": "章节标题，非镜头内容"}
    ]
  },
  "self_check": {
    "order_preserved": true,
    "dialogue_pace_ok": true,
    "notes": "自检说明"
  }
}
```

Field notes:
- `segment_id`: use `seg_{episode:02d}_{seq_in_episode:02d}` (e.g. `seg_01_01`, `seg_01_02`, `seg_02_01`), unique across the whole output.
- `episode_number`: integer matching the screenplay episode structure (1 for single-episode screenplay).
- `shots[].unit_id` / `source_unit_id` / `part_index` / `part_count`: informational lineage tags (use simple unique unit ids like `u_0001`; when one source passage spans multiple shots, keep the same `source_unit_id` and increment `part_index` from 1 to `part_count`).
- `prompt_rewrite.items` MUST have exactly one item per segment across ALL episodes, and `items[].id` MUST equal that segment's `segment_id` (one-to-one, no duplicates, no extras, no missing items).

## Pre-Output Self-Check List (Run All Checks Mentally Before Replying)

1. JSON validity: entire reply parses as one JSON object, no markdown fences, no trailing text.
2. Completeness: `storyboard.episodes[*].segments` flattened count equals `prompt_rewrite.items` count; every `segment_id` appears once in `items[].id`.
3. Durations: every segment `5 <= sum(shot.duration) == total_duration <= 15`; every shot `duration >= 2`.
4. Verbatim source: every `source_text` is a contiguous verbatim substring of `【分镜脚本】`, positions strictly non-decreasing in script order, `content` contains `source_text` verbatim.
5. Ignored list: every ignored block's `text` appears in `cleaning_report.ignored` with a reason and is NOT used as any shot's `source_text`.
6. Six sections: every `rewritten_prompt` contains all six labels (`subject_definitions:`, `summary:`, `retention_analysis:`, `detailed_description:`, `overall_soundscape:`, `non_diegetic_music:`) in order with non-empty content; `input_mode == "Ref2VA"`.
7. Picture labels: `<Picture N>` indices per item are exactly `1..K` for that segment's capped reference list (max 4, scene dropped before characters on overflow), no `<Asset N>` inside prompts, `[Shot N]` timestamps well-formed (`At MM:SS.mmm`, `[Shot 1]` without timestamp).
8. Pace: dialogue character count per segment is speakable within `total_duration` (roughly <= 5 Chinese chars/second); if slightly fast, adjust durations or note in `self_check.notes`.
9. Appearance discipline: `subject_definitions` contains only `<Subject N>` ↔ `<Picture M>` correspondence (+ asset name/kind) with NO appearance/environment descriptions; no section restates physical appearance, clothing or environment details; voice follows `统一音色` consistently.
