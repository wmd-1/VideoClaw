/**
 * 分镜产物 → 提示词改写应覆盖的 segment id 列表（去重、保序）。
 * 与 prompt_rewrite_quality 后端判据同源：只读 episodes[].segments[].segment_id。
 */
export function expectedPromptRewriteIds(storyboard) {
  if (!storyboard || typeof storyboard !== 'object') return [];
  const episodes = storyboard.episodes;
  if (!Array.isArray(episodes)) return [];
  const ids = [];
  const seen = new Set();
  for (const episode of episodes) {
    if (!episode || typeof episode !== 'object') continue;
    const segments = episode.segments;
    if (!Array.isArray(segments)) continue;
    for (const segment of segments) {
      if (!segment || typeof segment !== 'object') continue;
      const id = String(segment.segment_id || '').trim();
      if (id && !seen.has(id)) {
        seen.add(id);
        ids.push(id);
      }
    }
  }
  return ids;
}
