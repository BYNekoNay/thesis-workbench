import type { Metadata } from "next";

import "./globals.css";

export const metadata: Metadata = {
  title: "论文规范工作台",
  description: "把学校规范变成带证据的规则，把论文变成可审计的任务。",
};

const THEME_BOOTSTRAP_SCRIPT = `(function(){try{var t=window.localStorage.getItem("tsw-theme");document.documentElement.dataset.theme=t==="dark"?"dark":"light";}catch(e){document.documentElement.dataset.theme="light";}})();`;

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="zh-CN" data-theme="light" suppressHydrationWarning>
      <head>
        {/* 首屏渲染前同步读取主题，避免暗色用户看到白闪 */}
        <script
          // biome-ignore lint/security/noDangerouslySetInnerHtml: 极简同步主题引导脚本，内容为静态常量
          dangerouslySetInnerHTML={{ __html: THEME_BOOTSTRAP_SCRIPT }}
        />
      </head>
      <body>{children}</body>
    </html>
  );
}
