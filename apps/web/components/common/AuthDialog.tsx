"use client";

import { useState } from "react";
import { type UseAuthOptions, useAuth } from "@/hooks/useAuth";

export type AuthDialogProps = UseAuthOptions & {
  initialTab?: "login" | "register";
};

export function AuthDialog({ initialTab = "login", ...authOptions }: AuthDialogProps) {
  const auth = useAuth(authOptions);
  const [tab, setTab] = useState<"login" | "register">(initialTab);
  const [username, setUsername] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const isLocal = auth.authMode === "local" && auth.user !== null;

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (tab === "login") {
      await auth.login({ username: username.trim(), password });
      return;
    }
    await auth.register({
      username: username.trim(),
      email: email.trim() || null,
      password,
    });
  }

  return (
    <>
      <div className="flex items-center gap-2 text-xs">
        {isLocal ? (
          <span
            data-testid="auth-badge"
            data-mode="local"
            className="rounded-full border border-slate-300 bg-white px-2.5 py-1 text-slate-600"
            title="本地开发免登录模式，不强制登录"
          >
            本地模式
          </span>
        ) : auth.user ? (
          <>
            <span
              data-testid="auth-badge"
              className="rounded-full border border-emerald-300 bg-emerald-50 px-2.5 py-1 font-medium text-emerald-800"
            >
              {auth.user.username}
            </span>
            <button
              type="button"
              data-testid="auth-logout"
              disabled={auth.loading}
              onClick={() => void auth.logout()}
              className="rounded border border-slate-300 bg-white px-2 py-1 text-slate-600 hover:bg-slate-50 disabled:opacity-50"
            >
              退出
            </button>
          </>
        ) : auth.authMode === null ? (
          <span className="text-slate-400">认证检测中…</span>
        ) : (
          <button
            type="button"
            data-testid="auth-open"
            onClick={auth.openDialog}
            className="rounded border border-slate-300 bg-white px-2.5 py-1 text-slate-700 hover:bg-slate-50"
          >
            登录 / 注册
          </button>
        )}
      </div>

      {auth.dialogOpen ? (
        <div className="fixed inset-0 z-[70] flex items-center justify-center bg-slate-900/45 p-4">
          <div
            role="dialog"
            aria-modal="true"
            aria-label="个人账号登录与注册"
            data-testid="auth-dialog"
            className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-5 shadow-2xl"
          >
            <div className="flex items-start justify-between gap-2">
              <div>
                <p className="text-[11px] font-medium uppercase tracking-wide text-slate-500">
                  个人账号
                </p>
                <h2 className="mt-0.5 text-base font-semibold text-slate-900">
                  {tab === "login" ? "登录工作台" : "注册个人账号"}
                </h2>
              </div>
              {!auth.requiresLogin ? (
                <button
                  type="button"
                  data-testid="auth-dialog-close"
                  onClick={auth.closeDialog}
                  className="rounded border border-slate-200 px-2 py-1 text-xs text-slate-500 hover:bg-slate-50"
                >
                  关闭
                </button>
              ) : null}
            </div>

            <div className="mt-3 flex rounded-lg border border-slate-200 p-0.5 text-xs">
              {(["login", "register"] as const).map((key) => (
                <button
                  key={key}
                  type="button"
                  data-testid={`auth-tab-${key}`}
                  aria-pressed={tab === key}
                  onClick={() => setTab(key)}
                  className={`flex-1 rounded-md px-2 py-1.5 font-medium ${
                    tab === key ? "bg-slate-900 text-white" : "text-slate-600 hover:bg-slate-50"
                  }`}
                >
                  {key === "login" ? "登录" : "注册"}
                </button>
              ))}
            </div>

            {auth.requiresLogin ? (
              <p className="mt-2 rounded border border-amber-200 bg-amber-50 px-2.5 py-2 text-[11px] leading-5 text-amber-800">
                当前服务已开启个人账号认证，请登录后继续使用工作台。
              </p>
            ) : null}

            {auth.error ? (
              <p
                role="alert"
                data-testid="auth-error"
                className="mt-3 rounded border border-rose-200 bg-rose-50 px-2.5 py-2 text-xs leading-5 text-rose-700"
              >
                {auth.error}
              </p>
            ) : null}

            <form onSubmit={(event) => void handleSubmit(event)} className="mt-3 space-y-3">
              <label className="block text-xs text-slate-600">
                <span className="mb-1 block font-medium text-slate-700">
                  {tab === "login" ? "用户名或邮箱" : "用户名"}
                </span>
                <input
                  type="text"
                  data-testid="auth-username"
                  value={username}
                  onChange={(event) => setUsername(event.target.value)}
                  required
                  minLength={tab === "register" ? 3 : 1}
                  maxLength={tab === "register" ? 32 : 120}
                  placeholder={tab === "login" ? "输入用户名或邮箱" : "3-32 位字母、数字或下划线"}
                  className="w-full rounded-lg border border-slate-300 px-2.5 py-2 text-xs text-slate-800 focus:border-slate-500 focus:outline-none"
                />
              </label>
              {tab === "register" ? (
                <label className="block text-xs text-slate-600">
                  <span className="mb-1 block font-medium text-slate-700">邮箱（可选）</span>
                  <input
                    type="email"
                    data-testid="auth-email"
                    value={email}
                    onChange={(event) => setEmail(event.target.value)}
                    placeholder="用于找回账号（可选）"
                    className="w-full rounded-lg border border-slate-300 px-2.5 py-2 text-xs text-slate-800 focus:border-slate-500 focus:outline-none"
                  />
                </label>
              ) : null}
              <label className="block text-xs text-slate-600">
                <span className="mb-1 block font-medium text-slate-700">密码</span>
                <input
                  type="password"
                  data-testid="auth-password"
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  required
                  minLength={tab === "register" ? 8 : 1}
                  maxLength={128}
                  placeholder={tab === "register" ? "至少 8 位" : "输入密码"}
                  className="w-full rounded-lg border border-slate-300 px-2.5 py-2 text-xs text-slate-800 focus:border-slate-500 focus:outline-none"
                />
              </label>
              {tab === "register" ? (
                <p className="rounded-lg bg-emerald-50 px-2.5 py-2 text-[11px] leading-5 text-emerald-800">
                  注册即赠初始体验 Token；注册完成后可在顶栏「Token」面板查看余额与兑换码充值。
                </p>
              ) : null}
              <button
                type="submit"
                data-testid="auth-submit"
                disabled={auth.loading}
                className="w-full rounded-lg bg-slate-900 px-3 py-2 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                {auth.loading ? "提交中…" : tab === "login" ? "登录" : "注册并领取体验 Token"}
              </button>
            </form>
          </div>
        </div>
      ) : null}
    </>
  );
}
