"use client";

/**
 * 前端日志桥：安装浏览器全局错误采集，并记录启动 / 页面访问事件。
 *
 * 事件最终经 `/api/client-logs` 落到宿主机 data/logs/frontend/frontend.log
 * 以及按用户（users/<login>.log）、按会话（sessions/<sid>.log）日志。
 */

import { useEffect } from "react";
import { usePathname } from "next/navigation";

import { installClientLogCapture, logClientEvent } from "@/lib/clientLogger";

export default function ClientLogBridge() {
  const pathname = usePathname();

  useEffect(() => {
    installClientLogCapture();
    logClientEvent("info", "app_boot", `ua=${navigator.userAgent}`);
  }, []);

  useEffect(() => {
    if (!pathname) return;
    logClientEvent("info", "page_view", pathname);
  }, [pathname]);

  return null;
}
