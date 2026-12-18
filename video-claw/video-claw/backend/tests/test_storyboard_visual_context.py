# -*- coding: utf-8 -*-
"""分镜不得丢失剧本画面（openspec: storyboard-duration-policy / script-duration-estimate）。

剧本里不单独成单元的行（画面描述、字幕/音效等叠加层、剧本自带的镜头标题）必须交给分镜设计，
并保证写进镜头描述；是否带「画面：」等前缀、是否有行标注都不影响。
"""
import asyncio
import json
import re

from core import script_cleaning
from core.script_cleaning import _covers_line
from core.agents.storyboard_agent import StoryboardAgent as SB

VISUAL = "老板在收银台清点订单，旁边摆着烤箱采购报价单。"
CHARACTERS = [{"name": "老板"}, {"name": "客户经理"}]


def _annotate(lines, annotations=None):
    return SB._annotate_episode_script(
        "\n".join(lines), CHARACTERS, [], annotations=annotations,
        scene_spans=[], line_offset=0, baseline_line_count=len(lines),
    )[1]


def _plan(units):
    return {
        "segment_number": 1, "location": "面包店收银台", "characters": ["老板"],
        "scene_context": "", "scene_time": "", "scene_space": "内",
        "total_duration": 5, "items": SB._scene_item_payload(units),
    }


def _design(unit, content):
    raw_design = {"shots": [{
        "unit_id": unit["unit_id"], "source_text": unit["source_text"],
        "shot_type": "中景", "duration": 4, "content": content,
    }]}
    return SB._normalize_segment_design(1, _plan([unit]), raw_design)


def test_visual_line_is_attached_to_next_unit():
    units = _annotate(
        [f"画面：{VISUAL}", "老板：“订单越来越多，真想再添一台烤箱。”"],
        [{"line": 0, "type": "scene_desc"}, {"line": 1, "type": "dialogue", "speaker": "老板"}],
    )
    # 画面行不单独成镜头：它与台词同步呈现，文字挂在台词单元上
    assert len(units) == 1
    assert units[0]["visual_context"] == VISUAL
    assert units[0]["is_dialogue"] is True


def test_visual_line_without_label_prefix_or_annotations_is_still_attached():
    # 「【画面描述】」写法，以及没有行标注的生成剧本/手改正文，同样要交给分镜
    bracketed = _annotate(
        ["【画面描述】 小李回到工位坐下，把录音文件上传。", "小李：“帮我生成会议纪要。”"],
        [{"line": 0, "type": "scene_desc"}, {"line": 1, "type": "dialogue", "speaker": "小李"}],
    )
    assert bracketed[0]["visual_context"] == "小李回到工位坐下，把录音文件上传。"
    unannotated = _annotate(["画面：老板翻看贷款介绍页。", "老板：“那要准备什么材料？”"])
    assert [unit["visual_context"] for unit in unannotated] == ["老板翻看贷款介绍页。"]


def test_trailing_visual_line_is_attached_to_previous_unit():
    long_visual = "老板点头，把产品资料放在订单本旁边，又转身取下一盘面包摆在柜台最显眼的位置。"
    units = _annotate(
        ["旁白：“小微经营贷，支持小生意稳步成长。”", f"画面：{long_visual}"],
        [{"line": 0, "type": "narration"}, {"line": 1, "type": "scene_desc"}],
    )
    assert len(units) == 1
    assert long_visual in units[0]["visual_context"]
    # 画面比台词长时取较大者，不额外增加一个镜头
    assert units[0]["duration"] >= 4


def test_overlays_are_attached_and_written_into_shot():
    caption = "“贷款需审核，额度以实际审批为准。”"
    units = _annotate(
        ["老板：“那要准备什么材料？”", f"字幕：{caption}", "音效：柔和吉他"],
        [{"line": 0, "type": "dialogue", "speaker": "老板"},
         {"line": 1, "type": "subtitle"}, {"line": 2, "type": "sfx"}],
    )
    assert [(o["label"], o["text"]) for o in units[0]["overlays"]] == [("字幕", caption), ("音效", "柔和吉他")]
    source = units[0]["source_text"]
    segment = _design(units[0], f"中景，平视机位，人物开口：{source}")
    SB._ensure_item_requirements_in_shots(_plan(units)["items"], segment["shots"])
    content = segment["shots"][0]["content"]
    assert content.startswith(f"中景，平视机位，人物开口：{source}")
    assert f"字幕：{caption}" in content
    assert "音效：柔和吉他" in content


def test_missing_visual_is_appended_but_paraphrased_visual_is_not():
    units = _annotate(
        [f"画面：{VISUAL}", "老板：“订单越来越多。”"],
        [{"line": 0, "type": "scene_desc"}, {"line": 1, "type": "dialogue", "speaker": "老板"}],
    )
    unit = units[0]
    items = _plan(units)["items"]
    source = unit["source_text"]

    # 模型完全没有写画面：系统把画面要求补进该单元的第一个镜头
    segment = _design(unit, f"中景，平视机位，人物开口：{source}")
    SB._ensure_item_requirements_in_shots(items, segment["shots"])
    assert f"画面：{VISUAL}" in segment["shots"][0]["content"]

    # 模型已经写出画面（措辞略有改动、两句都写到）：不重复追加
    written = f"中景，老板正在收银台清点订单，旁边摆着烤箱采购报价单，开口说：{source}"
    segment = _design(unit, written)
    SB._ensure_item_requirements_in_shots(items, segment["shots"])
    assert segment["shots"][0]["content"] == written

    # 模型只写了第一句：只补缺失的第二句
    partial = f"中景，老板在收银台清点订单，开口说：{source}"
    segment = _design(unit, partial)
    SB._ensure_item_requirements_in_shots(items, segment["shots"])
    content = segment["shots"][0]["content"]
    assert "画面：旁边摆着烤箱采购报价单" in content
    assert content.count("清点订单") == 1


def test_missing_key_prop_is_appended_even_when_most_of_the_clause_is_written():
    # 模型写出了大意，但漏掉了关键道具「烤箱」：仍然要补写，不能因为大部分字都对就算已写
    units = _annotate(
        [f"画面：{VISUAL}", "老板：“订单越来越多。”"],
        [{"line": 0, "type": "scene_desc"}, {"line": 1, "type": "dialogue", "speaker": "老板"}],
    )
    unit = units[0]
    items = _plan(units)["items"]
    partial = f"中景，老板正在收银台清点订单，旁边摆着采购报价单，开口说：{unit['source_text']}"
    segment = _design(unit, partial)
    SB._ensure_item_requirements_in_shots(items, segment["shots"])
    content = segment["shots"][0]["content"]
    assert "画面：旁边摆着烤箱采购报价单。" in content
    # 第一句已经写到（只是多了「正在」），不重复补
    assert content.count("清点订单") == 1


def test_block_time_covers_every_unit_of_the_heading():
    units = _annotate(["【0—9秒｜中景】", "老板：“第一句话。”", "客户经理：“第二句话。”", "老板：“第三句话。”"])
    assert [unit["block_timecode"] for unit in units] == [9, 9, 9]
    assert sum(unit["duration"] for unit in units) == 6
    SB._apply_block_timecodes(units)
    # 整段补到标题给出的 9 秒，而不是只把第一句拉长
    assert sum(unit["duration"] for unit in units) == 9
    assert units[0]["duration"] == 2


def test_block_time_covers_every_chunk_of_a_long_line():
    action = "老板" + "拿起订单本一页一页翻看，又把报价单摊开摆在收银台上，" * 6 + "用手指在几行数字之间来回比对。"
    units = _annotate(["【0—9秒｜中景】", action])
    assert len(units) > 1
    assert {unit["block_timecode"] for unit in units} == {9}
    before = sum(unit["duration"] for unit in units)
    SB._apply_block_timecodes(units)
    assert before < sum(unit["duration"] for unit in units) == 9
    # 不会只把第一个分片单独拉长到整段时间
    assert max(unit["duration"] for unit in units) < 9


def test_model_cannot_delete_plain_action_sentence_as_non_content():
    # 没有标签的完整句子是剧情内容：清洗模型误判为非正文时不得删除
    action = "老板在收银台清点订单，旁边摆着烤箱采购报价单，眉头微微皱起。"
    result = script_cleaning.clean_script(action)
    applied = script_cleaning.apply_model_decisions(result, [{"line": 0, "kind": "non_content"}])
    assert applied["applied"] is False or applied.get("removed", 0) == 0
    assert action in result.clean_lines


def test_model_cannot_delete_story_labelled_lines():
    # 「画面：…」「画面描述：…」是剧本对画面的要求：即使很短，模型判为非正文时也不删除
    for visual in (
        "画面：老板在收银台清点订单，旁边摆着烤箱采购报价单。",
        "画面描述：银行客户经理在收银台前介绍产品资料。",
        "画面：老板点头。",
        "动作：老周推着自行车拐进弄堂。",
    ):
        assert script_cleaning._non_content_allowed(visual) is False
    # 「画面描述：…」在规则层就按画面描述处理，不交给模型决定去留
    result = script_cleaning.clean_script("画面描述：银行客户经理在收银台前介绍产品资料。")
    assert result.line_info[0]["kind"] == "scene_desc"
    applied = script_cleaning.apply_model_decisions(result, [{"line": 0, "kind": "non_content"}])
    assert applied["applied"] is False or applied.get("removed", 0) == 0
    assert "画面描述：" in result.clean_lines[0]


def test_bracketed_visual_description_is_scene_description():
    # 「【画面描述】 …」同样是画面描述：挂到相邻台词上，而不是单独成一个镜头
    units = _annotate(
        ["【画面描述】 周一早上，支行办公室，桌上摊着厚厚的文件。", "小陈：“这家企业材料这么多。”"],
        [{"line": 0, "type": "scene_desc"}, {"line": 1, "type": "dialogue", "speaker": "小陈"}],
    )
    assert len(units) == 1
    assert units[0]["visual_context"] == "周一早上，支行办公室，桌上摊着厚厚的文件。"


def test_visual_description_labels_without_annotations_are_attached():
    # 没有行标注的正文（生成剧本/手改正文）：带「画面描述：」等标签的行同样挂到相邻台词上，
    # 不会被当成说话人为「画面描述」的台词而独立成镜头
    for label in ("画面描述：", "场景描述：", "环境描述：", "动作描述：", "【画面描述】"):
        units = _annotate([f"{label}老板翻看贷款介绍页。", "老板：“那要准备什么材料？”"])
        assert len(units) == 1, label
        assert units[0]["visual_context"] == "老板翻看贷款介绍页。", label


def test_paraphrase_with_long_insertions_is_not_treated_as_written():
    # 字都出现但中间插入了别的词（「烤面包箱子里采购的报价单」），语义已经不同：仍然补写
    clause = "烤箱采购报价单"
    content = SB._compact_requirement("画面上是烤面包箱子里采购的报价单。")
    assert SB._clause_covered(clause, [content]) is False
    # 只多一处「正在」仍算已写出；「站在…后」这种两处一字修饰也算已写出，不重复补写
    assert SB._clause_covered("老板在收银台清点订单", [SB._compact_requirement("老板正在收银台清点订单")])
    assert SB._clause_covered("老板在收银台清点订单", [SB._compact_requirement("老板站在收银台后清点订单")])
    # 插入的词较长时仍按没有写出处理
    assert SB._clause_covered("烤箱采购报价单", [SB._compact_requirement("烤箱旁边的采购的报价单")]) is False


def test_model_can_still_delete_labelled_non_content():
    note = "出品方：某某银行某某支行普惠金融部，仅供内部培训使用，请勿对外传播。"
    result = script_cleaning.clean_script(note + "\n老板：“你好。”\n客户经理：“请问需要办理什么业务？”\n老板：“想了解一下经营贷款。”")
    applied = script_cleaning.apply_model_decisions(result, [
        {"line": 0, "kind": "non_content"},
        {"line": 1, "kind": "dialogue", "speaker": "老板", "spoken_text": "你好。", "action_text": "老板：", "duration": 2},
    ])
    assert applied["applied"] is True and applied["removed"] == 1
    assert "出品方" not in "\n".join(result.clean_lines)


def test_design_prompt_carries_visual_requirements():
    units = _annotate(
        [f"画面：{VISUAL}", "老板：“订单越来越多。”"],
        [{"line": 0, "type": "scene_desc"}, {"line": 1, "type": "dialogue", "speaker": "老板"}],
    )
    prompt = SB()._build_segment_design_prompt(1, "第1集", _plan(units), "realistic")
    assert "清点订单" in prompt
    assert "visual_context" in prompt


def test_shot_heading_is_removed_and_parsed():
    text = "【0—4秒｜中景】\n画面：老板翻看贷款介绍页。\n老板：“那要准备什么材料？”"
    result = script_cleaning.clean_script(text)
    # 标题本身不留在正文里；时间范围与镜头要求挂在它后面的第一行正文上
    assert "【0—4秒｜中景】" not in result.clean_lines
    info = result.line_info[0]
    assert (info["kind"], info["block_timecode"], info["shot_hint"]) == ("scene_desc", 4, "中景")
    assert result.summary["removed"][0]["kind"] == "shot_heading"
    # 不带「秒」、用半角括号的写法同样识别
    variant = script_cleaning.clean_script("[4-9s | 双人镜头]\n客户经理：“可以了解经营贷款。”")
    first = variant.line_info[0]
    assert (first["block_timecode"], first["shot_hint"]) == (5, "双人镜头")


def test_structural_lines_do_not_stay_in_the_script():
    # 分镜式上传剧本：标题、章节名、时间段标题、单独成行的「画面」都不留在正文里
    result = script_cleaning.clean_script(STRUCTURAL_SCRIPT)
    position = result.clean_lines.index("一、视频整体定位")
    applied = script_cleaning.apply_model_decisions(result, [{"line": position, "kind": "non_content"}])
    assert applied["removed"] == 1
    text = "\n".join(result.clean_lines)
    for leftover in ("宣传视频脚本", "一、视频整体定位", "完整分镜脚本", "【0-20秒", "【21-45秒", "风格："):
        assert leftover not in text, leftover
    assert not any(line.strip() in ("画面", "画面：") for line in result.clean_lines)
    kinds = {item["kind"] for item in result.summary["removed"]}
    assert {"title", "meta", "section_heading", "shot_heading"} <= kinds
    # 时间段标题虽然不留在正文里，时间范围与镜头要求挂在它后面的第一行正文上
    blocks = [
        (info["block_timecode"], info["shot_hint"])
        for info in result.line_info.values() if info.get("block_timecode")
    ]
    assert blocks == [(20, "大场景开篇"), (24, "会议室研讨场景")]


def test_model_decides_headings_but_not_story_sentences():
    # 以模型的判断为主：章节名、标题交给模型删除；以句号结尾的完整句子是剧情内容，不交给模型删除
    story = "老板在收银台清点订单，旁边摆着烤箱采购报价单，眉头微微皱起。"
    assert script_cleaning._non_content_allowed("一、视频整体定位") is True
    assert script_cleaning._non_content_allowed("【0-20秒 开篇·观大势 立格局｜大场景开篇】") is True
    assert script_cleaning._non_content_allowed(story) is False
    result = script_cleaning.clean_script("一、视频整体定位\n" + story)
    position = result.clean_lines.index("一、视频整体定位")
    applied = script_cleaning.apply_model_decisions(result, [
        {"line": position, "kind": "non_content"},
        {"line": position + 1, "kind": "non_content"},
    ])
    assert applied["removed"] == 1
    assert [line for line in result.clean_lines if line.strip()] == [story]


def test_model_cannot_delete_or_reclassify_speaker_lines():
    # 规则层已认出说话人的台词行：模型既不能删除，也不能改成画面描述
    result = script_cleaning.clean_script("旁白：\n小微经营贷支持小生意稳步成长。\n老板：“订单越来越多。”")
    applied = script_cleaning.apply_model_decisions(result, [
        {"line": 0, "kind": "non_content"},
        {"line": 1, "kind": "scene_desc"},
    ])
    assert applied["applied"] is True and applied["removed"] == 0
    assert len([line for line in result.clean_lines if line.strip()]) == 2
    assert "scene_desc" not in {info["kind"] for info in result.line_info.values()}


def test_many_short_headings_do_not_trigger_fallback():
    # 「删除超过一半就全部作废」按字数计算：标题行数量多但都很短，不应作废模型的删除
    text = "\n".join(
        ["【第%d段】" % index for index in range(6)]
        + ["旁白：丽水分行搭建省行指导、分行统筹、专人执行三级联动体系，通过周例会与月度复盘形成闭环管理。"]
    )
    result = script_cleaning.clean_script(text)
    applied = script_cleaning.apply_model_decisions(
        result, [{"line": index, "kind": "non_content"} for index in range(6)],
    )
    assert applied["applied"] is True and applied["removed"] == 6
    assert result.summary.get("model_fallback") is None


def test_label_prefixed_line_accepts_spoken_only_fragment():
    # 模型只返回「旁白：」之后的台词时同样算覆盖，时长建议不再被拒
    spoken = "丽水分行搭建省行指导、分行统筹、专人执行三级联动体系。"
    result = script_cleaning.clean_script("旁白：" + spoken)
    applied = script_cleaning.apply_model_decisions(result, [
        {"line": 0, "kind": "narration", "spoken_text": spoken, "action_text": "", "duration": 7},
    ])
    assert applied["accepted"] == 1
    assert result.line_info[0]["model_duration"] == 7


def test_model_scene_desc_attaches_picture_to_the_next_unit():
    # 模型把没有前缀的画面描述判为 scene_desc：与后面的旁白同时呈现，不单独成一个镜头
    picture = "大型会议室全景，团队端坐研讨、投屏展示债券市场行情。"
    result = script_cleaning.clean_script(picture + "\n旁白：在具体做法上，丽水分行采用三级联动下沉县域市场。")
    applied = script_cleaning.apply_model_decisions(result, [{"line": 0, "kind": "scene_desc", "duration": 0}])
    assert applied["accepted"] == 1
    assert result.line_info[0]["kind"] == "scene_desc"
    annotations = [
        {"line": pos, "type": info["kind"], "speaker": info.get("speaker", "")}
        for pos, info in result.line_info.items()
    ]
    units = _annotate(result.clean_lines, annotations)
    assert len(units) == 1 and units[0]["is_narration"]
    assert units[0]["visual_context"] == picture


def test_short_story_sentences_are_not_deleted():
    # 以句号结尾的短句也是剧情内容：不因为字数少就交给模型删除
    for sentence in ("他转过身。", "镜头缓缓推近。"):
        assert script_cleaning._non_content_allowed(sentence) is False
    result = script_cleaning.clean_script("他转过身。\n老板：“订单越来越多。”")
    applied = script_cleaning.apply_model_decisions(result, [{"line": 0, "kind": "non_content"}])
    assert applied["removed"] == 0
    assert "他转过身。" in result.clean_lines
    # 行首是已知角色名的不带引号说话行受保护；行首是其他标签的行以模型为准
    assert script_cleaning._non_content_allowed("老板：他转过身。", ["老板"]) is False
    assert script_cleaning._non_content_allowed("整体风格：温暖写实的插画风格。") is True
    # 认不出任何角色时，带「标签：」的完整句子不交给模型删除（分不清说话人与说明标签）
    assert script_cleaning._non_content_allowed("老板：他转过身。") is False
    # 认得出角色、但行首标签不是角色名时，以模型为准
    assert script_cleaning._non_content_allowed("老板：他转过身。", ["张阿姨"]) is True
    result = script_cleaning.clean_script("老板：他转过身。\n客户经理：“请问需要办理什么业务？”")
    applied = script_cleaning.apply_model_decisions(result, [
        {"line": 0, "kind": "non_content"}, {"line": 0, "kind": "scene_desc"},
    ], character_names=["老板"])
    assert applied["removed"] == 0
    assert result.line_info[0]["kind"] != "scene_desc"
    assert "老板：他转过身。" in result.clean_lines
    # 带元信息标签的说明行即使以句号结尾，仍然交给模型决定
    assert script_cleaning._non_content_allowed("出品方：某某银行某某支行，仅供内部培训使用。") is True
    assert script_cleaning._non_content_allowed("温馨提示：本片由某某银行出品。") is True
    # 带语气说明的说话行同样认得出说话人，不能被改成画面描述
    assert script_cleaning._is_spoken_line("老板（犹豫）：他转过身。", ["老板"]) is True
    result = script_cleaning.clean_script("老板（犹豫）：他转过身。\n客户经理：“请问需要办理什么业务？”")
    applied = script_cleaning.apply_model_decisions(
        result, [{"line": 0, "kind": "scene_desc"}], character_names=[{"name": "老板"}],
    )
    assert result.line_info[0]["kind"] != "scene_desc"
    # 行首标签以「单位」「背景」等说明性词结尾的说明行，同样交给模型决定
    assert script_cleaning._non_content_allowed("协助单位：某某银行某某支行。") is True
    assert script_cleaning._non_content_allowed("项目背景：本片用于展示柜台债业务的推广成果。") is True


# 分镜式脚本的括号标签写法（取自会话 1797564796603 的剧本，内容有精简）
BRACKET_LABEL_SCRIPT = "\n".join([
    "《康养小秘书》",
    "整体风格：温暖写实的插画风格。",
    "场景一 · 张阿姨的担忧（≤13秒）",
    "【画面】家中客厅，张阿姨戴老花镜坐在沙发上，手指在手机屏幕上滑动，眉头越皱越紧，边看边喃喃自语。",
    "【台词】",
    "张阿姨（喃喃自语）：“挑哪家好？看中了，钱又该怎么交？隔壁王阿姨交了十几万，机构说倒就倒，钱全打了水漂……”",
    "【配乐／音效】低沉钢琴单音，缓慢。",
    "【AI提示词】温暖写实动画风格，中景，慈祥的老年女性坐在沙发上。",
    "【画面】养老机构办公室，小李一手拿手机、一手翻资料，桌上文件散乱，他揉着太阳穴，一脸茫然。",
    "小李（翻着资料，扶额）：“支取床位费要什么、退押金又要什么？不同场景材料都不一样，我哪记得清……”",
    "【字幕】康养小秘书 ／ 某分行方案",
    "【过渡】视频结束，切到 PPT 首页。",
    "本脚本为配套演示视频，全片无解说旁白。",
    "制作提示",
    "1. 角色一致性：张阿姨、小李四个形象，建议用同一组参考图生成，避免每段长相不一致。",
    "2. 画外台词可转字幕：若配音不便，可改为字幕＋音效呈现。",
    "- 情绪曲线：音乐用同一旋律的低沉版与明亮版呼应。",
])


def test_bracket_labels_are_classified_without_the_model():
    # 分镜式脚本里的括号标签：画面生成提示与单独成行的「台词」标签由规则清理，
    # 配乐/音效与字幕是叠加层；风格说明、场景标题、过渡说明以模型的判断为准
    result = script_cleaning.clean_script(BRACKET_LABEL_SCRIPT)
    kinds = {info.get("kind") for info in result.line_info.values()}
    assert {"sfx", "subtitle"} <= kinds
    assert not any(line.strip().startswith(("【AI提示词】", "【台词】")) for line in result.clean_lines)
    flagged = [
        pos for pos, line in enumerate(result.clean_lines)
        if line.strip().startswith(("整体风格：", "场景一", "【过渡】", "本脚本为", "1. 角色一致性", "2. 画外台词", "- 情绪曲线"))
    ]
    applied = script_cleaning.apply_model_decisions(
        result, [{"line": pos, "kind": "non_content"} for pos in flagged], character_names=["张阿姨"],
    )
    # 「制作提示」标题由规则清理；标题下的三条说明（含无序号的一条）以模型的判断为准
    assert not any(line.strip() == "制作提示" for line in result.clean_lines)
    assert applied["removed"] == len(flagged) == 7
    assert result.summary.get("model_rejected") == []
    assert [line for line in result.clean_lines if line.strip()] == [
        "【画面】家中客厅，张阿姨戴老花镜坐在沙发上，手指在手机屏幕上滑动，眉头越皱越紧，边看边喃喃自语。",
        "张阿姨（喃喃自语）：“挑哪家好？看中了，钱又该怎么交？隔壁王阿姨交了十几万，机构说倒就倒，钱全打了水漂……”",
        "【配乐／音效】低沉钢琴单音，缓慢。",
        "【画面】养老机构办公室，小李一手拿手机、一手翻资料，桌上文件散乱，他揉着太阳穴，一脸茫然。",
        "小李（翻着资料，扶额）：“支取床位费要什么、退押金又要什么？不同场景材料都不一样，我哪记得清……”",
        "【字幕】康养小秘书 ／ 某分行方案",
    ]


def test_notes_section_ends_at_script_structure():
    # 说明段到剧本结构（场景标题）为止：标题下的条目以模型为准，之后的剧情句仍受保护
    result = script_cleaning.clean_script("\n".join([
        "制作提示",
        "- 背景音乐建议使用同一旋律的低沉版与明亮版。",
        "场景二 · 小李的焦头烂额",
        "小李坐在办公室里翻资料，一脸茫然。",
    ]))
    positions = [pos for pos, line in enumerate(result.clean_lines) if line.strip()]
    assert [result.line_info[pos].get("notes_section") for pos in positions] == [True, None, None]
    applied = script_cleaning.apply_model_decisions(result, [
        {"line": positions[0], "kind": "non_content"},
        {"line": positions[2], "kind": "non_content"},
    ], character_names=["小李"])
    assert applied["removed"] == 1
    assert "小李坐在办公室里翻资料，一脸茫然。" in result.clean_lines


def test_year_caption_is_not_a_shot_heading():
    # 「【1998-2005年 业务发展历程】」是年份说明，不是带时间范围的镜头标题
    result = script_cleaning.clean_script("【1998-2005年 业务发展历程】\n旁白：这些年业务稳步发展。")
    assert "【1998-2005年 业务发展历程】" in result.clean_lines
    assert not any(info.get("block_timecode") for info in result.line_info.values())
    units = _annotate(["【1998-2005年 业务发展历程】", "旁白：这些年业务稳步发展。"])
    assert units[0]["text"].startswith("【1998-2005年")


def test_heading_without_separator_needs_seconds_unit():
    # 没有分隔符的标题必须带「秒」才算镜头标题：「【166-190秒 收官升华·展望未来】」
    result = script_cleaning.clean_script("【166-190秒 收官升华·展望未来】\n银行大楼远景，大气收尾。")
    assert "【166-190秒" not in result.clean_lines
    assert (result.line_info[0]["block_timecode"], result.line_info[0]["shot_hint"]) == (24, "收官升华·展望未来")
    # 没有行标注的正文同样识别
    units = _annotate(["【166-190秒 收官升华·展望未来】", "画面：银行大楼远景。", "旁白：以柜台债为切入点。"])
    assert (units[0]["shot_hint"], units[0]["block_timecode"]) == ("收官升华·展望未来", 24)


def test_long_lines_without_sentence_end_follow_character_ratio():
    # 没有句读的长行可以由模型删除；要删除的字数超过正文一半时整体回退
    first = "镜头缓缓推近银行总部大楼的玻璃幕墙"
    second = "画面切换到会议室里的投影屏幕"
    result = script_cleaning.clean_script(
        first + "\n" + second + "\n旁白：丽水分行搭建省行指导、分行统筹、专人执行三级联动体系，通过周例会与月度复盘形成闭环管理。"
    )
    applied = script_cleaning.apply_model_decisions(result, [{"line": 0, "kind": "non_content"}])
    assert applied["removed"] == 1
    assert first not in result.clean_lines and second in result.clean_lines
    result = script_cleaning.clean_script(first + "\n" + second)
    applied = script_cleaning.apply_model_decisions(result, [
        {"line": 0, "kind": "non_content"}, {"line": 1, "kind": "non_content"},
    ])
    assert applied["applied"] is False and applied["reason"] == "too_many_non_content"


def test_scene_desc_keeps_action_duration_on_next_unit():
    # 被改判为画面描述的行不单独成镜头，但它的动作时长并入后面的旁白单元，画面文字也一起交给分镜
    picture = "大型会议室全景，团队端坐研讨、投屏展示债券市场行情、同业数据、业务短板，大家记录讨论。"
    result = script_cleaning.clean_script(picture + "\n旁白：采用三级联动。")
    script_cleaning.apply_model_decisions(result, [{"line": 0, "kind": "scene_desc", "duration": 0}])
    annotations = [
        {"line": pos, "type": info["kind"], "speaker": info.get("speaker", "")}
        for pos, info in result.line_info.items()
    ]
    units = _annotate(result.clean_lines, annotations)
    assert len(units) == 1
    assert units[0]["visual_context"] == picture
    assert units[0]["duration"] >= SB._action_seconds(picture)


def test_same_as_narration_caption_uses_narration_text():
    # 「字幕：同旁白」：字幕内容是旁白原文；旁白被拆成几段时，每一段带上自己那部分字幕
    narration = "旁白：" + "丽水分行搭建省行指导、分行统筹、专人执行三级联动体系，通过周例会与月度复盘形成闭环管理。" * 2
    for annotations in (None, [{"line": 0, "type": "narration"}, {"line": 1, "type": "subtitle"}]):
        units = _annotate([narration, "字幕：同旁白"], annotations)
        assert len(units) > 1
        captions = [overlay["text"] for unit in units for overlay in unit.get("overlays") or []]
        assert len(captions) == len(units)
        assert "".join(captions).replace(" ", "") == narration.split("：", 1)[1]
        assert all("旁白" not in text for text in captions)


def test_shot_heading_sets_shot_hint_and_block_time():
    # 没有行标注的正文（生成剧本/手改正文）同样识别镜头标题
    units = _annotate(["【4—9秒｜双人镜头】", "画面：老板翻看贷款介绍页。", "老板：“那要准备什么材料？”"])
    assert units[0]["shot_hint"] == "双人镜头"
    assert units[0]["block_timecode"] == 5
    assert units[0]["duration"] == 3
    # 剧本给这一段的时间是 5 秒，而台词只有 3 秒：差额补到这一段
    SB._apply_block_timecodes(units)
    assert units[0]["duration"] == 5


def test_block_timecode_never_shortens_content():
    units = _annotate([
        "【9—15秒｜近景】", "老板：“那要准备什么材料？”",
        "客户经理：“先看经营情况，再按银行要求提交资料，材料齐全后一般几个工作日就能完成审批。”",
    ])
    before = [unit["duration"] for unit in units]
    assert [unit["shot_hint"] for unit in units] == ["近景", ""]
    assert sum(before) > 6
    SB._apply_block_timecodes(units)
    assert [unit["duration"] for unit in units] == before


def test_model_decision_cover_check_ignores_quotes():
    line = "老板：“订单越来越多，真想再添一台烤箱。”"
    assert _covers_line(line, "订单越来越多，真想再添一台烤箱。", "老板：")
    assert not _covers_line(line, "改写过的台词", "")
    result = script_cleaning.clean_script(line)
    applied = script_cleaning.apply_model_decisions(result, [{
        "line": 0, "kind": "dialogue", "speaker": "老板",
        "spoken_text": "订单越来越多，真想再添一台烤箱。", "action_text": "老板：", "duration": 4,
    }])
    assert applied["applied"] is True and applied["accepted"] == 1
    assert result.line_info[0]["spoken_text"] == "订单越来越多，真想再添一台烤箱。"


REAL_SCRIPT = "\n".join([
    "片名：《面包店的第二台烤箱》",
    "时长：约20秒",
    "【0—4秒｜中景】",
    "画面：老板在收银台清点订单，旁边摆着烤箱采购报价单。",
    "老板：“订单越来越多，真想再添一台烤箱。”",
    "【4—9秒｜双人镜头】",
    "画面：银行客户经理在收银台前介绍产品资料。",
    "客户经理：“经营周转有需要，可以了解小微企业经营贷款。”",
    "旁白：“小微经营贷，支持小生意稳步成长。”",
    "字幕：“贷款需审核。”",
])

STRUCTURAL_SCRIPT = "\n".join([
    "柜台债业务竞赛宣传视频脚本（2分50秒 ）",
    "",
    "一、视频整体定位",
    "风格：宏大纪实、专业稳健",
    "二、完整分镜脚本（含画面+旁白+字幕+时长）",
    "【0-20秒 开篇·观大势 立格局｜大场景开篇】",
    "画面",
    "清晨银行总部大楼全景、玻璃幕墙光影、城市金融天际线空镜。",
    "",
    "旁白：",
    "丽水分行搭建省行指导、分行统筹、专人执行三级联动体系。",
    "",
    "字幕：同旁白",
    "",
    "【21-45秒 谋布局·集体研讨定策｜会议室研讨场景】",
    "",
    "大型会议室全景，团队端坐研讨。",
    "",
    "旁白：丽水分行采用三级联动下沉县域市场。",
    "",
])

# 分镜式上传剧本：取自会话 1797300500313 的原始剧本，分行名称已脱敏，旁白有精简，
# 标题、章节名、时间段标题与标签行的写法保持原样（共 7 个时间段标题）。
STORYBOARD_STYLE_SCRIPT = "\n".join([
    "柜台债业务竞赛宣传视频脚本（2分50秒 ）",
    "",
    "一、视频整体定位",
    "风格：宏大纪实、专业稳健、一线实干、团队攻坚",
    "时长：2分50秒",
    "主线：观大势 → 定策略 → 走出去拓客 → 沉下来服务",
    "二、完整分镜脚本（含画面+旁白+字幕+时长）",
    "【0-20秒 开篇·观大势 立格局｜大场景开篇】",
    "画面（空旷大气大景）",
    "清晨/白天银行总部大楼全景、玻璃幕墙光影、城市金融天际线空镜，镜头缓慢推进，高级空旷大气。",
    "",
    "旁白：",
    "某分行搭建省行指导、分行统筹、专人执行三级联动体系。通过周例会、月度复盘形成闭环管理。",
    "",
    "字幕：同旁白",
    "",
    "【21-45秒 谋布局·集体研讨定策｜会议室研讨场景】",
    "",
    "画面",
    "大型会议室全景，团队端坐研讨、投屏展示债券市场行情、同业数据、业务短板。",
    "",
    "旁白：",
    "在具体做法上，某分行采用三级联动下沉县域市场，推动营销重心下沉县域。",
    "",
    "字幕：同旁白",
    "",
    "【46-75秒 走出去·实地走访拓客｜外拓核心场景】",
    "",
    "画面：",
    "员工外出走访、驱车出行、上门拜访企业客户、同业机构对接、面对面沟通讲解。",
    "",
    "旁白：",
    "推行“一户一策、一户一档”精准拓客，明确开户计划与责任分工。",
    "字幕：同旁白",
    "【76-105秒 精服务·一户一策攻坚｜精细化运营场景】",
    "",
    "画面",
    "办公特写：梳理重点客户清单、更新客户台账、制作专属推介方案、电脑查看债市行情。",
    "",
    "旁白：",
    "重点潜力客户建立台账，标记资金、久期、风险偏好，设定跟进节点。",
    "字幕：同旁白",
    "【106-135秒 强练兵·团队互学共进｜经验分享场景】",
    "",
    "画面",
    "小组围坐交流、员工轮流分享营销案例、复盘失败问题、交流拓客技巧。",
    "",
    "旁白：",
    "关键人分层走访，打通决策链路，分管行长层面争取战略共识。",
    "字幕：同旁白",
    "【136-165秒 破难题·实干取得实效｜成果展示场景】",
    "",
    "画面",
    "业务系统成交记录、数据增长动态图、台账资料特写、团队认真办公。",
    "",
    "旁白：最后，通过跨条线协同，输出综合金融服务包。",
    "",
    "字幕：同旁白",
    "【166-190秒 收官升华·展望未来】",
    "",
    "画面",
    "银行大楼远景、团队并肩远景、阳光氛围感镜头，画面逐渐柔和、大气收尾。",
    "",
    "旁白：以柜台债为切入点，构建综合生态。",
    "",
    "字幕：同旁白",
    "",
])


def _stub_cleaning_decisions(prompt):
    """按真实模型对这类剧本的判断，为清洗提示词里的每一行生成裁决。"""
    decisions = []
    for number, text in re.findall(r"^\s*(\d+)\s*\|\s*(.+)$", prompt, flags=re.M):
        position, text = int(number), text.strip()
        if text.startswith(("一、", "主线：", "画面（")):
            decisions.append({"line": position, "kind": "non_content"})
        elif text.startswith("旁白："):
            decisions.append({
                "line": position, "kind": "narration", "spoken_text": text.split("：", 1)[1],
                "action_text": "", "duration": 5,
            })
        elif text.startswith("字幕："):
            decisions.append({"line": position, "kind": "caption", "spoken_text": "", "action_text": text, "duration": 0})
        else:
            decisions.append({"line": position, "kind": "scene_desc", "duration": 0})
    return json.dumps(decisions, ensure_ascii=False)


def test_storyboard_style_script_is_cleaned_end_to_end(monkeypatch):
    """分镜式上传剧本走真实导入管线（模型打桩）：标题类行清干净，分镜拿到每段的画面与镜头要求。"""
    import models.llm_client as llm_client
    from core.agents.script_agent import ScriptWriterAgent
    from models.file_reader import FileReader

    agent = ScriptWriterAgent()
    meta_reply = json.dumps({
        "title": "柜台债业务竞赛宣传视频", "logline": "", "genre": [], "mood": "", "film_type": "介绍",
        "subject_mode": "人物故事", "characters": [{"name": "旁白"}], "settings": [],
    }, ensure_ascii=False)

    def fake_query(llm, prompt, *args):
        return _stub_cleaning_decisions(prompt) if "剧本清洗与时长估算助手" in prompt else meta_reply

    monkeypatch.setattr(agent, "_resolve_uploaded_document", lambda path, owner: "/tmp/probe.txt")
    monkeypatch.setattr(FileReader, "extract_text", staticmethod(lambda path: STORYBOARD_STYLE_SCRIPT))
    monkeypatch.setattr(llm_client, "LLM", lambda: object())
    monkeypatch.setattr(agent, "_cancellable_query", fake_query)
    monkeypatch.setattr(agent, "_save_result", lambda *args, **kwargs: None)

    artifact = asyncio.run(agent._run_import_script({
        "session_id": "s-style", "llm_model": "m1", "_session_owner": "alice",
        "_session_meta": {"file_path": "probe.txt", "language": "zh", "target_duration_seconds": 120},
    }))["payload"]

    meta = artifact["meta"]
    text = meta["original_text"]
    for leftover in ("宣传视频脚本", "视频整体定位", "完整分镜脚本", "风格：", "主线：", "【0-20秒", "【166-190秒"):
        assert leftover not in text, leftover
    assert not any(line.strip() in ("画面", "画面：", "画面（空旷大气大景）") for line in text.split("\n"))
    assert meta["import_summary"].get("model_rejected") == []

    characters = [item for item in artifact["characters"] if isinstance(item, dict)]
    _, units = SB._annotate_episode_script(
        artifact["episodes"][0]["content"], characters, [],
        annotations=artifact["line_annotations"], scene_spans=artifact["scene_spans"],
        line_offset=0, baseline_line_count=len(text.split("\n")),
    )
    # 7 个时间段标题都不在正文里，但每段的时间范围与镜头要求都交给了分镜
    assert [unit["shot_hint"] for unit in units if unit["shot_hint"]] == [
        "大场景开篇", "会议室研讨场景", "外拓核心场景", "精细化运营场景",
        "经验分享场景", "成果展示场景", "收官升华·展望未来",
    ]
    assert sorted({unit["block_timecode"] for unit in units if unit.get("block_timecode")}) == [20, 24, 29]
    # 没有前缀的画面描述与旁白同步呈现
    assert sum(1 for unit in units if unit.get("visual_context")) == 7
    # 「字幕：同旁白」使用旁白原文
    captions = [overlay["text"] for unit in units for overlay in unit.get("overlays") or []]
    assert captions and all("同旁白" not in caption for caption in captions)
    assert not any(re.search(r"视频整体定位|完整分镜脚本|【\d+-\d+秒", unit["text"]) for unit in units)


def test_real_import_pipeline_hands_every_visual_line_to_storyboard(monkeypatch):
    """走真实导入管线（模型打桩）：每一行画面要求与叠加层都能在分镜单元上找到。"""
    import models.llm_client as llm_client
    from core.agents.script_agent import ScriptWriterAgent
    from models.file_reader import FileReader

    agent = ScriptWriterAgent()
    meta_reply = json.dumps({
        "title": "面包店的第二台烤箱", "logline": "", "genre": [], "mood": "", "film_type": "介绍",
        "subject_mode": "人物故事",
        "characters": [{"name": "面包店老板"}, {"name": "银行客户经理"}], "settings": [],
    }, ensure_ascii=False)

    def fake_query(llm, prompt, *args):
        return "[]" if "剧本清洗与时长估算助手" in prompt else meta_reply

    monkeypatch.setattr(agent, "_resolve_uploaded_document", lambda path, owner: "/tmp/probe.txt")
    monkeypatch.setattr(FileReader, "extract_text", staticmethod(lambda path: REAL_SCRIPT))
    monkeypatch.setattr(llm_client, "LLM", lambda: object())
    monkeypatch.setattr(agent, "_cancellable_query", fake_query)
    monkeypatch.setattr(agent, "_save_result", lambda *args, **kwargs: None)

    artifact = asyncio.run(agent._run_import_script({
        "session_id": "s-visual", "llm_model": "m1", "_session_owner": "alice",
        "_session_meta": {"file_path": "probe.txt", "language": "zh"},
    }))["payload"]

    characters = [item for item in artifact["characters"] if isinstance(item, dict)]
    _, units = SB._annotate_episode_script(
        artifact["episodes"][0]["content"], characters, [],
        annotations=artifact["line_annotations"], scene_spans=artifact["scene_spans"],
        line_offset=0, baseline_line_count=len(artifact["meta"]["original_text"].split("\n")),
    )
    visuals = "\n".join(unit.get("visual_context") or "" for unit in units)
    for expected in ("老板在收银台清点订单", "烤箱采购报价单", "介绍产品资料"):
        assert expected in visuals
    overlays = [overlay for unit in units for overlay in unit.get("overlays") or []]
    assert any("贷款需审核" in overlay["text"] for overlay in overlays)
    # 剧本自带的镜头标题不留在正文里，时间范围与镜头要求挂到了后面的台词上
    assert "【0—4秒｜中景】" not in artifact["meta"]["original_text"]
    assert [unit["shot_hint"] for unit in units if unit["shot_hint"]] == ["中景", "双人镜头"]
    # 第二个标题之后没有新的标题，后面的旁白仍属于「4—9秒」这一段
    assert [unit["block_timecode"] for unit in units if unit.get("block_timecode")] == [4, 5, 5]
