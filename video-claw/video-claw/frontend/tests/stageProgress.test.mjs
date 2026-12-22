// 阶段条目进度统计（顶部操作栏进度条：已完成 X / 总数 Y，口径与各阶段判据对齐）
import test from 'node:test';
import assert from 'node:assert/strict';

import { computeStageItemProgress } from '../lib/stageProgress.mjs';

test('角色/场景：按选中且非失败统计已完成，失败单列', () => {
  const progress = computeStageItemProgress('character_design', {
    characters: [
      { id: 'c1', selected: 'a.png', status: 'done' },
      { id: 'c2', selected: '', status: 'failed' },
      { id: 'c3', selected: '', status: 'pending' },
    ],
    settings: [
      { id: 's1', selected: 'b.png' },
      { id: 's2', selected: 'c.png', status: 'failed' },
    ],
  });
  assert.deepEqual(progress, { done: 2, total: 5, failed: 2 });
});

test('参考图：非 reference 模式统计；reference 跳过形态不显示进度', () => {
  const artifact = {
    scenes: [
      { id: 'r1', selected: 'r1.png' },
      { id: 'r2', selected: '', versions: ['r2.png'] },
    ],
  };
  assert.deepEqual(
    computeStageItemProgress('reference_generation', artifact, { videoMode: 'first_frame' }),
    { done: 1, total: 2, failed: 0 },
  );
  assert.equal(
    computeStageItemProgress('reference_generation', artifact, { videoMode: 'reference' }),
    null,
  );
});

test('提示词改写：按分镜 expectedIds 统计总数（缺条目不会显示满进度）', () => {
  const storyboard = {
    episodes: [{
      episode_number: 1,
      segments: [
        { segment_id: 'seg_01_01' },
        { segment_id: 'seg_01_02' },
        { segment_id: 'seg_01_03' },
      ],
    }],
  };
  const artifact = {
    items: [
      { id: 'seg_01_01', status: 'done' },
      { id: 'seg_01_02', status: 'failed' },
    ],
  };
  // 只存在 2 条：缺 seg_01_03 → 完成 1/3，而非 1/2
  assert.deepEqual(
    computeStageItemProgress('prompt_rewrite', artifact, { storyboardArtifact: storyboard }),
    { done: 1, total: 3, failed: 1 },
  );
  // 有分镜但尚无改写条目：0/N（不返回 null）
  assert.deepEqual(
    computeStageItemProgress('prompt_rewrite', {}, { storyboardArtifact: storyboard }),
    { done: 0, total: 3, failed: 0 },
  );
  // 无分镜产物时回退到 items 计数
  assert.deepEqual(
    computeStageItemProgress('prompt_rewrite', {
      items: [
        { id: 'i1', status: 'done' },
        { id: 'i4', status: 'done' },
      ],
    }, {}),
    { done: 2, total: 2, failed: 0 },
  );
});

test('视频：非 reference 模式将参考图新增镜头计入总数', () => {
  const videoArtifact = {
    clips: [
      { id: 'seg_01_01', selected: 'v1.mp4', status: 'done' },
      { id: 'seg_01_02', selected: 'v2.mp4', status: 'failed' },
    ],
  };
  const referenceArtifact = {
    scenes: [{ id: 'seg_01_01' }, { id: 'seg_01_02' }, { id: 'seg_01_03' }],
  };
  // 新增镜头 seg_01_03 计入总数 → 1/3，而不是 1/2
  assert.deepEqual(
    computeStageItemProgress('video_generation', videoArtifact, {
      videoMode: 'first_frame',
      referenceArtifact,
    }),
    { done: 1, total: 3, failed: 1 },
  );
  // reference 模式不使用分镜参考图：只按 clips 统计
  assert.deepEqual(
    computeStageItemProgress('video_generation', videoArtifact, {
      videoMode: 'reference',
      referenceArtifact,
    }),
    { done: 1, total: 2, failed: 1 },
  );
});

test('分镜：按集数（剧本集数 vs 已生成分镜集数）统计', () => {
  assert.deepEqual(
    computeStageItemProgress(
      'storyboard',
      { episodes: [{ episode_number: 1, segments: [{ id: 'a' }] }, { episode_number: 2, segments: [] }] },
      { scriptArtifact: { episodes: [{ episode_number: 1 }, { episode_number: 2 }] } },
    ),
    { done: 1, total: 2 },
  );
});

test('后期：剧本优先、回退分镜剧集数；无剧集来源不显示进度', () => {
  const artifact = { final_videos: [{ path: '/a.mp4' }] };
  assert.deepEqual(
    computeStageItemProgress('post_production', artifact, {
      scriptArtifact: { episodes: [{ episode_number: 1 }, { episode_number: 2 }] },
    }),
    { done: 1, total: 2 },
  );
  assert.deepEqual(
    computeStageItemProgress('post_production', artifact, {
      scriptArtifact: null,
      storyboardArtifact: { episodes: [{ episode_number: 1 }, { episode_number: 2 }] },
    }),
    { done: 1, total: 2 },
  );
  // 没有任何剧集来源时不显示（避免恒显示 N/N）
  assert.equal(
    computeStageItemProgress('post_production', artifact, {}),
    null,
  );
});

test('无产物或无条目型阶段返回 null（不显示进度条）', () => {
  assert.equal(computeStageItemProgress('prompt_rewrite', null), null);
  assert.equal(computeStageItemProgress('prompt_rewrite', {}), null);
  assert.equal(computeStageItemProgress('character_design', { characters: [], settings: [] }), null);
  assert.equal(computeStageItemProgress('script_generation', { episodes: [{ episode_number: 1 }] }), null);
  assert.equal(computeStageItemProgress('storyboard', {}, {}), null);
});
