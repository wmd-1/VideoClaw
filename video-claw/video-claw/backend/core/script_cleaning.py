# -*- coding: utf-8 -*-
"""上传剧本清洗（openspec: storyboard-duration-alignment / script-import-cleaning）。

规则层只做行首或整行锚定的确定性判断：剔除非正文、合并说话人独占行、
把字幕/音效/特效标为叠加层、把表格转成正文行。输出与 `build_import_artifact`
共用同一行号空间（清洗后的行列表），并给出原文行号到清洗后行号的映射。

本模块是纯函数：不调用模型、不读写会话。模型裁决与精细估算在导入管线里接入，
其输出必须经过这里的护栏校验后才能采用。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core import script_import
from core.duration_target import parse_timecode_seconds
from core.script_import import (
    _CAST_HEAD_RE,
    _DURATION_RE,
    _META_LINE_RE,
    _NARRATION_RE,
    _PLACEHOLDER_RE,
    _SUBTITLE_RE,
    _TONE_RE,
    detect_candidates,
    split_lines,
)

# 叠加层类型：保留在正文中，但不产生剧本单元、不参与时长。
OVERLAY_KINDS = {"subtitle", "sfx", "effect", "transition"}

_META_LABELS = (
    "剧本标题", "标题", "片名", "片长", "总时长", "视频时长", "时长", "视频基调", "基调",
    "风格", "类型", "旁白语速", "配音要求", "字幕要求", "画面要求",
    "Duration", "Runtime", "Title",
)
_META_LABEL_RE = re.compile(
    r"^\s*(?:\*\*)?(?P<label>" + "|".join(_META_LABELS) + r")(?:\*\*)?\s*[:：]\s*(?P<value>.+)$",
    re.IGNORECASE,
)
_BODY_LABEL_RE = re.compile(
    r"^\s*[\[【（(]?\s*(?:剧本正文|正文|对话|画面描述|场景|内容|画面|台词)\s*[\]】）)]?"
    r"(?:\s*[（(][^）)]{0,30}[）)])?\s*[:：]?\s*$"
)
# 「【AI提示词】…」这类画面生成提示：是给绘图用的，不是剧本正文。
_GEN_PROMPT_RE = re.compile(
    r"^\s*[\[【]\s*(?:AI\s*提示词|生成提示词|绘图提示词|画面提示词|图像提示词|出图提示词)\s*[\]】]"
)
# 「制作提示」这类说明标题：它下面的内容是给制作方看的说明，不是剧本正文。
_NOTES_HEADING_RE = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*\*)?(?:制作提示|制作说明|制作备注|拍摄提示|拍摄建议|拍摄说明|导演提示|导演阐述"
    r"|创作说明|创作阐述|注意事项|使用说明|温馨提示|宣发建议|后期建议)(?:\*\*)?\s*[:：]?\s*$"
)
# 说明段遇到剧本结构（集/幕/场标题、场景标题、括号标签、带引号的说话行）即结束。
_NOTES_SECTION_END_RE = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*\*)?(?:第\s*[一二三四五六七八九十百\d]+\s*[集幕场]|场景\s*[一二三四五六七八九十\d]+"
    r"|[【\[]|EP\s*\d|Scene\s*\d)"
    r"|^[^：:，。！？\s]{1,12}[：:]\s*[“\"『「]"
)
_PRODUCTION_HINT_RE = re.compile(
    r"^\s*(?:(?:此处|这里)(?:生成|插入|省略|添加|留白)|(?:拍摄提醒|拍摄提示|导演提示|制作提示)\s*[:：])"
)
_DIVIDER_RE = re.compile(r"^\s*(?:[-—_=*]{3,}|·{3,})\s*$")
_DOC_TITLE_TAIL_RE = re.compile(r"(?:短片|短视频|微电影|宣传片|剧本|脚本)\s*$")
_TAIL_ADVICE_HEAD_RE = re.compile(
    r"^\s*(?:\*\*)?(?:选角|配音|备注|说明|创作阐述|拍摄建议|总结|建议)(?:\s*[/／、]\s*\S{0,10})?(?:\*\*)?\s*[:：]",
)
_SCENE_LABEL_RE = re.compile(r"^\s*(?:\*\*)?场景(?:\*\*)?\s*[:：]")
_CAST_LINE_RE = re.compile(
    r"^\s*(?:\*\*)?(?:人物|角色|人物表|角色表|角色设定|人物设定|角色介绍|人物介绍|Characters?|Cast)(?:\*\*)?\s*[:：]",
    re.IGNORECASE,
)
# 带列表标记的角色条目（如「*   **老周：** 约50岁…」）
_CAST_LIST_ITEM_RE = re.compile(
    r"^\s*[-*•]\s*(?:\*\*)?([^\s:：]{1,24})(?:\*\*)?\s*[:：]\s*(.+)$",
)
_FRONT_LABEL_RE = re.compile(
    r"^\s*(?:\*\*)?(?:带你了解|一文读懂|看懂|本期|导语|前言|开场白|内容提要)(?:\*\*)?\s*[:：]",
)
_OPENING_LINE_RE = re.compile(r"^\s*(?:好的|以下是|下面是|这是为你|为你创作|希望)")
_TAIL_COMMENT_RE = re.compile(r"^\s*(?:这个剧本|本剧本|以上是|以上为|如需|如果需要)")

_OVERLAY_RE = re.compile(
    r"^\s*(?:\*\*)?(?P<kind>字幕叠加|字幕|音效|配乐[／/]音效|音乐|BGM|特效|转场)(?:\*\*)?\s*"
    r"(?:[（(][^）)]{0,20}[）)])?\s*[:：]\s*(?P<text>.+)$",
    re.IGNORECASE,
)
_BRACKET_OVERLAY_RE = re.compile(
    r"^\s*[\[【]\s*(?P<kind>字幕叠加|字幕|音效|配乐[／/]音效|音乐|特效|转场)\s*[\]】]\s*(?P<text>.+)$"
)
_OVERLAY_KIND_MAP = {
    "字幕": "subtitle", "字幕叠加": "subtitle",
    "音效": "sfx", "配乐／音效": "sfx", "配乐/音效": "sfx", "音乐": "sfx", "BGM": "sfx",
    "特效": "effect", "转场": "transition",
}

# 画面描述行：「画面：…」「镜头：…」「【画面描述】…」「画面描述：…」都是剧本对画面的要求
_SCENE_DESC_RE = re.compile(
    r"^\s*(?:\*\*)?(?:(?:画面|场景|环境|动作)描述|特写|近景|中景|全景|空镜|镜头|画面)(?:\*\*)?\s*[:：]"
    r"|^\s*(?:\*\*)?[【\[]\s*(?:画面|场景|环境)描述\s*[】\]]"
)
# 行内含「（画面开场）/（画面尾声）/（空镜）」的纯画面行（如「1. **（画面开场）** …」）
_SCENE_BEAT_RE = re.compile(r"[（(]\s*(?:画面开场|画面尾声|空镜|纯画面)\s*[）)]")
_BRACKET_SCENE_RE = script_import._BRACKET_SCENE_RE
_END_CARD_HEAD_RE = re.compile(
    r"^\s*(?:\*\*|#{1,6}\s*)?[\[【（(]?\s*(?:定帧|结尾字幕|片尾字幕|剧终|完|THE\s*END)\s*[\]】）)]?\s*[:：]?\s*$",
    re.IGNORECASE,
)
_END_CARD_INLINE_RE = re.compile(
    r"^\s*(?:\*\*)?(?:定帧|结尾字幕|片尾字幕)(?:\*\*)?\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)
_END_MARKER_INLINE_RE = re.compile(r"[（(]?\s*画面渐黑[，,。]?\s*(?:剧终|完)?\s*[）)]?")
_ISOLATED_SPEAKER_RE = re.compile(
    r"^\s*(?:\*\*)?(?P<name>[^:：\n]{1,24}?)(?:\*\*)?\s*(?:[（(][^）)]{0,40}[）)])?\s*[:：]\s*(?:\*\*)?\s*$"
)
_TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?[\s:\-|—]+\|?\s*$")
# 剧本自带的镜头或段落标题（如「【0—4秒｜中景】」）不留在正文里；判定与分镜共用 script_import.match_shot_heading。
# 「二、完整分镜脚本（含画面+旁白+字幕+时长）」这类章节标题不是剧情内容。
_SECTION_HEADING_RE = re.compile(
    r"^\s*(?:#\s*)?(?:\*\*)?[一二三四五六七八九十百\d]{1,3}\s*[、.．]\s*[^。！？\n]{0,30}"
    r"(?:脚本|分镜|附录|章节|目录)[^。！？\n]{0,20}$"
)


@dataclass
class CleaningResult:
    clean_lines: List[str] = field(default_factory=list)
    line_map: Dict[int, int] = field(default_factory=dict)
    line_info: Dict[int, Dict[str, Any]] = field(default_factory=dict)
    summary: Dict[str, Any] = field(default_factory=lambda: {
        "kept_lines": 0,
        "removed_lines": 0,
        "removed": [],
        "merged_lines": 0,
        "split_lines": 0,
        "overlays": [],
        "placeholders": [],
    })
    meta: Dict[str, Any] = field(default_factory=dict)
    # 已从正文移除的镜头或段落标题：它的时间范围与镜头要求记在下一行保留的正文上。
    pending_heading: Dict[str, Any] = field(default_factory=dict)

    def removed(self, line_no: int, text: str, kind: str, reason: str) -> None:
        self.summary["removed_lines"] += 1
        self.summary["removed"].append(
            {"line": line_no, "text": str(text)[:200], "kind": kind, "reason": reason}
        )

    def keep(self, line: str, info: Optional[dict] = None, *, source_lines: Iterable[int] = ()) -> int:
        position = len(self.clean_lines)
        self.clean_lines.append(line)
        for source_no in source_lines:
            self.line_map[int(source_no)] = position
        merged: Dict[str, Any] = dict(info) if info else {}
        if self.pending_heading:
            merged.update(self.pending_heading)
            self.pending_heading = {}
        if merged:
            self.line_info[position] = merged
        self.summary["kept_lines"] += 1
        return position


def _judge(text: str) -> str:
    return script_import._strip_markup(str(text or ""))


def _has_structure(candidates: List[dict]) -> bool:
    return any(item.get("level") in ("episode", "act", "scene") for item in candidates)


def _is_table_row(line: str) -> bool:
    return line.count("|") >= 2


def _looks_like_doc_title(index: int, first_non_empty: Optional[int], stripped: str, judge: str,
                          has_structure: bool, seen_title: bool, header_zone: bool) -> bool:
    """文档标题：行首 #/《…》/作品后缀，或结构化剧本文首区的短行且无标点。"""
    if seen_title:
        return False
    if index == first_non_empty and len(judge) <= 40 and not re.search(r"[。！？]", judge) \
            and re.search(r"脚本|剧本|宣传片|短视频|微电影|分镜", judge):
        # 「柜台债业务竞赛宣传视频脚本（2分50秒）」这类没有固定后缀的首行标题。
        return True
    if script_import._MARKDOWN_RE.match(stripped):
        return True
    if script_import._BOOK_TITLE_RE.match(judge):
        return True
    if _DOC_TITLE_TAIL_RE.search(judge) and len(judge) <= 30:
        return True
    if header_zone and has_structure and len(judge) <= 30:
        # 结构化剧本文首区的短标题（如「对公风控研判官——AI赋能全流程风控实战」）；
        # 带句读或冒号的短动作/台词行不当作标题。
        if not re.search(r"[，,。！？；;：:]", judge):
            return True
    return False


def _split_glued_subtitles(line: str) -> List[str]:
    """一行内粘连多条「字幕：」时拆开；其余叠加层原样返回。"""
    if line.count("字幕：") <= 1 and line.count("字幕:") <= 1:
        return [line]
    parts = re.split(r"(?=(?:字幕|字幕叠加)\s*[:：])", line)
    return [part.strip() for part in parts if part.strip()]


def _overlay_info(line: str) -> Optional[dict]:
    match = _OVERLAY_RE.match(line)
    if match:
        kind = _OVERLAY_KIND_MAP.get(match.group("kind"), "effect")
        return {"kind": kind, "overlay": True, "text": match.group("text").strip()}
    match = _BRACKET_OVERLAY_RE.match(line)
    if match:
        kind = _OVERLAY_KIND_MAP.get(match.group("kind"), "effect")
        return {"kind": kind, "overlay": True, "text": match.group("text").strip()}
    return None


def _looks_like_table_header(line: str) -> bool:
    """无分隔行的表格：短列名、无时间码、无句读的首行视为表头。"""
    cells = [
        cell.strip().replace("**", "").strip()
        for cell in str(line or "").strip().strip("|").split("|")
    ]
    cells = [cell for cell in cells if cell]
    if not cells:
        return False
    if any(parse_timecode_seconds(cell) is not None for cell in cells):
        return False
    return all(len(cell) <= 6 and not re.search(r"[，。！？；]", cell) for cell in cells)


def _convert_table_row(line: str) -> Optional[Tuple[str, Optional[dict]]]:
    """表格行转正文行：首列时间码记为 timecode，其余单元格用「，」拼接。"""
    cells = [cell.strip().replace("**", "").strip() for cell in line.strip().strip("|").split("|")]
    cells = [cell for cell in cells if cell]
    if not cells:
        return None
    timecode = parse_timecode_seconds(cells[0])
    body = cells[1:] if timecode is not None else cells
    text = ""
    for part in (part for part in body if part):
        if text and not text.endswith(("，", "。", "；", "！", "？", ",", ".", ";", "!", "?")):
            text += "，"
        text += part
    text = text.strip()
    if not text:
        return None
    info: Dict[str, Any] = {"kind": "text", "table_row": True}
    if timecode is not None:
        info["timecode"] = timecode
    return text, info


def _has_body_after(
    lines: List[str], index: int, candidates: Dict[int, dict],
    cast_range: Tuple[Optional[int], Optional[int]],
) -> bool:
    """当前位置之后是否还有正文；片尾建议/模型评论只在没有后续正文时生效。"""
    for offset in range(index + 1, len(lines)):
        stripped = lines[offset].strip()
        if not stripped:
            continue
        judge = _judge(stripped)
        if not judge or candidates.get(offset):
            continue
        if _META_LABEL_RE.match(judge) or _CAST_LINE_RE.match(judge) or _BODY_LABEL_RE.match(judge):
            continue
        if _TAIL_COMMENT_RE.match(judge) or _TAIL_ADVICE_HEAD_RE.match(judge):
            continue
        if _END_CARD_HEAD_RE.match(judge) or _END_CARD_INLINE_RE.match(judge) or _DIVIDER_RE.match(stripped):
            continue
        if _overlay_info(stripped) is not None:
            continue
        if (
            _SCENE_DESC_RE.match(judge) or _BRACKET_SCENE_RE.match(judge)
            or _SCENE_LABEL_RE.match(judge) or _SCENE_BEAT_RE.search(judge)
        ):
            continue
        if _PLACEHOLDER_RE.match(judge) or _PRODUCTION_HINT_RE.match(judge):
            continue
        if cast_range[0] is not None and cast_range[1] is not None and cast_range[0] <= offset <= cast_range[1]:
            continue
        return True
    return False


def clean_script(raw_text: str) -> CleaningResult:
    """按确定性规则清洗上传剧本；行号空间与 `build_import_artifact` 一致。"""
    lines = split_lines(raw_text)
    candidates = detect_candidates(lines)
    candidate_lines = {item["line"]: item for item in candidates}
    cast_start, cast_end = script_import._cast_section(lines)
    has_structure = _has_structure(candidates)
    first_non_empty = next((i for i, line in enumerate(lines) if line.strip()), None)

    # 表格块：连续含竖线的行；块内第 0 行为表头、第 1 行为分隔行。
    table_head: set = set()
    table_separator: set = set()
    index = 0
    while index < len(lines):
        if not _is_table_row(lines[index]):
            index += 1
            continue
        block = []
        while index < len(lines) and _is_table_row(lines[index]):
            block.append(index)
            index += 1
        if len(block) >= 2 and _TABLE_SEPARATOR_RE.match(lines[block[1]].strip()):
            # 只有确实是 |---| 形态的第二行才是分隔行
            table_head.add(block[0])
            table_separator.add(block[1])
        elif len(block) >= 2 and _looks_like_table_header(lines[block[0]]):
            # 无分隔行：短列名表头仍剔除，其余行全部保留（不丢正文）。
            table_head.add(block[0])

    result = CleaningResult()
    result.meta = {
        "title": "",
        "duration_seconds": None,
        "tone": "",
        "end_card": "",
        "subtitle_overlays": [],
        "placeholders": [],
    }
    end_cards: List[str] = []
    in_end_card = False
    in_synopsis = False
    in_tail_advice = False
    in_cast_section = False
    seen_title = False
    header_zone = True
    pending_merge_from: Optional[int] = None

    for line_no, raw_line in enumerate(lines):
        stripped = raw_line.strip()
        if not stripped:
            result.clean_lines.append("")
            if in_synopsis:
                in_synopsis = False
            if in_cast_section:
                in_cast_section = False
            continue
        judge = _judge(stripped)

        # 剧情梗概/大纲：标题行及其后的非空段落（到空行或下一个标题）。
        if script_import._SYNOPSIS_HEAD_RE.match(judge):
            in_synopsis = True
            result.removed(line_no, stripped, "synopsis", "剧情梗概标题")
            continue
        if in_synopsis:
            if candidate_lines.get(line_no) or _META_LABEL_RE.match(judge) or _CAST_HEAD_RE.match(judge):
                in_synopsis = False
            else:
                result.removed(line_no, stripped, "synopsis", "剧情梗概段落")
                continue

        # 片尾建议（选角/配音/备注/创作阐述/拍摄建议）只在后面没有正文时生效。
        if _TAIL_ADVICE_HEAD_RE.match(judge) and not _has_body_after(
            lines, line_no, candidate_lines, (cast_start, cast_end)
        ):
            in_tail_advice = True
            result.removed(line_no, stripped, "tail_advice", "片尾建议标题")
            continue
        if in_tail_advice:
            if candidate_lines.get(line_no) or _META_LABEL_RE.match(judge) or _CAST_HEAD_RE.match(judge):
                in_tail_advice = False
            else:
                result.removed(line_no, stripped, "tail_advice", "片尾建议段落")
                continue

        # 片尾定帧段：标题行之后到下一个标题前的文案行全部剔除并收集。
        inline_end_card = _END_CARD_INLINE_RE.match(stripped)
        if inline_end_card:
            text = inline_end_card.group(1).strip().strip("*")
            if text:
                end_cards.append(text)
            result.removed(line_no, stripped, "end_card", "片尾定帧文案")
            continue
        if _END_CARD_HEAD_RE.match(judge):
            in_end_card = True
            result.removed(line_no, stripped, "end_card", "片尾定帧标题")
            continue
        if in_end_card:
            if candidate_lines.get(line_no) or _META_LABEL_RE.match(judge) or _CAST_HEAD_RE.match(judge):
                in_end_card = False
            else:
                text = _strip_end_marker(judge)
                if text:
                    end_cards.append(text)
                result.removed(line_no, stripped, "end_card", "片尾定帧文案")
                continue

        # 与上一条「说话人独占行」合并。
        if pending_merge_from is not None and judge:
            merged = result.clean_lines[result.line_map[pending_merge_from]] + judge
            result.clean_lines[result.line_map[pending_merge_from]] = merged
            result.line_map[line_no] = result.line_map[pending_merge_from]
            result.summary["merged_lines"] += 1
            info = result.line_info.get(result.line_map[pending_merge_from]) or {}
            info["kind"] = "dialogue"
            info["merged_from"] = [pending_merge_from, line_no]
            result.line_info[result.line_map[pending_merge_from]] = info
            pending_merge_from = None
            continue
        pending_merge_from = None

        # 表格：表头与分隔行剔除；表体转换。
        if line_no in table_head or line_no in table_separator:
            result.removed(line_no, stripped, "table", "表格表头或分隔行")
            continue
        if _is_table_row(stripped):
            converted = _convert_table_row(stripped)
            if converted is None:
                result.removed(line_no, stripped, "table", "表格空行")
                continue
            text, info = converted
            result.keep(text, info, source_lines=(line_no,))
            if info and info.get("timecode"):
                result.line_info[result.line_map[line_no]]["timecode"] = info["timecode"]
            continue

        # 分隔线与结束标记。
        if _DIVIDER_RE.match(stripped):
            result.removed(line_no, stripped, "divider", "分隔线")
            continue
        if _END_MARKER_INLINE_RE.fullmatch(judge) or ("剧终" in judge and len(judge) <= 15):
            result.removed(line_no, stripped, "end_card", "画面结束标记")
            continue

        # 角色设定段（含标题行与条目行）。
        if cast_start is not None and cast_end is not None and cast_start <= line_no <= cast_end:
            result.removed(line_no, stripped, "cast_block", "角色设定段")
            if line_no == cast_end:
                # 角色段可能以列表条目继续（如「*   **老周：** …」），后续按列表条目继续吃
                in_cast_section = True
            continue
        # 「人物：」/「角色：」标题与其后的「名字：描述」条目（_cast_section 未覆盖的行内名单）。
        cast_head = _CAST_LINE_RE.match(judge)
        if cast_head:
            inline = judge[cast_head.end():].strip().strip("*")
            result.removed(line_no, stripped, "cast_block", "角色设定标题")
            if not inline:
                in_cast_section = True
            continue
        if in_cast_section:
            if candidate_lines.get(line_no) or _META_LABEL_RE.match(judge) or _BODY_LABEL_RE.match(judge):
                in_cast_section = False
            elif (
                script_import._cast_item(judge)
                or _CAST_LIST_ITEM_RE.match(stripped)
                or script_import._CAST_ITEM_DASH_RE.match(judge)
            ):
                result.removed(line_no, stripped, "cast_block", "角色设定条目")
                continue
            else:
                in_cast_section = False

        # 集/幕/场标题：保留为场景边界；Markdown 文档标题候选剔除。
        if candidate_lines.get(line_no):
            level = candidate_lines[line_no].get("level")
            if level == "title":
                result.removed(line_no, stripped, "title", "文档标题")
                continue
            seen_title = True
            header_zone = False
            result.keep(stripped, {"kind": "heading"}, source_lines=(line_no,))
            continue

        # 元信息标签：剔除，并抽取时长/基调/标题。
        meta_match = _META_LABEL_RE.match(judge)
        if meta_match:
            label = meta_match.group("label").lower()
            value = meta_match.group("value").strip().strip("*").strip()
            if "时长" in label or "片长" in label or label in ("duration", "runtime"):
                from core.duration_target import parse_script_duration_labels
                seconds = parse_script_duration_labels([f"{label}：{value}"])
                if seconds and result.meta["duration_seconds"] is None:
                    result.meta["duration_seconds"] = seconds
            elif "基调" in label or "风格" in label or "类型" in label:
                if not result.meta["tone"]:
                    result.meta["tone"] = value
            elif "标题" in label or label in ("title",):
                if not result.meta["title"]:
                    result.meta["title"] = value.strip("《》")
            result.removed(line_no, stripped, "meta", f"元信息行：{label}")
            continue
        if _DURATION_RE.match(judge) or _TONE_RE.match(judge) or _META_LINE_RE.match(judge):
            result.removed(line_no, stripped, "meta", "元信息行")
            continue

        # 剧本自带的镜头或段落标题：不留在正文里，时间范围与镜头要求挂到其后第一行正文上。
        shot_heading = script_import.match_shot_heading(stripped)
        if shot_heading:
            heading_start, heading_end = int(shot_heading.group("start")), int(shot_heading.group("end"))
            if heading_end > heading_start:
                result.pending_heading["block_timecode"] = heading_end - heading_start
            shot_hint = script_import.shot_hint(shot_heading.group("rest"))
            if shot_hint:
                result.pending_heading["shot_hint"] = shot_hint
            result.removed(line_no, stripped, "shot_heading", "镜头或段落标题（时间范围与镜头要求已交给分镜）")
            continue

        if _SECTION_HEADING_RE.match(stripped):
            result.removed(line_no, stripped, "section_heading", "章节标题，不是剧情内容")
            continue

        # 正文标签与制作提示。
        if _BODY_LABEL_RE.match(judge):
            result.removed(line_no, stripped, "label", "正文标签")
            continue
        if _NOTES_HEADING_RE.match(judge):
            result.removed(line_no, stripped, "hint", "说明标题（其下内容为制作说明）")
            continue
        if _GEN_PROMPT_RE.match(judge):
            result.removed(line_no, stripped, "hint", "画面生成提示，不是剧本正文")
            continue
        if _PRODUCTION_HINT_RE.match(judge):
            result.removed(line_no, stripped, "hint", "制作提示")
            continue

        # 文首说明标签（「带你了解：…」等）。
        if header_zone and _FRONT_LABEL_RE.match(judge):
            seen_title = True
            result.removed(line_no, stripped, "title", "文首标签标题")
            continue
        if _looks_like_doc_title(line_no, first_non_empty, stripped, judge, has_structure, seen_title, header_zone):
            seen_title = True
            result.removed(line_no, stripped, "title", "文档标题")
            continue
        if not seen_title and _OPENING_LINE_RE.match(judge):
            result.removed(line_no, stripped, "opening", "模型开场白")
            continue
        if _TAIL_COMMENT_RE.match(judge) and not _has_body_after(
            lines, line_no, candidate_lines, (cast_start, cast_end)
        ):
            result.removed(line_no, stripped, "tail_comment", "模型结尾评论")
            continue

        # 预留位：保留并标注。
        if _PLACEHOLDER_RE.match(judge):
            result.meta["placeholders"].append({"line": line_no, "text": judge[:80]})
            result.keep(stripped, {"kind": "placeholder"}, source_lines=(line_no,))
            continue

        # 叠加层：字幕/音效/特效/转场，保留但不参与计时；粘连的多条字幕拆开。
        overlay = _overlay_info(stripped)
        if overlay is not None:
            parts = _split_glued_subtitles(stripped) if overlay["kind"] == "subtitle" else [stripped]
            first_position = None
            for part in parts:
                part_overlay = _overlay_info(part) or overlay
                position = result.keep(part, {**part_overlay, "kind": part_overlay["kind"]}, source_lines=(line_no,))
                if first_position is None:
                    first_position = position
                result.summary["overlays"].append(
                    {"line": line_no, "kind": part_overlay["kind"], "text": part_overlay.get("text", "")[:120]}
                )
            if len(parts) > 1:
                result.summary["split_lines"] += len(parts) - 1
            if overlay["kind"] == "subtitle" and first_position is not None:
                result.meta["subtitle_overlays"].append(overlay.get("text", "")[:200])
            continue

        # 镜头描述：保留为画面上下文，不单独计时（分镜阶段并入相邻单元）。
        if _SCENE_DESC_RE.match(judge) or _BRACKET_SCENE_RE.match(judge) or _SCENE_LABEL_RE.match(judge):
            result.keep(stripped, {"kind": "scene_desc"}, source_lines=(line_no,))
            continue
        if _SCENE_BEAT_RE.search(judge):
            result.keep(stripped, {"kind": "scene_desc"}, source_lines=(line_no,))
            continue

        # 说话人独占一行：与下一非空行合并（中间的空行跳过）。
        isolated = _ISOLATED_SPEAKER_RE.match(stripped)
        if isolated:
            next_index = line_no + 1
            while next_index < len(lines) and not lines[next_index].strip():
                next_index += 1
            if next_index < len(lines):
                next_judge = _judge(lines[next_index])
                next_is_label = bool(
                    candidate_lines.get(next_index)
                    or _META_LABEL_RE.match(next_judge)
                    or _BODY_LABEL_RE.match(next_judge)
                    or _END_CARD_HEAD_RE.match(next_judge)
                )
                if not next_is_label:
                    result.keep(stripped, {"kind": "dialogue", "speaker": isolated.group("name").strip()}, source_lines=(line_no,))
                    pending_merge_from = line_no
                    continue

        # 旁白。
        if _NARRATION_RE.match(judge):
            result.keep(stripped, {"kind": "narration"}, source_lines=(line_no,))
            continue
        if _SUBTITLE_RE.match(judge):
            result.keep(stripped, {"kind": "subtitle", "overlay": True}, source_lines=(line_no,))
            result.summary["overlays"].append({"line": line_no, "kind": "subtitle", "text": judge[:120]})
            continue

        # 其余正文：台词/动作由下游标注决定。
        result.keep(stripped, {"kind": "text"}, source_lines=(line_no,))

    # 「制作提示」这类说明标题下面的内容是制作说明：记在行信息上，是否删除交给模型判断。
    notes_active = False
    for raw_no, raw_line in enumerate(lines):
        judge = _judge(raw_line)
        if not judge:
            continue
        if notes_active and _NOTES_SECTION_END_RE.match(judge):
            notes_active = False
        if _NOTES_HEADING_RE.match(judge):
            notes_active = True
            continue
        if notes_active and raw_no in result.line_map:
            result.line_info.setdefault(result.line_map[raw_no], {})["notes_section"] = True

    if end_cards:
        result.meta["end_card"] = "\n".join(end_cards)
    if not result.clean_lines:
        # 全部被剔除时保留原文，避免导入出空正文；摘要记录告警。
        result.clean_lines = [line for line in lines if line.strip()]
        result.summary["fallback"] = "all_removed"
    return result


def _strip_end_marker(text: str) -> str:
    cleaned = _END_MARKER_INLINE_RE.sub("", text).strip()
    cleaned = cleaned.strip("（）()[]【】")
    return cleaned.strip()


_MODEL_KINDS = {"dialogue", "narration", "action", "scene_desc", "caption", "ui_text", "non_content"}
_OVERLAY_MODEL_KINDS = {"caption", "ui_text"}
# 模型判为「非正文」的行能否删除，以模型的判断为主；规则只拦下明显的剧情内容。
# 下面这些写法是标题、章节名或说明，交给模型决定。
_NOTE_LINE_RE = re.compile(
    r"^\s*(?:\*\*)?(?:注|备注|说明|提示|提醒|建议|总结|以上|以下|希望|如需|如果需要|这个剧本|本剧本|本脚本|本片|本视频|本短片"
    r"|温馨提示|导演|拍摄|仅供|谢谢|感谢|版权|未经|禁止|转载)"
)
# 说明性标签：认不出任何角色时，只放行这些标签，其余「标签：完整句子」不交给模型删除。
_META_NOTE_LABEL_RE = re.compile(
    r"^\s*(?:\*\*)?(?:"
    r"[^：:，。！？\s（()]{0,10}(?:单位|部门|公司|银行|分行|支行|中心|团队|小组|(?:项目|剧情|故事|创作|活动)背景"
    r"|风格|声音设计|简介|概述|大纲|提纲)"
    r"|出品方?|片名|产品|风格|基调|类型|主线|主题|版本|作者|来源|声明|版权|配音|配乐"
    r"|服装|化妆|道具|统筹|监制|编剧|导演|摄像|剪辑|时长|总时长|视频时长|受众|目标|要求|规格"
    r"|说明|备注|注|提示|提醒|建议|总结|标题|演员表|制作|发行"
    r")(?:\*\*)?\s*[:：]"
)
# 行首带标签：括号标签（如「【AI提示词】」「【过渡】」）或「标签：」写法（如「整体风格：」）。
_LABELLED_RE = re.compile(
    r"^\s*(?:\*\*)?(?:[\[【][^】\]]{1,12}[\]】]\s*"
    r"|[^：:，。！？\s（()\[【]{1,12}(?:[（(][^）)]{0,20}[）)])?(?:\*\*)?\s*[:：])"
)
# 剧情标签：带这些标签的行是剧本对画面、声音或台词的要求，模型判为非正文时一律不删除。
_STORY_LABEL_RE = re.compile(
    r"^\s*(?:\*\*)?[【\[]?\s*(?:画面描述|画面|场景描述|镜头描述|镜头|动作|台词|独白|旁白|画外音"
    r"|特写|近景|中景|全景|空镜|字幕叠加|字幕|音效|配乐|音乐|BGM|特效|转场)\s*(?:[（(][^）)]{0,20}[）)])?\s*(?:[:：]|[】\]])",
    re.IGNORECASE,
)
# 像标题或章节名的行：整行在括号里、以序号开头、或点明是脚本/宣传片且没有句号。
_HEADING_LIKE_RE = re.compile(
    r"^\s*(?:\*\*)?(?:[【\[（(][^】\]）)]*[】\]）)])\s*$"
    r"|[一二三四五六七八九十百\d]{1,3}\s*[、.．]\s*"
    r"|[^。！？\n]{0,30}(?:脚本|剧本|宣传片|短视频|微电影|分镜)\s*(?:[（(][^（）()]*[）)])?\s*$"
)
_SENTENCE_END_RE = re.compile(r"[。！？…；;]|[.!?][”’\"']?\s*$|[”’」』]\s*$")
# 「角色名（语气）：“台词”」这类带引号的说话行：即使规则层没认出说话人，也是剧情内容。
_SPOKEN_LINE_RE = re.compile(
    r"^\s*(?:\*\*)?[^：:，。！？\s]{1,12}(?:[（(][^）)]{0,20}[）)])?(?:\*\*)?\s*[:：]\s*[“\"『「]"
)


def _labelled_sentence(text: str) -> str:
    """行首是「标签：」写法、后面是完整句子的行（如「老板：他转过身。」「整体风格：温暖写实。」），返回行首标签。"""
    value = str(text or "")
    match = re.match(r"^\s*(?:\*\*)?([^：:，。！？\s（()\[【]{1,12})(?:[（(][^）)]{0,20}[）)])?(?:\*\*)?\s*[:：]", value)
    if not match or not _SENTENCE_END_RE.search(value.rstrip()):
        return ""
    return match.group(1).strip("*")


def _is_character_label(label: Any, character_names: Iterable[Any]) -> bool:
    """标签是否是已知角色名（允许带称谓，如「分行行长」对应角色「行长」）。"""
    label = str(label or "").strip()
    if not label:
        return False
    for item in character_names or ():
        name = str(item.get("name") if isinstance(item, dict) else item or "").strip()
        if name and (label == name or label.endswith(name)):
            return True
    return False


def _is_spoken_line(text: str, character_names: Iterable[Any] = ()) -> bool:
    """带引号的说话行，或行首是已知角色名、后面是完整句子的说话行（如「老板：他转过身。」）。"""
    value = str(text or "")
    return bool(_SPOKEN_LINE_RE.match(value)) or _is_character_label(_labelled_sentence(value), character_names)


def _non_content_allowed(text: str, character_names: Iterable[Any] = (), notes_section: bool = False) -> bool:
    """模型判为非正文的行能否删除。

    剧情内容的判断以行首标签和说话人为准：
    - 带剧情标签的行（画面、台词、旁白、字幕、音效等）、带引号的说话行、行首是已知角色名的说话行，
      不交给模型删除；
    - 「制作提示」这类说明标题下面的行是制作说明，以模型的判断为准；
    - 认不出任何角色时，带「标签：」的完整句子不交给模型删除（分不清说话人与说明标签）；
    - 没有任何行首标签、以句号等标点结尾的完整句子，默认是剧情内容（动作、画面描述），不交给模型删除；
    - 带其他标签的行（如「【AI提示词】」「【过渡】」「整体风格：」「协助单位：」）和没有句读的短行，
      以模型的判断为准。
    """
    value = str(text or "")
    if _STORY_LABEL_RE.match(value) or _is_spoken_line(value, character_names):
        return False
    if notes_section:
        return True
    if not character_names and _labelled_sentence(value) \
            and not (_META_NOTE_LABEL_RE.match(value) or _NOTE_LINE_RE.match(value)):
        return False
    if _LABELLED_RE.match(value) or not _SENTENCE_END_RE.search(value.rstrip()):
        return True
    return bool(_NOTE_LINE_RE.match(value) or _HEADING_LIKE_RE.match(value))


# 逐字覆盖比对时忽略的字符：模型常去掉或改写台词引号，引号差异不应导致裁决被拒。
_COVER_IGNORED_RE = re.compile(r"[\s“”‘’\"'「」『』]+")


def _norm(text: str) -> str:
    return _COVER_IGNORED_RE.sub("", str(text or ""))


def _covers_line(line: str, spoken: str, action: str) -> bool:
    """台词与动作必须是原行逐字片段，且拼接后覆盖整行（忽略空白与引号）。"""
    target = _norm(line)
    spoken_norm, action_norm = _norm(spoken), _norm(action)
    if spoken_norm and spoken_norm not in target:
        return False
    if action_norm and action_norm not in target:
        return False
    if action_norm + spoken_norm == target or spoken_norm + action_norm == target:
        return True
    # 「旁白：…」「老板（犹豫）：…」这类行首带标签的行：模型只返回标签之后的台词时同样算覆盖。
    if not action_norm and spoken_norm:
        return spoken_norm == re.sub(r"^[^：:]{1,24}[：:]", "", target)
    return False


def _drop_positions(result: CleaningResult, positions: Iterable[int]) -> None:
    """从清洗结果中删除指定行并重建行号映射（用于模型判定为非正文的行）。"""
    drop = {int(pos) for pos in positions}
    keep = [index for index in range(len(result.clean_lines)) if index not in drop]
    # 被删掉的行如果带着镜头标题的时间范围与镜头要求，转交给下一行保留的正文。
    for old in sorted(drop):
        info = result.line_info.get(old) or {}
        carried = {key: info[key] for key in ("block_timecode", "shot_hint") if info.get(key)}
        if not carried:
            continue
        for candidate in keep:
            if candidate > old and result.clean_lines[candidate].strip():
                target = result.line_info.setdefault(candidate, {})
                for key, value in carried.items():
                    target.setdefault(key, value)
                break
    new_position = {old: new for new, old in enumerate(keep)}
    result.clean_lines = [result.clean_lines[index] for index in keep]
    result.line_map = {
        source: new_position[position]
        for source, position in result.line_map.items()
        if position in new_position
    }
    result.line_info = {
        new_position[position]: info
        for position, info in result.line_info.items()
        if position in new_position
    }
    result.summary["kept_lines"] = len([line for line in result.clean_lines if line.strip()])


def apply_model_decisions(result: CleaningResult, decisions: Iterable[dict], character_names: Iterable[Any] = ()) -> Dict[str, Any]:
    """应用模型裁决结果（带护栏）；返回应用统计。`character_names` 用来认出「老板：他转过身。」这类
    不带引号的说话行。

    护栏：行号必须在保留行内；片段逐字可回查且覆盖整行；规则层已确定的叠加层/
    标题/预留位不可被改回；带时间码的行不可判为非正文；带说话人的台词行和剧情内容不可被
    判为非正文；模型要删掉的字数超过待判定总字数的一半时整体回退。
    """
    items = [item for item in (decisions or []) if isinstance(item, dict)]
    if not items:
        return {"applied": False, "reason": "empty"}
    accepted: List[dict] = []
    non_content: List[int] = []
    rejected: List[dict] = []
    non_content_chars = 0
    for item in items:
        try:
            position = int(item.get("line"))
        except (TypeError, ValueError):
            rejected.append({"line": item.get("line"), "reason": "bad_line"})
            continue
        info = result.line_info.get(position)
        if info is None or position >= len(result.clean_lines):
            rejected.append({"line": position, "reason": "unknown_line"})
            continue
        kind = str(item.get("kind") or "").strip()
        if kind not in _MODEL_KINDS:
            rejected.append({"line": position, "reason": "bad_kind"})
            continue
        locked_kind = info.get("kind") in (
                "heading", "subtitle", "sfx", "effect", "transition", "placeholder", "scene_desc", "shot_heading",
            )
        line = result.clean_lines[position]
        # 规则层认出的说话人是已知角色或旁白、这一行是说话行：不交给模型删除或改成画面描述。
        # 带剧情标签的行（如「【画面】…」）可以被模型细化为画面描述，但不能被删除。
        speaker = str(info.get("speaker") or "")
        spoken_line = (
            (info.get("kind") == "dialogue" and (
                _is_character_label(speaker, character_names) or bool(_STORY_LABEL_RE.match(speaker + "："))
            ))
            or info.get("kind") == "narration"
            or _is_spoken_line(line, character_names)
        )
        if spoken_line and kind in ("non_content", "scene_desc"):
            rejected.append({"line": position, "reason": "dialogue_line"})
            continue
        if kind == "non_content":
            if locked_kind or info.get("timecode") is not None:
                rejected.append({"line": position, "reason": "locked_or_timecode"})
                continue
            if not _non_content_allowed(line, character_names, notes_section=bool(info.get("notes_section"))):
                # 带剧情标签的行、以句号等结尾的完整句子是剧情内容，模型误判时保留。
                rejected.append({"line": position, "reason": "non_content_not_allowed"})
                continue
            non_content.append(position)
            non_content_chars += len(_norm(result.clean_lines[position]))
            continue
        line = result.clean_lines[position]
        spoken = str(item.get("spoken_text") or "")
        action = str(item.get("action_text") or "")
        if kind == "scene_desc":
            # 画面描述行（此时镜头里应该出现什么）：与相邻的台词或旁白同时呈现，不单独计时。
            if (spoken or action) and not _covers_line(line, spoken, action):
                rejected.append({"line": position, "reason": "fragment_mismatch", "kind": kind})
                continue
            if not locked_kind:
                info["kind"] = "scene_desc"
            info["spoken_text"] = ""
            info["action_text"] = ""
            info["model_duration"] = 0
            accepted.append(item)
            continue
        if not _covers_line(line, spoken, action):
            rejected.append({"line": position, "reason": "fragment_mismatch", "kind": kind})
            continue
        if not locked_kind:
            info["kind"] = "caption" if kind in _OVERLAY_MODEL_KINDS else kind
        info["speaker"] = str(item.get("speaker") or info.get("speaker") or "").strip()
        info["spoken_text"] = spoken
        info["action_text"] = action
        if kind in _OVERLAY_MODEL_KINDS:
            info["overlay"] = True
        try:
            duration = int(item.get("duration"))
        except (TypeError, ValueError):
            duration = None
        if duration is not None and duration >= 0:
            info["model_duration"] = duration
        accepted.append(item)

    # 模型实际要删掉的字数超过正文总字数的一半时整体回退。按字数而不是按行数计算：
    # 分镜式脚本的标题、标签行可以比正文行还多，但它们都很短。
    total_chars = sum(len(_norm(line)) for line in result.clean_lines if line.strip())
    if non_content_chars / max(1, total_chars) > 0.5:
        result.summary["model_fallback"] = "too_many_non_content"
        result.summary["model_rejected"] = rejected[:50]
        return {"applied": False, "reason": "too_many_non_content", "rejected": len(rejected)}

    # 模型剔除的行也要进入导入摘要，用户才能看到被删掉的内容。
    if non_content:
        source_by_position = {position: source for source, position in result.line_map.items()}
        for position in non_content:
            text = result.clean_lines[position] if position < len(result.clean_lines) else ""
            result.summary["removed"].append({
                "line": source_by_position.get(position),
                "clean_line": position,
                "text": str(text)[:200],
                "kind": "non_content",
                "reason": "模型判定为非正文",
            })
        result.summary["removed_lines"] += len(non_content)
    _drop_positions(result, non_content)
    result.summary["model_decisions"] = len(accepted)
    result.summary["model_removed"] = len(non_content)
    result.summary["model_rejected"] = rejected[:50]
    return {"applied": True, "accepted": len(accepted), "removed": len(non_content), "rejected": len(rejected)}
