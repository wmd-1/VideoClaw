/**
 * 阶段条目进度统计（供顶部操作栏进度条提示「已完成 X / 总数 Y」）。
 *
 * 目的：让用户能直接判断应该「继续生成」（补未完成/失败条目）还是
 * 「重新生成」（整阶段重做）。仅基于已有产物计算，不引入额外请求。
 * 无可统计条目时返回 null（不渲染进度条）。
 *
 * 分母口径与各阶段的前端判据保持一致：
 * - 提示词改写：按分镜产物 expectedIds（分镜 segment）统计，与确认按钮的
 *   「缺少/未完成条目」判据同源；缺少分镜产物时回退到已有 items 计数；
 * - 视频片段：非 reference 模式下把参考图 scenes 中尚未生成 clip 的新镜头计入总数；
 * - 参考图：reference 跳过形态直接不显示进度；
 * - 后期：成片分母取剧本或分镜的剧集数，无剧集来源时不显示。
 */
import { expectedPromptRewriteIds } from './promptRewriteIds.mjs';

function isDoneItem(item) {
  if (!item || typeof item !== 'object') return false;
  if (item.status === 'failed' || item.status === 'running' || item.status === 'pending') return false;
  return Boolean(item.selected);
}

function episodesOf(art) {
  if (!art || typeof art !== 'object') return [];
  if (Array.isArray(art.episodes)) return art.episodes;
  if (art.payload && typeof art.payload === 'object' && Array.isArray(art.payload.episodes)) {
    return art.payload.episodes;
  }
  return [];
}

function itemIdeals(list) {
  return list.filter(item => item && typeof item === 'object');
}

export function computeStageItemProgress(stageId, artifact, context = {}) {
  const art = artifact && typeof artifact === 'object' ? artifact : {};
  const ctx = context && typeof context === 'object' ? context : {};

  if (stageId === 'character_design') {
    const items = itemIdeals([
      ...(Array.isArray(art.characters) ? art.characters : []),
      ...(Array.isArray(art.settings) ? art.settings : []),
    ]);
    if (!items.length) return null;
    return {
      done: items.filter(isDoneItem).length,
      total: items.length,
      failed: items.filter(item => item.status === 'failed').length,
    };
  }

  if (stageId === 'reference_generation') {
    // reference 模式为跳过形态（不产出分镜参考图）：占位 scenes 不代表真实进度
    if (ctx.videoMode === 'reference') return null;
    const items = itemIdeals(Array.isArray(art.scenes) ? art.scenes : []);
    if (!items.length) return null;
    return {
      done: items.filter(isDoneItem).length,
      total: items.length,
      failed: items.filter(item => item.status === 'failed').length,
    };
  }

  if (stageId === 'prompt_rewrite') {
    const items = itemIdeals(Array.isArray(art.items) ? art.items : []);
    const expectedIds = expectedPromptRewriteIds(ctx.storyboardArtifact);
    if (expectedIds.length > 0) {
      const byId = new Map();
      for (const item of items) {
        const id = String(item.id || '').trim();
        if (id) byId.set(id, item);
      }
      return {
        done: expectedIds.filter(id => byId.get(id)?.status === 'done').length,
        total: expectedIds.length,
        failed: expectedIds.filter(id => byId.get(id)?.status === 'failed').length,
      };
    }
    if (!items.length) return null;
    return {
      done: items.filter(item => item.status === 'done').length,
      total: items.length,
      failed: items.filter(item => item.status === 'failed').length,
    };
  }

  if (stageId === 'video_generation') {
    const clips = itemIdeals(Array.isArray(art.clips) ? art.clips : []);
    const ids = new Set();
    for (const clip of clips) {
      const id = String(clip.id || '').trim();
      if (id) ids.add(id);
    }
    // 非 reference 模式：参考图阶段 scenes 中"有 scene 但还没生成 clip"的新镜头计入总数
    if (ctx.videoMode !== 'reference' && ctx.referenceArtifact && typeof ctx.referenceArtifact === 'object') {
      const scenes = Array.isArray(ctx.referenceArtifact.scenes) ? ctx.referenceArtifact.scenes : [];
      for (const scene of scenes) {
        if (!scene || typeof scene !== 'object') continue;
        const id = String(scene.id || '').trim();
        if (id) ids.add(id);
      }
    }
    if (!ids.size) return null;
    const clipById = new Map();
    for (const clip of clips) {
      const id = String(clip.id || '').trim();
      if (id) clipById.set(id, clip);
    }
    let done = 0;
    let failed = 0;
    for (const id of ids) {
      const clip = clipById.get(id);
      if (clip && isDoneItem(clip)) done += 1;
      if (clip && clip.status === 'failed') failed += 1;
    }
    return { done, total: ids.size, failed };
  }

  if (stageId === 'storyboard') {
    const scriptEpisodes = episodesOf(ctx.scriptArtifact);
    const boardEpisodes = episodesOf(art);
    const total = Math.max(scriptEpisodes.length, boardEpisodes.length);
    if (!total) return null;
    const done = boardEpisodes.filter(episode => {
      const segments = Array.isArray(episode?.segments) ? episode.segments : [];
      return segments.length > 0;
    }).length;
    return { done: Math.min(done, total), total };
  }

  if (stageId === 'post_production') {
    const finals = Array.isArray(art.final_videos)
      ? art.final_videos
      : (art.final_video ? [art.final_video] : []);
    const scriptEpisodes = episodesOf(ctx.scriptArtifact);
    const storyEpisodes = scriptEpisodes.length > 0 ? scriptEpisodes : episodesOf(ctx.storyboardArtifact);
    // 剧集来源与后期组件一致（剧本优先、回退分镜）；没有任何剧集来源时不显示进度避免恒满
    if (storyEpisodes.length === 0) return null;
    const total = Math.max(finals.length, storyEpisodes.length);
    return { done: Math.min(finals.length, total), total };
  }

  return null;
}
