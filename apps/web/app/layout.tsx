import type { Metadata } from "next";

import "./globals.css";

export const metadata: Metadata = {
  title: "论文规范工作台",
  description: "把学校规范变成带证据的规则，把论文变成可审计的任务。",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="zh-CN">
      <body>{children}</body>
    </html>
  );
}
