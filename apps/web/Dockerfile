FROM node:24-alpine

RUN corepack enable

WORKDIR /app

COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY apps/web/package.json ./apps/web/
RUN pnpm install --frozen-lockfile

COPY apps/web ./apps/web

# 浏览器直连 API 的地址必须在 Next 构建期注入（NEXT_PUBLIC_* 会被内联进客户端包）。
ARG NEXT_PUBLIC_TSW_API_BASE_URL=http://127.0.0.1:8000
ENV NEXT_PUBLIC_TSW_API_BASE_URL=${NEXT_PUBLIC_TSW_API_BASE_URL}
ARG NEXT_PUBLIC_TSW_API_TOKEN=
ENV NEXT_PUBLIC_TSW_API_TOKEN=${NEXT_PUBLIC_TSW_API_TOKEN}

RUN pnpm --filter @tsw/web build \
    && chown -R node:node /app

USER node

EXPOSE 3000

CMD ["pnpm", "--filter", "@tsw/web", "start"]
