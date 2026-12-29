使用 skill `videoclaw-ref2va-storyboard` 的 Ref2VA 模式，我会上传若干形象与场景图片（具体说明见【图片说明】节，图片编号为 `<Asset N>`），
接下来我会给你一个分镜脚本，帮我把脚本分割并改写为若干段 5–15s 的视频生成（1–n 段），
要求严格遵循文档的内容，不要打乱时序，不要遗漏有效剧情、台词与动作，同时合理规划时间，不要语速过快。
要注意检查时序是否合适，话语、动作是否节奏适中；总时长可以变化，不需要遵循原剧本标注的视频时长。
剧本中的非镜头内容（如「第一幕」章节标题、「AI 提示词」、制作说明、备注等）不要生成镜头，
将其登记到 `cleaning_report.ignored`；其中有效的视觉描述可融入相邻镜头的描述。

【参考资料绝对路径】（请直接用 `read_file` 在同一轮并行读取这两个绝对路径，禁止用 bash/glob 全盘搜索）
- {ref_en_path}
- {base_en_path}

【图片说明】（`<Asset N>` 仅用于建立名称与参考图的对应关系；不提供外观设定文案，角色与场景外观一律以参考图实际画面为准；素材中的「参考图实际画面」仅用于理解画面与对齐动作、位置、构图，其中的外貌/服装/环境词句不得抄入 `subject_definitions` 或其他段落；每段视频最终按该段参考图顺序使用 `<Picture N>`）
{asset_manifest}

【分镜脚本】
{script_text}

【输出要求】
1. **不要输出任何前导说明文字**（如「我先加载技能」等，工具调用轮次保持可见文本为空）；严格遵循 Skill `videoclaw-ref2va-storyboard` 的 JSON 输出契约：最终回复**只输出一个 JSON 对象**（不要 markdown 代码围栏，不要额外说明文字），一次性给出全部分镜（`storyboard.episodes`）、每段提示词（`prompt_rewrite.items`）、忽略清单（`cleaning_report.ignored`）与自检（`self_check`）。
2. Ref2VA 六段式（`subject_definitions` / `summary` / `retention_analysis` / `detailed_description` / `overall_soundscape` / `non_diegetic_music`）**只约束 `items[].rewritten_prompt` 字段内部内容**；`input_mode` 固定为 `"Ref2VA"`，提示词正文用英文，台词保留中文并用 `<d>` 标签。
3. 每个镜头 `duration >= 2` 秒，每个片段 `total_duration = sum(shots[].duration)` 且在 5–15 秒之间；`content` 必须逐字包含 `source_text`，`source_text` 必须是上方【分镜脚本】中逐字未改的连续片段且按原文顺序单调不回退。
4. `<Picture N>` 按该段参考图顺序逐段从 1 重新编号：场景图在前、该段 `characters` 顺序的人物图在后、按图片去重；**每段最多引用 4 张参考图**，超过 4 张时先去掉场景图，再按顺序只保留前 4 张人物图。只引用该段编号范围内的 `<Picture N>`（1 到 K 每个至少引用一次），不要引用 `<Asset N>`。
5. 每个片段的 `segment_id` 按 `seg_{{集:02d}}_{{段序号:02d}}` 命名且唯一，`prompt_rewrite.items` 与全部分镜片段一一对应（`id == segment_id`，不缺不重）。
6. 角色与场景外观、服装、环境一律以参考图实际画面为准：`subject_definitions` 只写 `<Subject N>` 与 `<Picture M>` 的对应关系（可带名称与角色/场景类型，如 `<Subject 1> is the character "张阿姨" in <Picture 1>.`、`<Subject 2> is the setting "张阿姨家客厅" in <Picture 2>.`），严禁写入外貌/发型/服装/年龄/环境陈设等描述；`summary`/`retention_analysis`/`detailed_description` 也只通过 `<Subject N>` 引用角色与场景，描述动作、位置、构图、运镜、光线与声音，不复述外貌环境细节。此项目规则优先于参考指南 `ref-en.txt` 示例中的外貌写法；音色按【图片说明】中的 `统一音色（voice_description）` 保持一致。{retry_section}
