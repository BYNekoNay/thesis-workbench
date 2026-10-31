const nextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  // 本地开发经常用 127.0.0.1 打开、而 Next 默认把 localhost 当同源；
  // 显式声明允许的开发来源，避免 /_next/* 资源被判定为跨源。
  allowedDevOrigins: ["127.0.0.1", "localhost"],
};

export default nextConfig;
