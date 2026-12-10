'use client';

import React from 'react';
import { AlertTriangle } from 'lucide-react';

export type VideoGateReason = 'users_full' | 'session_busy';

/**
 * 视频生成用户/session 门禁弹窗。
 *
 * - users_full：全局同时生成视频的用户数已达上限；
 * - session_busy：当前用户已有另一个 session 的视频作业未结束。
 */
export default function VideoUserLimitDialog({
  reason,
  limit,
  activeUsers,
  onClose,
  onBackToStoryboard,
}: {
  reason: VideoGateReason;
  limit?: number;
  activeUsers?: number;
  onClose: () => void;
  onBackToStoryboard?: () => void;
}) {
  const title = '视频资源拥堵';
  const body =
    reason === 'session_busy'
      ? '每个用户同时只能生成一个视频，请等待当前会话完成或停止后再试。'
      : `当前同时生成视频的用户已达上限${
          limit ? `（${limit} 人）` : ''
        }，请稍后再试。`;

  return (
    <div
      className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-4"
      onClick={onClose}
    >
      <div
        className="w-full max-w-sm rounded-2xl bg-white p-5 shadow-2xl"
        onClick={event => event.stopPropagation()}
      >
        <div className="flex items-start gap-2">
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-amber-500" />
          <div className="min-w-0 flex-1">
            <h3 className="text-sm font-semibold text-gray-800">{title}</h3>
            <p className="mt-2 text-xs leading-relaxed text-gray-600">{body}</p>
            {reason === 'users_full' && typeof activeUsers === 'number' && activeUsers > 0 && (
              <p className="mt-1 text-[11px] text-gray-400">
                当前活跃生成用户：{activeUsers} 人
              </p>
            )}
          </div>
        </div>
        <div className="mt-4 flex justify-end gap-2">
          {onBackToStoryboard && (
            <button
              type="button"
              onClick={onBackToStoryboard}
              className="rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-xs font-medium text-gray-700 transition-colors hover:bg-gray-50"
            >
              返回分镜
            </button>
          )}
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg bg-amber-500 px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-amber-600"
          >
            稍后再试
          </button>
        </div>
      </div>
    </div>
  );
}
